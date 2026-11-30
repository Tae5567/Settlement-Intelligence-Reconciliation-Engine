from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_db
from app.models import (
    SOURCE_MODELS,
    Discrepancy,
    DiscrepancyEvent,
    DiscrepancyStatus,
    SettlementBatch,
)
from app.models.enums import Source
from app.reconciliation import workflow
from app.reconciliation.domain import Outcome
from app.reconciliation.service import latest_completed_run

router = APIRouter(prefix="/discrepancies", tags=["discrepancies"])


class DiscrepancyOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    fingerprint: str
    type: str
    status: str
    currency: str
    amount_minor: int | None
    summary: str
    records: list[dict]
    first_seen_run_id: int
    last_seen_run_id: int
    created_at: datetime
    updated_at: datetime
    resolved_at: datetime | None
    resolved_by: str | None
    resolution_note: str | None
    # Still detected by the latest completed run? (False = only seen in older runs.)
    active: bool = False


class DiscrepancyPage(BaseModel):
    total: int
    items: list[DiscrepancyOut]


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    actor: str
    action: str
    from_status: str | None
    to_status: str | None
    note: str | None
    run_id: int | None
    created_at: datetime


class DiscrepancyDetailOut(DiscrepancyOut):
    details: dict
    related_records: list[dict]
    settlement_batch: dict | None
    events: list[EventOut]


class TransitionIn(BaseModel):
    to_status: DiscrepancyStatus
    actor: str = Field(min_length=1, max_length=100)
    note: str | None = Field(default=None, max_length=5000)


class NoteIn(BaseModel):
    actor: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=5000)


def _latest_run_id(db: Session) -> int | None:
    run = latest_completed_run(db)
    return run.id if run else None


def _out(d: Discrepancy, latest: int | None) -> DiscrepancyOut:
    return DiscrepancyOut.model_validate(d).model_copy(
        update={"active": d.last_seen_run_id == latest}
    )


@router.get("", response_model=DiscrepancyPage)
def list_discrepancies(
    status: list[DiscrepancyStatus] | None = Query(default=None),
    type: list[Outcome] | None = Query(default=None),  # noqa: A002
    active: bool | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> DiscrepancyPage:
    latest = _latest_run_id(db)
    stmt = select(Discrepancy)
    if status:
        stmt = stmt.where(Discrepancy.status.in_([s.value for s in status]))
    if type:
        stmt = stmt.where(Discrepancy.type.in_([t.value for t in type]))
    if active is not None:
        stmt = stmt.where(
            (Discrepancy.last_seen_run_id == latest)
            if active
            else (Discrepancy.last_seen_run_id != latest)
        )
    total = db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = db.scalars(
        stmt.order_by(Discrepancy.amount_minor.desc().nulls_last(), Discrepancy.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return DiscrepancyPage(total=total or 0, items=[_out(d, latest) for d in rows])


def _record_dict(source: str, rec) -> dict:
    data = {"source": source}
    for column in rec.__table__.columns:
        value = getattr(rec, column.key)
        data[column.key] = value.isoformat() if isinstance(value, datetime) else value
    return data


def _detail(db: Session, d: Discrepancy) -> DiscrepancyDetailOut:
    latest = _latest_run_id(db)
    related = []
    for citation in d.records:
        model = SOURCE_MODELS[Source(citation["source"])]
        rec = db.get(model, citation["id"])
        if rec is not None:
            related.append(_record_dict(citation["source"], rec))
    batch = None
    ref = d.details.get("settlement_ref")
    if ref and latest:
        b = db.scalar(
            select(SettlementBatch).where(
                SettlementBatch.run_id == latest, SettlementBatch.settlement_ref == ref
            )
        )
        if b is not None:
            batch = {c.key: getattr(b, c.key) for c in b.__table__.columns}
    events = db.scalars(
        select(DiscrepancyEvent)
        .where(DiscrepancyEvent.discrepancy_id == d.id)
        .order_by(DiscrepancyEvent.id)
    ).all()
    base = _out(d, latest).model_dump()
    return DiscrepancyDetailOut(
        **base,
        details=d.details,
        related_records=related,
        settlement_batch=batch,
        events=[EventOut.model_validate(e) for e in events],
    )


@router.get("/{discrepancy_id}", response_model=DiscrepancyDetailOut)
def get_discrepancy(discrepancy_id: int, db: Session = Depends(get_db)) -> DiscrepancyDetailOut:
    d = db.get(Discrepancy, discrepancy_id)
    if d is None:
        raise HTTPException(status_code=404, detail="discrepancy not found")
    return _detail(db, d)


def _locked(db: Session, discrepancy_id: int) -> Discrepancy:
    # Row lock: two people changing the same discrepancy at once are applied one after
    # the other, each validated against the status the other left behind.
    d = db.scalar(select(Discrepancy).where(Discrepancy.id == discrepancy_id).with_for_update())
    if d is None:
        raise HTTPException(status_code=404, detail="discrepancy not found")
    return d


@router.post("/{discrepancy_id}/transitions", response_model=DiscrepancyDetailOut)
def change_status(
    discrepancy_id: int, body: TransitionIn, db: Session = Depends(get_db)
) -> DiscrepancyDetailOut:
    d = _locked(db, discrepancy_id)
    try:
        workflow.transition(db, d, body.to_status, actor=body.actor, note=body.note)
    except workflow.TransitionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.commit()
    return _detail(db, d)


@router.post("/{discrepancy_id}/notes", response_model=DiscrepancyDetailOut)
def add_note(
    discrepancy_id: int, body: NoteIn, db: Session = Depends(get_db)
) -> DiscrepancyDetailOut:
    d = _locked(db, discrepancy_id)
    try:
        workflow.add_note(db, d, actor=body.actor, note=body.note)
    except workflow.TransitionError as exc:
        db.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    db.commit()
    return _detail(db, d)
