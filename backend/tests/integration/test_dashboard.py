from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Discrepancy
from app.money import parse_minor_units
from app.reconciliation.service import create_run, execute_run
from tests.integration.helpers import import_dataset


@pytest.fixture
def seeded(db_session: Session):
    dataset = import_dataset(db_session)
    execute_run(db_session, create_run(db_session).id)
    return dataset


def test_empty_dashboard(client: TestClient) -> None:
    body = client.get("/dashboard/summary").json()
    assert body["latest_run_id"] is None
    assert body["total_transaction_value_minor"] == 0
    assert body["requiring_investigation"] == {"count": 0, "amount_minor": 0}
    assert body["avg_time_to_resolve_seconds"] is None


def test_dashboard_numbers_match_the_dataset(client: TestClient, seeded) -> None:
    dataset = seeded
    body = client.get("/dashboard/summary").json()

    success = [r for r in dataset.provider if r["kind"] == "payment" and r["status"] == "success"]
    assert body["successful_payments"] == len(success)
    assert body["total_transaction_value_minor"] == sum(
        parse_minor_units(r["amount"]) for r in success
    )
    assert body["fees_and_deductions"]["charged_fees_minor"] == sum(
        parse_minor_units(r["fee"]) for r in success
    )

    s = body["settlements"]
    assert s["batches"] == 3
    assert s["by_state"] == {"settled": 1, "short": 1, "awaiting_funds": 1}
    assert s["expected_net_minor"] - s["received_minor"] == s["outstanding_minor"]

    counts = dataset.answer_key["counts"]
    assert (
        body["unmatched_transactions"]["count"]
        == counts["missing_in_merchant"] + counts["missing_in_provider"]
    )
    assert body["outstanding_refunds"]["count"] == counts["missing_refund"]
    assert body["fees_and_deductions"]["unexplained_deductions_minor"] == 2_500_000
    assert body["requiring_investigation"]["count"] == 17
    assert sum(t["count"] for t in body["requiring_investigation_by_type"]) == 17
    assert body["discrepancies_by_status"] == {"open": 17}


def test_resolving_moves_numbers_and_sets_average_time(
    client: TestClient, db_session: Session, seeded
) -> None:
    refunds = client.get("/discrepancies?type=missing_refund").json()["items"]
    for d in refunds:
        client.post(
            f"/discrepancies/{d['id']}/transitions",
            json={"to_status": "resolved", "actor": "ana", "note": "refund confirmed"},
        )
    # Make the timing deterministic: each took exactly two hours.
    for d in db_session.scalars(select(Discrepancy).where(Discrepancy.type == "missing_refund")):
        d.resolved_at = d.created_at + timedelta(hours=2)
    db_session.commit()

    body = client.get("/dashboard/summary").json()
    assert body["outstanding_refunds"]["count"] == 0
    assert body["requiring_investigation"]["count"] == 17 - len(refunds)
    assert body["resolved_count"] == len(refunds)
    assert body["avg_time_to_resolve_seconds"] == pytest.approx(7200)


def test_other_currency_is_empty(client: TestClient, seeded) -> None:
    body = client.get("/dashboard/summary?currency=USD").json()
    assert body["total_transaction_value_minor"] == 0
    assert body["requiring_investigation"]["count"] == 0
