"""Discrepancy status changes and the audit log.

Every change of status goes through this module, which writes a DiscrepancyEvent in
the same transaction, so the history can't drift from the current state.
"""

from datetime import UTC, datetime

from sqlalchemy.orm import Session

from app.models import SYSTEM_ACTOR, Discrepancy, DiscrepancyEvent, DiscrepancyStatus

CLOSED = {DiscrepancyStatus.RESOLVED.value, DiscrepancyStatus.WRITTEN_OFF.value}


def record_event(
    db: Session,
    d: Discrepancy,
    *,
    actor: str,
    action: str,
    run_id: int | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
    note: str | None = None,
) -> DiscrepancyEvent:
    event = DiscrepancyEvent(
        discrepancy_id=d.id,
        run_id=run_id,
        actor=actor,
        action=action,
        from_status=from_status,
        to_status=to_status,
        note=note,
    )
    db.add(event)
    return event


def apply_status(d: Discrepancy, new: DiscrepancyStatus, *, actor: str, note: str | None) -> str:
    """Set status and the resolution fields consistently; returns the old status."""
    old = d.status
    d.status = new.value
    d.updated_at = datetime.now(UTC)
    if new.value in CLOSED:
        d.resolved_at = d.updated_at
        d.resolved_by = actor
        d.resolution_note = note
    else:
        d.resolved_at = None
        d.resolved_by = None
        d.resolution_note = None
    return old


class TransitionError(ValueError):
    """The requested status change is not allowed."""


# The discrepancy lifecycle. Closed states can only be reopened, never jumped between,
# so "resolved -> written_off" always leaves an "open" step in the audit trail.
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    DiscrepancyStatus.OPEN.value: {
        DiscrepancyStatus.INVESTIGATING.value,
        DiscrepancyStatus.RESOLVED.value,
        DiscrepancyStatus.WRITTEN_OFF.value,
    },
    DiscrepancyStatus.INVESTIGATING.value: {
        DiscrepancyStatus.OPEN.value,
        DiscrepancyStatus.RESOLVED.value,
        DiscrepancyStatus.WRITTEN_OFF.value,
    },
    DiscrepancyStatus.RESOLVED.value: {DiscrepancyStatus.OPEN.value},
    DiscrepancyStatus.WRITTEN_OFF.value: {DiscrepancyStatus.OPEN.value},
}


def transition(
    db: Session, d: Discrepancy, new: DiscrepancyStatus, *, actor: str, note: str | None
) -> None:
    """A person changes a discrepancy's status. Caller commits."""
    actor = (actor or "").strip()
    note = (note or "").strip() or None
    if not actor:
        raise TransitionError("actor is required")
    if actor == SYSTEM_ACTOR:
        raise TransitionError(f"'{SYSTEM_ACTOR}' is reserved for automatic changes")
    if new.value not in ALLOWED_TRANSITIONS[d.status]:
        raise TransitionError(f"cannot move from '{d.status}' to '{new.value}'")
    if new.value in CLOSED and not note:
        # A closed discrepancy without an explanation is useless to the next auditor.
        raise TransitionError(f"a note is required to mark a discrepancy {new.value}")
    old = apply_status(d, new, actor=actor, note=note)
    record_event(
        db, d, actor=actor, action="status_changed", from_status=old, to_status=new.value, note=note
    )


def add_note(db: Session, d: Discrepancy, *, actor: str, note: str) -> None:
    actor, note = (actor or "").strip(), (note or "").strip()
    if not actor or not note:
        raise TransitionError("actor and note are required")
    d.updated_at = datetime.now(UTC)
    record_event(db, d, actor=actor, action="note_added", note=note)


def system_transition(
    db: Session, d: Discrepancy, new: DiscrepancyStatus, *, run_id: int, note: str
) -> None:
    old = apply_status(d, new, actor=SYSTEM_ACTOR, note=note)
    record_event(
        db,
        d,
        actor=SYSTEM_ACTOR,
        action="reopened" if new == DiscrepancyStatus.OPEN else "auto_resolved",
        run_id=run_id,
        from_status=old,
        to_status=new.value,
        note=note,
    )
