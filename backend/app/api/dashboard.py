"""Dashboard metrics. All amounts are integer minor units; the UI formats them."""

from datetime import datetime

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import Discrepancy, ProviderTransaction, SettlementBatch
from app.reconciliation.domain import Outcome
from app.reconciliation.service import latest_completed_run
from app.reconciliation.workflow import CLOSED

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

UNMATCHED_TYPES = (
    Outcome.MISSING_IN_MERCHANT,
    Outcome.MISSING_IN_PROVIDER,
    Outcome.AMBIGUOUS_MATCH,
)
WORKING = ("open", "investigating")


class CountAmount(BaseModel):
    count: int
    amount_minor: int


class TypeBreakdown(CountAmount):
    type: str


class SettlementTotals(BaseModel):
    batches: int
    expected_net_minor: int
    reported_net_minor: int
    received_minor: int
    outstanding_minor: int
    by_state: dict[str, int]


class FeesAndDeductions(BaseModel):
    expected_fees_minor: int  # what the fee rules say
    charged_fees_minor: int  # what the provider actually charged
    unexplained_deductions_minor: int  # open settlement deductions


class DashboardOut(BaseModel):
    currency: str
    latest_run_id: int | None
    latest_run_finished_at: datetime | None
    total_transaction_value_minor: int  # successful provider payments
    successful_payments: int
    settlements: SettlementTotals
    unmatched_transactions: CountAmount
    outstanding_refunds: CountAmount
    fees_and_deductions: FeesAndDeductions
    requiring_investigation: CountAmount
    requiring_investigation_by_type: list[TypeBreakdown]
    discrepancies_by_status: dict[str, int]
    resolved_count: int
    avg_time_to_resolve_seconds: float | None


def _count_amount(db: Session, *where) -> CountAmount:
    count, amount = db.execute(
        select(func.count(), func.coalesce(func.sum(Discrepancy.amount_minor), 0)).where(*where)
    ).one()
    return CountAmount(count=count, amount_minor=amount)


@router.get("/summary", response_model=DashboardOut)
def summary(currency: str = "NGN", db: Session = Depends(get_db)) -> DashboardOut:
    run = latest_completed_run(db)
    latest_id = run.id if run else None

    payments = db.execute(
        select(func.count(), func.coalesce(func.sum(ProviderTransaction.amount_minor), 0)).where(
            ProviderTransaction.kind == "payment",
            ProviderTransaction.status == "success",
            ProviderTransaction.currency == currency,
        )
    ).one()
    charged_fees = db.scalar(
        select(func.coalesce(func.sum(ProviderTransaction.fee_minor), 0)).where(
            ProviderTransaction.kind == "payment",
            ProviderTransaction.status == "success",
            ProviderTransaction.currency == currency,
        )
    )

    batch_filter = (SettlementBatch.run_id == latest_id, SettlementBatch.currency == currency)
    totals = db.execute(
        select(
            func.count(),
            func.coalesce(func.sum(SettlementBatch.expected_net_minor), 0),
            func.coalesce(func.sum(SettlementBatch.reported_net_minor), 0),
            func.coalesce(func.sum(SettlementBatch.received_minor), 0),
            func.coalesce(func.sum(SettlementBatch.outstanding_minor), 0),
            func.coalesce(func.sum(SettlementBatch.expected_fees_minor), 0),
        ).where(*batch_filter)
    ).one()
    by_state = dict(
        db.execute(
            select(SettlementBatch.state, func.count())
            .where(*batch_filter)
            .group_by(SettlementBatch.state)
        ).all()
    )

    # "Current" discrepancies: still detected by the latest run, in this currency.
    current = (Discrepancy.last_seen_run_id == latest_id, Discrepancy.currency == currency)
    working = Discrepancy.status.in_(WORKING)

    by_type = db.execute(
        select(Discrepancy.type, func.count(), func.coalesce(func.sum(Discrepancy.amount_minor), 0))
        .where(*current, working)
        .group_by(Discrepancy.type)
        .order_by(func.sum(Discrepancy.amount_minor).desc().nulls_last())
    ).all()
    by_status = dict(
        db.execute(
            select(Discrepancy.status, func.count())
            .where(Discrepancy.currency == currency)
            .group_by(Discrepancy.status)
        ).all()
    )
    resolved_count, avg_seconds = db.execute(
        select(
            func.count(),
            func.avg(func.extract("epoch", Discrepancy.resolved_at - Discrepancy.created_at)),
        ).where(Discrepancy.status.in_(CLOSED), Discrepancy.currency == currency)
    ).one()

    return DashboardOut(
        currency=currency,
        latest_run_id=latest_id,
        latest_run_finished_at=run.finished_at if run else None,
        total_transaction_value_minor=payments[1],
        successful_payments=payments[0],
        settlements=SettlementTotals(
            batches=totals[0],
            expected_net_minor=totals[1],
            reported_net_minor=totals[2],
            received_minor=totals[3],
            outstanding_minor=totals[4],
            by_state=by_state,
        ),
        unmatched_transactions=_count_amount(
            db, *current, working, Discrepancy.type.in_([t.value for t in UNMATCHED_TYPES])
        ),
        outstanding_refunds=_count_amount(
            db, *current, working, Discrepancy.type == Outcome.MISSING_REFUND.value
        ),
        fees_and_deductions=FeesAndDeductions(
            expected_fees_minor=totals[5],
            charged_fees_minor=charged_fees,
            unexplained_deductions_minor=_count_amount(
                db,
                *current,
                working,
                Discrepancy.type == Outcome.UNEXPLAINED_SETTLEMENT_DEDUCTION.value,
            ).amount_minor,
        ),
        requiring_investigation=_count_amount(db, *current, working),
        requiring_investigation_by_type=[
            TypeBreakdown(type=t, count=c, amount_minor=a) for t, c, a in by_type
        ],
        discrepancies_by_status=by_status,
        resolved_count=resolved_count,
        avg_time_to_resolve_seconds=float(avg_seconds) if avg_seconds is not None else None,
    )
