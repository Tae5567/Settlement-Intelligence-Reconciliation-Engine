"""Discrepancy lifecycle rules, tested without a database."""

import pytest

from app.models import Discrepancy, DiscrepancyStatus
from app.reconciliation.workflow import ALLOWED_TRANSITIONS, TransitionError, add_note, transition

S = DiscrepancyStatus


class FakeSession:
    """Collects what would be written, so the rules can be tested in isolation."""

    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)


def make(status: S = S.OPEN) -> Discrepancy:
    return Discrepancy(id=1, status=status.value, fingerprint="x", type="amount_mismatch")


ALL_PAIRS = [(a, b) for a in S for b in S if a != b]


@pytest.mark.parametrize(("start", "target"), ALL_PAIRS)
def test_transition_table(start: S, target: S) -> None:
    db, d = FakeSession(), make(start)
    allowed = target.value in ALLOWED_TRANSITIONS[start.value]
    if allowed:
        transition(db, d, target, actor="ana", note="checked with provider")
        assert d.status == target.value
        [event] = db.added
        assert (event.from_status, event.to_status, event.actor) == (
            start.value,
            target.value,
            "ana",
        )
    else:
        with pytest.raises(TransitionError):
            transition(db, d, target, actor="ana", note="n")
        assert d.status == start.value and db.added == []


def test_closed_states_cannot_jump_directly_to_each_other() -> None:
    assert ALLOWED_TRANSITIONS["resolved"] == {"open"}
    assert ALLOWED_TRANSITIONS["written_off"] == {"open"}


@pytest.mark.parametrize("target", [S.RESOLVED, S.WRITTEN_OFF])
@pytest.mark.parametrize("note", [None, "", "   "])
def test_closing_requires_a_note(target: S, note: str | None) -> None:
    with pytest.raises(TransitionError, match="note is required"):
        transition(FakeSession(), make(), target, actor="ana", note=note)


def test_moving_to_investigating_needs_no_note() -> None:
    d = make()
    transition(FakeSession(), d, S.INVESTIGATING, actor="ana", note=None)
    assert d.status == "investigating"


@pytest.mark.parametrize("actor", ["", "   ", None])
def test_actor_is_required(actor) -> None:
    with pytest.raises(TransitionError, match="actor"):
        transition(FakeSession(), make(), S.INVESTIGATING, actor=actor, note=None)


def test_system_actor_is_reserved() -> None:
    with pytest.raises(TransitionError, match="reserved"):
        transition(FakeSession(), make(), S.INVESTIGATING, actor="system", note=None)


def test_resolution_fields_set_on_close_and_cleared_on_reopen() -> None:
    d = make()
    transition(FakeSession(), d, S.RESOLVED, actor="ana", note="refund confirmed")
    assert (d.resolved_by, d.resolution_note) == ("ana", "refund confirmed")
    assert d.resolved_at is not None
    transition(FakeSession(), d, S.OPEN, actor="ben", note="provider reversed it")
    assert (d.resolved_by, d.resolution_note, d.resolved_at) == (None, None, None)


def test_add_note_records_event_without_changing_status() -> None:
    db, d = FakeSession(), make(S.INVESTIGATING)
    add_note(db, d, actor="ana", note="called the provider")
    assert d.status == "investigating"
    assert (db.added[0].action, db.added[0].note) == ("note_added", "called the provider")


def test_add_note_rejects_blank() -> None:
    with pytest.raises(TransitionError):
        add_note(FakeSession(), make(), actor="ana", note="  ")
