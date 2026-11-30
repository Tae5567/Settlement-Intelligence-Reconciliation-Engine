"""Database side of settlements: load fee rules, persist batches and ledger entries."""

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.fees import FeeSchedule
from app.models.settlement import FeeRule, LedgerEntry, SettlementBatch
from app.reconciliation.domain import ReconciliationResult
from app.reconciliation.engine import EngineConfig
from app.settlement.fees import Rule, fee_resolver
from app.settlement.ledger import build_ledger, outstanding, settlement_state


def load_rules(db: Session) -> list[Rule]:
    return [
        Rule(
            merchant_code=r.merchant_code,
            provider_code=r.provider_code,
            currency=r.currency,
            schedule=FeeSchedule(bps=r.bps, flat_minor=r.flat_minor, cap_minor=r.cap_minor),
            active=r.active,
        )
        for r in db.scalars(select(FeeRule))
    ]


def engine_config(db: Session) -> EngineConfig:
    settings = get_settings()
    rules = load_rules(db)
    if not any(r.active for r in rules):
        # No rules configured: the provider's own fees are taken as expected.
        return EngineConfig()
    return EngineConfig(
        expected_fee=fee_resolver(
            rules, merchant=settings.merchant_code, provider=settings.provider_code
        )
    )


def save_settlements(db: Session, run_id: int, result: ReconciliationResult) -> None:
    batches = [
        {
            "run_id": run_id,
            "settlement_ref": s.settlement_ref,
            "currency": s.currency or "NGN",
            "expected_gross_minor": s.expected_gross_minor,
            "expected_fees_minor": s.expected_fees_minor,
            "expected_refunds_minor": s.expected_refunds_minor,
            "expected_adjustments_minor": s.expected_adjustments_minor,
            "expected_net_minor": s.expected_net_minor,
            "reported_net_minor": s.reported_net_minor,
            "received_minor": s.received_minor,
            "outstanding_minor": outstanding(s),
            "state": settlement_state(s).value,
            "settlement_report_id": s.report_id,
            "bank_transaction_id": s.bank_id,
        }
        for s in result.settlements
    ]
    if batches:
        db.execute(insert(SettlementBatch), batches)

    lines = [
        {
            "run_id": run_id,
            "journal": line.journal,
            "settlement_ref": line.settlement_ref,
            "account": line.account.value,
            "direction": line.direction.value,
            "amount_minor": line.amount_minor,
            "currency": line.currency,
            "memo": line.memo,
            "source_records": list(line.source_records),
        }
        for line in build_ledger(result.settlements, result.findings)
    ]
    if lines:
        db.execute(insert(LedgerEntry), lines)
