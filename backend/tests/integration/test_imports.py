from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select, text, update
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.datagen import generate, render
from app.ingestion.service import import_file
from app.models import BankTransaction, ImportBatch, MerchantTransaction, ProviderTransaction
from app.models.enums import Source

BANK_HEADER = "external_id,occurred_at,currency,amount,description\n"


def bank_csv(*rows: str) -> bytes:
    return (BANK_HEADER + "".join(r + "\n" for r in rows)).encode("utf-8")


def upload(client: TestClient, source: str, content: bytes, filename: str = "file.csv"):
    return client.post(f"/imports/{source}", files={"file": (filename, content, "text/csv")})


def count(db: Session, model) -> int:
    return db.scalar(select(func.count()).select_from(model))


# --- happy path ----------------------------------------------------------------------


def test_import_full_synthetic_day(client: TestClient, db_session: Session) -> None:
    dataset = generate(seed=42)
    files = render(dataset)
    for source in Source:
        response = upload(client, source.value, files[f"{source.value}.csv"])
        assert response.status_code == 201, response.text
        body = response.json()
        assert body["error_rows"] == 0
        assert body["inserted_rows"] == dataset.answer_key["generated_rows"][source.value]
        assert body["replayed"] is False
    assert count(db_session, ProviderTransaction) == 1010


def test_raw_row_and_normalised_values_are_both_stored(
    client: TestClient, db_session: Session
) -> None:
    upload(client, "bank", bank_csv("B1,2026-03-03T09:00:00+01:00,ngn,1500,Hello"))
    record = db_session.scalars(select(BankTransaction)).one()
    assert record.amount_minor == 150_000
    assert record.currency == "NGN"
    assert record.occurred_at.isoformat() == "2026-03-03T08:00:00+00:00"
    assert record.raw == {
        "external_id": "B1",
        "occurred_at": "2026-03-03T09:00:00+01:00",
        "currency": "ngn",
        "amount": "1500",
        "description": "Hello",
    }


# --- file-level idempotency ----------------------------------------------------------


def test_reuploading_same_file_is_a_noop_returning_original(
    client: TestClient, db_session: Session
) -> None:
    content = bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,a", "B2,2026-03-03T09:00:00Z,NGN,2.00,b")
    first = upload(client, "bank", content, "monday.csv")
    second = upload(client, "bank", content, "renamed-copy.csv")
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["replayed"] is True
    assert second.json()["id"] == first.json()["id"]
    assert second.json()["filename"] == "monday.csv"  # the original result, unchanged
    assert count(db_session, ImportBatch) == 1
    assert count(db_session, BankTransaction) == 2


def test_same_bytes_for_a_different_source_are_a_different_import(client: TestClient) -> None:
    # Idempotency is per source: the hash is only unique within (source, sha256).
    content = (
        b"external_id,reference,kind,status,amount,currency,occurred_at\n"
        b"X1,R1,payment,paid,1.00,NGN,2026-03-02T10:00:00Z\n"
    )
    assert upload(client, "merchant", content).status_code == 201
    as_provider = upload(client, "provider", content)
    assert as_provider.status_code == 422  # provider needs fee and settlement_ref columns


def test_concurrent_uploads_of_same_file_create_one_batch(
    test_engine: Engine, db_session: Session
) -> None:
    content = bank_csv(*(f"C{i},2026-03-03T09:00:00Z,NGN,{i}.00,x" for i in range(1, 200)))
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)

    def run(_: int) -> tuple[int, bool]:
        with factory() as session:
            outcome = import_file(session, Source.BANK, "c.csv", content)
            return outcome.batch.id, outcome.replayed

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(run, range(4)))

    assert len({batch_id for batch_id, _ in results}) == 1
    assert sum(1 for _, replayed in results if not replayed) == 1
    assert count(db_session, ImportBatch) == 1
    assert count(db_session, BankTransaction) == 199


# --- row-level idempotency: overlaps and conflicts -----------------------------------


