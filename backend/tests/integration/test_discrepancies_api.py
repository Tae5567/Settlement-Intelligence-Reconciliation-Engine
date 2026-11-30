import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.reconciliation.service import create_run, execute_run
from tests.integration.helpers import import_dataset


@pytest.fixture
def seeded(client: TestClient, db_session: Session):
    dataset = import_dataset(db_session)
    execute_run(db_session, create_run(db_session).id)
    return dataset


def first_of(client: TestClient, type_: str) -> dict:
    return client.get(f"/discrepancies?type={type_}").json()["items"][0]


def test_list_filters_and_pagination(client: TestClient, seeded) -> None:
    page = client.get("/discrepancies?limit=5").json()
    assert page["total"] == 17 and len(page["items"]) == 5
    amounts = [d["amount_minor"] for d in page["items"]]
    assert amounts == sorted(amounts, reverse=True)  # biggest money first
    assert all(d["active"] for d in page["items"])

    assert client.get("/discrepancies?type=amount_mismatch").json()["total"] == 3
    both = client.get("/discrepancies?type=amount_mismatch&type=status_mismatch").json()
    assert both["total"] == 6
    assert client.get("/discrepancies?status=resolved").json()["total"] == 0
    assert client.get("/discrepancies?type=not_a_type").status_code == 422


def test_detail_includes_related_records_and_history(client: TestClient, seeded) -> None:
    d = first_of(client, "amount_mismatch")
    detail = client.get(f"/discrepancies/{d['id']}").json()
    sources = {r["source"] for r in detail["related_records"]}
    assert sources == {"provider", "merchant"}
    provider_rec = next(r for r in detail["related_records"] if r["source"] == "provider")
    assert (
        provider_rec["raw"]["reference"] == provider_rec["reference"]
    )  # original CSV row included
    assert detail["details"]["difference_minor"] != 0
    assert [e["action"] for e in detail["events"]] == ["detected"]
    assert client.get("/discrepancies/999999").status_code == 404


def test_settlement_discrepancy_detail_includes_batch(client: TestClient, seeded) -> None:
    d = first_of(client, "unexplained_settlement_deduction")
    detail = client.get(f"/discrepancies/{d['id']}").json()
    assert detail["settlement_batch"]["state"] == "short"
    assert detail["settlement_batch"]["outstanding_minor"] == 2_500_000


def test_full_lifecycle_with_audit_log(client: TestClient, seeded) -> None:
    d = first_of(client, "missing_refund")
    url = f"/discrepancies/{d['id']}"

    r = client.post(f"{url}/transitions", json={"to_status": "investigating", "actor": "ana"})
    assert r.status_code == 200 and r.json()["status"] == "investigating"

    r = client.post(f"{url}/notes", json={"actor": "ana", "note": "Emailed provider support"})
    assert r.status_code == 200

    r = client.post(
        f"{url}/transitions",
        json={
            "to_status": "resolved",
            "actor": "ben",
            "note": "Provider confirmed refund on 4 March",
        },
    )
    body = r.json()
    assert body["status"] == "resolved"
    assert (body["resolved_by"], body["resolution_note"]) == (
        "ben",
        "Provider confirmed refund on 4 March",
    )
    assert body["resolved_at"] is not None

    history = [(e["action"], e["actor"], e["from_status"], e["to_status"]) for e in body["events"]]
    assert history == [
        ("detected", "system", None, "open"),
        ("status_changed", "ana", "open", "investigating"),
        ("note_added", "ana", None, None),
        ("status_changed", "ben", "investigating", "resolved"),
    ]


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ({"to_status": "resolved", "actor": "ana"}, 409),  # closing needs a note
        ({"to_status": "open", "actor": "ana"}, 409),  # already open
        ({"to_status": "investigating", "actor": "system"}, 409),  # reserved actor
        ({"to_status": "investigating", "actor": ""}, 422),  # validation
        ({"to_status": "closed", "actor": "ana"}, 422),  # not a status
    ],
)
def test_invalid_transitions(client: TestClient, seeded, payload: dict, code: int) -> None:
    d = first_of(client, "status_mismatch")
    response = client.post(f"/discrepancies/{d['id']}/transitions", json=payload)
    assert response.status_code == code
    assert client.get(f"/discrepancies/{d['id']}").json()["status"] == "open"  # unchanged


def test_written_off_can_only_be_reopened(client: TestClient, seeded) -> None:
    d = first_of(client, "unexplained_bank_credit")
    url = f"/discrepancies/{d['id']}/transitions"
    client.post(url, json={"to_status": "written_off", "actor": "ana", "note": "Below threshold"})
    assert (
        client.post(url, json={"to_status": "resolved", "actor": "ana", "note": "x"}).status_code
        == 409
    )
    reopened = client.post(url, json={"to_status": "open", "actor": "ana"}).json()
    assert reopened["status"] == "open" and reopened["resolution_note"] is None


def test_human_status_survives_a_new_run(client: TestClient, db_session: Session, seeded) -> None:
    d = first_of(client, "missing_in_provider")
    client.post(
        f"/discrepancies/{d['id']}/transitions", json={"to_status": "investigating", "actor": "ana"}
    )
    execute_run(db_session, create_run(db_session).id)
    after = client.get(f"/discrepancies/{d['id']}").json()
    assert after["status"] == "investigating"
    assert after["active"] is True
