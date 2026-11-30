import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    SOURCE_MODELS,
    Discrepancy,
    DiscrepancyEvent,
    DiscrepancyStatus,
    MatchResult,
    ReconciliationRun,
    RunStatus,
)
from app.models.enums import Source
from app.reconciliation import service
from app.reconciliation.service import RunNotFoundError, create_run, execute_run
from tests.integration.helpers import import_csv, import_dataset


def run_once(db: Session) -> ReconciliationRun:
    return execute_run(db, create_run(db, triggered_by="test").id)


def discrepancy_keys(db: Session) -> set[str]:
    return set(db.scalars(select(Discrepancy.fingerprint)))


def test_end_to_end_finds_exactly_the_answer_key(db_session: Session) -> None:
    dataset = import_dataset(db_session)
    run = run_once(db_session)

    assert run.status == RunStatus.COMPLETED.value
    assert discrepancy_keys(db_session) == {p["key"] for p in dataset.answer_key["problems"]}
    assert run.stats["findings_total"] == len(dataset.answer_key["problems"])
    assert run.stats["secondary_matches"] == 3


def test_every_discrepancy_cites_stored_records_and_has_a_detected_event(
    db_session: Session,
) -> None:
    import_dataset(db_session)
    run_once(db_session)
    for d in db_session.scalars(select(Discrepancy)):
        assert d.records
        for citation in d.records:
            model = SOURCE_MODELS[Source(citation["source"])]
            stored = db_session.get(model, citation["id"])
            assert stored is not None and stored.external_id == citation["external_id"]
        events = db_session.scalars(
            select(DiscrepancyEvent).where(DiscrepancyEvent.discrepancy_id == d.id)
        ).all()
        assert [(e.action, e.actor, e.to_status) for e in events] == [
            ("detected", "system", "open")
        ]


def test_rerun_does_not_duplicate_discrepancies_and_keeps_status(db_session: Session) -> None:
    import_dataset(db_session)
    first = run_once(db_session)
    d = db_session.scalars(select(Discrepancy).order_by(Discrepancy.id)).first()
    d.status = DiscrepancyStatus.INVESTIGATING.value  # a person started working on it
    db_session.commit()

    second = run_once(db_session)
    assert db_session.scalar(select(func.count()).select_from(Discrepancy)) == 17
    db_session.refresh(d)
    assert d.status == DiscrepancyStatus.INVESTIGATING.value
    assert (d.first_seen_run_id, d.last_seen_run_id) == (first.id, second.id)
    # Match results belong to a run; each run has its own full set.
    per_run = dict(
        db_session.execute(
            select(MatchResult.run_id, func.count()).group_by(MatchResult.run_id)
        ).all()
    )
    assert per_run[first.id] == per_run[second.id]


def test_discrepancy_auto_resolves_when_missing_record_arrives(db_session: Session) -> None:
    dataset = import_dataset(db_session)
    run_once(db_session)
    problem = next(p for p in dataset.answer_key["problems"] if p["type"] == "missing_in_merchant")
    provider_row = next(
        r for r in dataset.provider if r["external_id"] == problem["provider_external_id"]
    )

    # The merchant's missing order turns up in a later export.
    import_csv(
        db_session,
        Source.MERCHANT,
        "external_id,reference,kind,status,amount,currency,occurred_at\n"
        f"ORD-LATE-1,{provider_row['reference']},payment,paid,{provider_row['amount']},NGN,{provider_row['occurred_at']}\n",
    )
    run2 = run_once(db_session)

    d = db_session.scalars(
        select(Discrepancy).where(Discrepancy.fingerprint == problem["key"])
    ).one()
    assert d.status == DiscrepancyStatus.RESOLVED.value
    assert d.resolved_by == "system"
    assert f"run #{run2.id}" in d.resolution_note
    last_event = db_session.scalars(
        select(DiscrepancyEvent)
        .where(DiscrepancyEvent.discrepancy_id == d.id)
        .order_by(DiscrepancyEvent.id.desc())
    ).first()
    assert (last_event.action, last_event.from_status, last_event.to_status) == (
        "auto_resolved",
        "open",
        "resolved",
    )


def test_human_resolution_is_not_reopened_but_system_resolution_is(db_session: Session) -> None:
    import_dataset(db_session)
    run_once(db_session)
    human, system = db_session.scalars(select(Discrepancy).order_by(Discrepancy.id).limit(2)).all()
    human.status, human.resolved_by = DiscrepancyStatus.WRITTEN_OFF.value, "analyst@example.com"
    system.status, system.resolved_by = DiscrepancyStatus.RESOLVED.value, "system"
    db_session.commit()

    run_once(db_session)  # both problems are still in the data
    db_session.refresh(human)
    db_session.refresh(system)
    assert human.status == DiscrepancyStatus.WRITTEN_OFF.value
    assert system.status == DiscrepancyStatus.OPEN.value


def test_completed_run_is_idempotent(db_session: Session) -> None:
    import_dataset(db_session)
    run = run_once(db_session)
    count_before = db_session.scalar(select(func.count()).select_from(MatchResult))
    again = execute_run(db_session, run.id)
    assert again.id == run.id and again.attempts == 1
    assert db_session.scalar(select(func.count()).select_from(MatchResult)) == count_before


def test_failed_run_leaves_no_partial_results_and_can_be_retried(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import_dataset(db_session)
    run = create_run(db_session)

    def boom(*args, **kwargs):
        raise RuntimeError("disk on fire")

    monkeypatch.setattr(service, "_sync_discrepancies", boom)  # fails after matches were written
    with pytest.raises(RuntimeError):
        execute_run(db_session, run.id)
    db_session.refresh(run)
    assert run.status == RunStatus.FAILED.value
    assert "disk on fire" in run.error
    assert db_session.scalar(select(func.count()).select_from(MatchResult)) == 0  # rolled back

    monkeypatch.undo()
    retried = execute_run(db_session, run.id)
    assert retried.status == RunStatus.COMPLETED.value
    assert retried.attempts == 2
    assert retried.error is None


def test_unknown_run_raises(db_session: Session) -> None:
    with pytest.raises(RunNotFoundError):
        execute_run(db_session, 999_999)


def test_empty_database_runs_cleanly(db_session: Session) -> None:
    run = run_once(db_session)
    assert run.status == RunStatus.COMPLETED.value
    assert run.stats["findings_total"] == 0
