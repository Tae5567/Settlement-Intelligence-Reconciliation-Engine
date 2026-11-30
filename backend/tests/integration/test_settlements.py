import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.fees import FeeSchedule, calculate_fee
from app.models import Discrepancy, LedgerEntry, SettlementBatch
from app.models.settlement import FeeRule
from app.money import parse_minor_units
from app.reconciliation.service import create_run, execute_run
from tests.integration.helpers import import_dataset

ILLUSTRATIVE = dict(
    merchant_code="*",
    provider_code="*",
    currency="NGN",
    bps=140,
    flat_minor=5_000,
    cap_minor=180_000,
)


def add_rule(db: Session, **overrides) -> FeeRule:
    rule = FeeRule(**{**ILLUSTRATIVE, **overrides})
    db.add(rule)
    db.commit()
    return rule


def run(db: Session):
    return execute_run(db, create_run(db).id)


@pytest.fixture
def reconciled(db_session: Session):
    """Synthetic day imported, illustrative fee rule active, one completed run."""
    dataset = import_dataset(db_session)
    add_rule(db_session)
    return dataset, run(db_session)


def test_with_fee_rules_answer_key_is_still_exact(db_session: Session, reconciled) -> None:
    dataset, _ = reconciled
    keys = set(db_session.scalars(select(Discrepancy.fingerprint)))
    assert keys == {p["key"] for p in dataset.answer_key["problems"]}  # no fee_mismatch noise


def test_settlement_batches_have_expected_states(db_session: Session, reconciled) -> None:
    dataset, run_ = reconciled
    batches = {
        b.settlement_ref: b
        for b in db_session.scalars(
            select(SettlementBatch).where(SettlementBatch.run_id == run_.id)
        )
    }
    deduction = next(
        p for p in dataset.answer_key["problems"] if p["type"] == "unexplained_settlement_deduction"
    )
    missing = next(
        p for p in dataset.answer_key["problems"] if p["type"] == "settlement_missing_from_bank"
    )

    assert batches[deduction["settlement_ref"]].state == "short"
    assert batches[deduction["settlement_ref"]].outstanding_minor == 2_500_000
    assert batches[missing["settlement_ref"]].state == "awaiting_funds"
    settled = set(batches) - {deduction["settlement_ref"], missing["settlement_ref"]}
    assert [batches[r].state for r in settled] == ["settled"]


def test_ledger_balances_and_receivable_equals_outstanding(db_session: Session, reconciled) -> None:
    _, run_ = reconciled

    def total(direction: str, account: str | None = None) -> int:
        q = select(func.coalesce(func.sum(LedgerEntry.amount_minor), 0)).where(
            LedgerEntry.run_id == run_.id, LedgerEntry.direction == direction
        )
        if account:
            q = q.where(LedgerEntry.account == account)
        return db_session.scalar(q)

    assert total("debit") == total("credit")
    receivable = total("debit", "provider_receivable") - total("credit", "provider_receivable")
    owed = db_session.scalar(
        select(func.sum(SettlementBatch.outstanding_minor)).where(SettlementBatch.run_id == run_.id)
    )
    assert receivable == owed


def test_settlement_endpoints(client: TestClient, reconciled) -> None:
    dataset, _ = reconciled
    all_batches = client.get("/settlements").json()
    assert len(all_batches) == 3

    outstanding = client.get("/settlements/outstanding").json()
    assert sorted(b["state"] for b in outstanding) == ["awaiting_funds", "short"]

    ref = all_batches[0]["settlement_ref"]
    detail = client.get(f"/settlements/{ref}").json()
    assert detail["batch"]["settlement_ref"] == ref
    assert detail["transaction_count"] > 300
    assert {line["journal"] for line in detail["ledger"]} >= {f"{ref}:sales", f"{ref}:fees"}

    ledger = client.get("/ledger").json()
    assert ledger["balanced"] is True
    assert client.get("/settlements/NOPE").status_code == 404


def test_outstanding_view_follows_latest_run(
    client: TestClient, db_session: Session, reconciled
) -> None:
    run(db_session)  # a second run: the view must not double-count the first
    assert len(client.get("/settlements/outstanding").json()) == 2


def test_settlements_404_before_any_run(client: TestClient) -> None:
    assert client.get("/settlements").status_code == 404
    assert client.get("/ledger").status_code == 404
    assert client.get("/settlements/outstanding").json() == []


def test_different_fee_rule_flags_exactly_the_payments_it_disagrees_with(
    db_session: Session,
) -> None:
    dataset = import_dataset(db_session)
    add_rule(db_session, bps=150)  # the provider charged 1.40%; suppose the contract says 1.50%
    run(db_session)

    contract = FeeSchedule(bps=150, flat_minor=5_000, cap_minor=180_000)
    expected = {
        f"fee_mismatch:payment:{r['reference']}"
        for r in dataset.provider
        if r["kind"] == "payment"
        and r["status"] == "success"
        # payments at the cap cost the same under both schedules
        and calculate_fee(parse_minor_units(r["amount"]), contract) != parse_minor_units(r["fee"])
    }
    found = set(
        db_session.scalars(
            select(Discrepancy.fingerprint).where(Discrepancy.type == "fee_mismatch")
        )
    )
    assert expected  # sanity: the scenario really produces mismatches
    assert found == expected


def test_no_active_rules_means_provider_fees_are_trusted(db_session: Session) -> None:
    dataset = import_dataset(db_session)
    add_rule(db_session, bps=999, active=False)
    run(db_session)
    keys = set(db_session.scalars(select(Discrepancy.fingerprint)))
    assert keys == {p["key"] for p in dataset.answer_key["problems"]}


# --- fee rule API ---------------------------------------------------------------------


def test_fee_rule_api(client: TestClient) -> None:
    body = {"currency": "ngn", "bps": 140, "flat_minor": 5000, "cap_minor": 180000}
    created = client.post("/fee-rules", json=body)
    assert created.status_code == 201
    assert created.json()["currency"] == "NGN"
    assert created.json()["merchant_code"] == "*"

    assert client.post("/fee-rules", json=body).status_code == 409  # same scope

    listing = client.get("/fee-rules").json()
    assert "illustrative" in listing["disclaimer"].lower()
    assert len(listing["rules"]) == 1

    patched = client.patch(f"/fee-rules/{created.json()['id']}", json={"active": False}).json()
    assert patched["active"] is False
    assert client.patch("/fee-rules/999999", json={"active": False}).status_code == 404


@pytest.mark.parametrize(
    "body",
    [
        {"currency": "NGN", "bps": -1},
        {"currency": "NGN", "bps": 10_001},
        {"currency": "XYZ", "bps": 100},
        {"currency": "NGN", "bps": 100, "flat_minor": -5},
        {"currency": "NGN", "bps": 100, "cap_minor": -5},
    ],
)
def test_fee_rule_validation(client: TestClient, body: dict) -> None:
    assert client.post("/fee-rules", json=body).status_code == 422
