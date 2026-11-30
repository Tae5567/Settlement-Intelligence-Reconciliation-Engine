"""Runs the engine against the database and persists the results.

The engine is pure; this module does the I/O around it:
  load raw records -> reconcile() -> save match results, upsert discrepancies.

One run's results are written in a single transaction, under a Postgres advisory lock
so two runs can never interleave their writes.
"""

from datetime import UTC, datetime

from sqlalchemy import func, insert, select
from sqlalchemy.orm import Session

from app.models import (
    SYSTEM_ACTOR,
    BankTransaction,
    Discrepancy,
    DiscrepancyStatus,
    MatchResult,
    MerchantTransaction,
    ProviderTransaction,
    ReconciliationRun,
    RunStatus,
    SettlementReport,
)
from app.reconciliation import workflow
from app.reconciliation.domain import (
    BankRec,
    Finding,
    MerchantRec,
    ProviderRec,
    ReconciliationResult,
    SettlementRec,
)
from app.reconciliation.engine import EngineConfig, reconcile
from app.settlement import service as settlement_service

# Arbitrary constant identifying "the reconciliation" lock in pg_advisory_xact_lock.
RECONCILIATION_LOCK_ID = 727_001


class RunNotFoundError(LookupError):
    pass


def _now() -> datetime:
    return datetime.now(UTC)


def create_run(db: Session, triggered_by: str = SYSTEM_ACTOR) -> ReconciliationRun:
    run = ReconciliationRun(status=RunStatus.QUEUED.value, triggered_by=triggered_by, stats={})
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def load_records(
    db: Session,
) -> tuple[list[ProviderRec], list[MerchantRec], list[SettlementRec], list[BankRec]]:
    provider = [
        ProviderRec(
            id=r.id,
            external_id=r.external_id,
            reference=r.reference,
            kind=r.kind,
            status=r.status,
            amount_minor=r.amount_minor,
            fee_minor=r.fee_minor,
            currency=r.currency,
            occurred_at=r.occurred_at,
            settlement_ref=r.settlement_ref,
        )
        for r in db.scalars(select(ProviderTransaction).order_by(ProviderTransaction.id))
    ]
    merchant = [
        MerchantRec(
            id=r.id,
            external_id=r.external_id,
            reference=r.reference,
            kind=r.kind,
            status=r.status,
            amount_minor=r.amount_minor,
            currency=r.currency,
            occurred_at=r.occurred_at,
        )
        for r in db.scalars(select(MerchantTransaction).order_by(MerchantTransaction.id))
    ]
    settlements = [
        SettlementRec(
            id=r.id,
            external_id=r.external_id,
            occurred_at=r.occurred_at,
            currency=r.currency,
            gross_minor=r.gross_minor,
            fees_minor=r.fees_minor,
            refunds_minor=r.refunds_minor,
            net_minor=r.net_minor,
            status=r.status,
        )
        for r in db.scalars(select(SettlementReport).order_by(SettlementReport.id))
    ]
    bank = [
        BankRec(
            id=r.id,
            external_id=r.external_id,
            occurred_at=r.occurred_at,
            currency=r.currency,
            amount_minor=r.amount_minor,
            description=r.description,
        )
        for r in db.scalars(select(BankTransaction).order_by(BankTransaction.id))
    ]
    return provider, merchant, settlements, bank