def test_overlapping_file_skips_identical_rows(client: TestClient, db_session: Session) -> None:
    upload(
        client,
        "bank",
        bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,a", "B2,2026-03-03T09:00:00Z,NGN,2.00,b"),
    )
    # Overlap: B2 is identical (even spelled differently), B3 is new.
    second = upload(
        client,
        "bank",
        bank_csv("B2,2026-03-03T10:00:00+01:00,ngn,2,b", "B3,2026-03-03T09:00:00Z,NGN,3.00,c"),
    ).json()
    assert (second["inserted_rows"], second["duplicate_rows"], second["conflict_rows"]) == (1, 1, 0)
    assert count(db_session, BankTransaction) == 3


def test_conflicting_row_is_rejected_and_original_kept(
    client: TestClient, db_session: Session
) -> None:
    first = upload(client, "bank", bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,original")).json()
    second = upload(
        client,
        "bank",
        bank_csv(
            "B1,2026-03-03T09:00:00Z,NGN,999.00,tampered", "B2,2026-03-03T09:00:00Z,NGN,2.00,new"
        ),
    ).json()

    assert (second["inserted_rows"], second["conflict_rows"]) == (1, 1)
    conflict = second["conflicts"][0]
    assert conflict["line"] == 2
    assert conflict["external_id"] == "B1"
    assert conflict["existing_batch_id"] == first["id"]
    assert conflict["differences"] == {
        "amount_minor": {"existing": 100, "incoming": 99_900},
        "description": {"existing": "original", "incoming": "tampered"},
    }
    original = db_session.scalars(
        select(BankTransaction).where(BankTransaction.external_id == "B1")
    ).one()
    assert original.amount_minor == 100 and original.description == "original"


def test_duplicate_and_conflict_within_one_file(client: TestClient, db_session: Session) -> None:
    body = upload(
        client,
        "bank",
        bank_csv(
            "B1,2026-03-03T09:00:00Z,NGN,1.00,a",
            "B1,2026-03-03T09:00:00Z,NGN,1.00,a",  # exact repeat -> duplicate
            "B1,2026-03-03T09:00:00Z,NGN,5.00,a",  # same id, different amount -> conflict
        ),
    ).json()
    assert (body["inserted_rows"], body["duplicate_rows"], body["conflict_rows"]) == (1, 1, 1)
    assert body["conflicts"][0]["line"] == 4
    assert db_session.scalars(select(BankTransaction)).one().amount_minor == 100


# --- partial success and whole-file failures -----------------------------------------


def test_bad_rows_reported_and_stored_while_good_rows_import(
    client: TestClient, db_session: Session
) -> None:
    body = upload(
        client,
        "bank",
        bank_csv(
            "B1,2026-03-03T09:00:00Z,NGN,1.00,ok",
            "B2,not-a-date,NGN,1.00,x",
            "B3,2026-03-03T09:00:00Z,NGN,1.,x",
        ),
    ).json()
    assert (body["total_rows"], body["inserted_rows"], body["error_rows"]) == (3, 1, 2)
    assert [e["line"] for e in body["errors"]] == [3, 4]

    stored = client.get(f"/imports/{body['id']}").json()
    assert stored["errors"] == body["errors"]  # auditable after the response is gone
    assert count(db_session, BankTransaction) == 1


def test_missing_columns_refuse_file_and_store_nothing(
    client: TestClient, db_session: Session
) -> None:
    response = upload(client, "bank", b"external_id,amount\nB1,1.00\n")
    assert response.status_code == 422
    assert set(response.json()["detail"]["missing_columns"]) == {
        "occurred_at",
        "currency",
        "description",
    }
    assert count(db_session, ImportBatch) == 0


def test_non_utf8_file_is_refused(client: TestClient, db_session: Session) -> None:
    response = upload(
        client,
        "bank",
        (BANK_HEADER + "B1,2026-03-03T09:00:00Z,NGN,1.00,caf\xe9\n").encode("cp1252"),
    )
    assert response.status_code == 422
    assert "UTF-8" in response.json()["detail"]["message"]
    assert count(db_session, ImportBatch) == 0


def test_excel_bom_file_is_accepted(client: TestClient) -> None:
    response = upload(
        client, "bank", b"\xef\xbb\xbf" + bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,x")
    )
    assert response.status_code == 201
    assert response.json()["inserted_rows"] == 1


def test_file_over_limit_is_refused(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, db_session: Session
) -> None:
    monkeypatch.setattr("app.api.imports.get_settings", lambda: Settings(max_upload_bytes=100))
    response = upload(
        client, "bank", bank_csv(*(f"B{i},2026-03-03T09:00:00Z,NGN,1.00,x" for i in range(10)))
    )
    assert response.status_code == 413
    assert count(db_session, ImportBatch) == 0


def test_file_exactly_at_limit_is_accepted(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    content = bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,x")
    monkeypatch.setattr(
        "app.api.imports.get_settings", lambda: Settings(max_upload_bytes=len(content))
    )
    assert upload(client, "bank", content).status_code == 201


def test_unknown_source_is_rejected(client: TestClient) -> None:
    assert upload(client, "crypto", bank_csv()).status_code == 422


def test_header_only_file_creates_an_empty_batch(client: TestClient) -> None:
    body = upload(client, "bank", BANK_HEADER.encode()).json()
    assert (body["total_rows"], body["inserted_rows"]) == (0, 0)


# --- listing -------------------------------------------------------------------------


def test_list_imports_newest_first_and_filter_by_source(client: TestClient) -> None:
    upload(client, "bank", bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,x"))
    upload(
        client,
        "merchant",
        b"external_id,reference,kind,status,amount,currency,occurred_at\nM1,R1,payment,paid,1.00,NGN,2026-03-02T10:00:00Z\n",
    )
    all_batches = client.get("/imports").json()
    assert [b["source"] for b in all_batches] == ["merchant", "bank"]
    assert [b["source"] for b in client.get("/imports?source=bank").json()] == ["bank"]
    assert client.get("/imports/999999").status_code == 404


# --- database-level guarantees (not just code checks) --------------------------------


def test_db_unique_constraint_blocks_duplicate_external_id(
    client: TestClient, db_session: Session
) -> None:
    upload(client, "bank", bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,x"))
    batch_id = db_session.scalar(select(ImportBatch.id))
    with pytest.raises(IntegrityError, match="uq_bank_transactions_external_id"):
        db_session.execute(
            text(
                "INSERT INTO bank_transactions (external_id, line_number, row_hash, raw,"
                " import_batch_id,"
                " occurred_at, currency, amount_minor, description)"
                " VALUES ('B1', 2, 'h', '{}', :b, now(), 'NGN', 1, '')"
            ),
            {"b": batch_id},
        )


def test_db_unique_constraint_blocks_duplicate_file_hash(db_session: Session) -> None:
    for _ in range(2):
        db_session.add(
            ImportBatch(
                source="bank",
                filename="f",
                file_sha256="a" * 64,
                file_size=1,
                errors=[],
                conflicts=[],
            )
        )
    with pytest.raises(IntegrityError, match="uq_import_batches_source_sha256"):
        db_session.flush()


@pytest.mark.parametrize("model", [BankTransaction, MerchantTransaction])
def test_raw_records_cannot_be_updated_or_deleted(
    client: TestClient, db_session: Session, model
) -> None:
    upload(client, "bank", bank_csv("B1,2026-03-03T09:00:00Z,NGN,1.00,x"))
    upload(
        client,
        "merchant",
        b"external_id,reference,kind,status,amount,currency,occurred_at\nM1,R1,payment,paid,1.00,NGN,2026-03-02T10:00:00Z\n",
    )
    with pytest.raises(DBAPIError, match="immutable"):
        db_session.execute(update(model).values(amount_minor=1))
    db_session.rollback()
    with pytest.raises(DBAPIError, match="immutable"):
        db_session.execute(text(f"DELETE FROM {model.__tablename__}"))