def execute_run(db: Session, run_id: int, config: EngineConfig | None = None) -> ReconciliationRun:
    """Execute a queued (or previously failed/interrupted) run. Safe to call twice.

    Idempotent: a run that already completed is returned untouched, so a task queue
    that delivers the same job twice can't double-write results.
    """
    run = db.get(ReconciliationRun, run_id)
    if run is None:
        raise RunNotFoundError(run_id)
    if run.status == RunStatus.COMPLETED.value:
        return run

    # Commit "running" on its own so the status endpoint can show progress.
    run.status = RunStatus.RUNNING.value
    run.started_at = _now()
    run.attempts += 1
    run.error = None
    db.commit()

    try:
        # Serialise runs. The lock is released automatically at commit/rollback.
        db.execute(select(func.pg_advisory_xact_lock(RECONCILIATION_LOCK_ID)))
        db.refresh(run)  # another worker may have finished this run while we waited
        if run.status == RunStatus.COMPLETED.value:
            db.commit()
            return run

        result = reconcile(*load_records(db), config=config or settlement_service.engine_config(db))
        _save_matches(db, run.id, result)
        _sync_discrepancies(db, run.id, result.findings)
        settlement_service.save_settlements(db, run.id, result)

        run.status = RunStatus.COMPLETED.value
        run.finished_at = _now()
        run.stats = result.stats()
        db.commit()
    except Exception as exc:
        # Nothing from this attempt was committed (single transaction), so the run can
        # be retried cleanly. Record the failure in a fresh transaction.
        db.rollback()
        run = db.get(ReconciliationRun, run_id)
        run.status = RunStatus.FAILED.value
        run.error = f"{type(exc).__name__}: {exc}"[:2000]
        run.finished_at = _now()
        db.commit()
        raise
    return run


def _save_matches(db: Session, run_id: int, result: ReconciliationResult) -> None:
    rows = [
        {
            "run_id": run_id,
            "category": m.category,
            "outcome": m.outcome.value,
            "method": m.method.value if m.method else None,
            "provider_transaction_id": m.provider_id,
            "merchant_transaction_id": m.merchant_id,
            "settlement_report_id": m.settlement_id,
            "bank_transaction_id": m.bank_id,
            "details": m.details,
        }
        for m in result.matches
    ]
    if rows:
        db.execute(insert(MatchResult), rows)


def _sync_discrepancies(db: Session, run_id: int, findings: list[Finding]) -> None:
    existing = {d.fingerprint: d for d in db.scalars(select(Discrepancy))}
    seen: set[str] = set()

    for f in findings:
        seen.add(f.key)
        d = existing.get(f.key)
        if d is None:
            d = Discrepancy(
                fingerprint=f.key,
                type=f.type.value,
                status=DiscrepancyStatus.OPEN.value,
                first_seen_run_id=run_id,
                last_seen_run_id=run_id,
            )
            _apply_facts(d, f)
            db.add(d)
            db.flush()
            workflow.record_event(
                db, d, actor=SYSTEM_ACTOR, action="detected", run_id=run_id, to_status=d.status
            )
            continue

        d.last_seen_run_id = run_id
        _apply_facts(d, f)  # facts may have changed (e.g. new rows in the batch)
        d.updated_at = _now()
        if d.status == DiscrepancyStatus.RESOLVED.value and d.resolved_by == SYSTEM_ACTOR:
            # The system closed it because it disappeared; it's back, so reopen.
            # A *person's* resolution is respected and never reopened automatically.
            workflow.system_transition(
                db,
                d,
                DiscrepancyStatus.OPEN,
                run_id=run_id,
                note=f"Detected again by run #{run_id}.",
            )

    for fingerprint, d in existing.items():
        if fingerprint in seen:
            continue
        if d.status in (DiscrepancyStatus.OPEN.value, DiscrepancyStatus.INVESTIGATING.value):
            # E.g. the missing merchant record has since been imported.
            workflow.system_transition(
                db,
                d,
                DiscrepancyStatus.RESOLVED,
                run_id=run_id,
                note=f"No longer detected by run #{run_id}; the underlying records now reconcile.",
            )


def _apply_facts(d: Discrepancy, f: Finding) -> None:
    d.currency = f.currency or "NGN"
    d.amount_minor = f.amount_minor
    d.summary = f.summary
    d.details = f.details
    d.records = [c.as_dict() for c in f.citations]


def latest_completed_run(db: Session) -> ReconciliationRun | None:
    return db.scalar(
        select(ReconciliationRun)
        .where(ReconciliationRun.status == RunStatus.COMPLETED.value)
        .order_by(ReconciliationRun.id.desc())
        .limit(1)
    )
