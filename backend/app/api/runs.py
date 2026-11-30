from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import get_db
from app.models import ReconciliationRun, RunStatus
from app.reconciliation.dispatch import Dispatcher, get_dispatcher
from app.reconciliation.service import create_run

router = APIRouter(prefix="/reconciliation-runs", tags=["reconciliation"])

# Serialises "is a run already active? if not, create one" across concurrent requests.
RUN_CREATE_LOCK_ID = 727_002
ACTIVE = (RunStatus.QUEUED.value, RunStatus.RUNNING.value)


class RunIn(BaseModel):
    triggered_by: str = Field(default="api", min_length=1, max_length=100)


class RunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    status: str
    triggered_by: str
    attempts: int
    task_id: str | None
    error: str | None
    stats: dict
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None


class RunCreatedOut(RunOut):
    # True when a run was already queued/running and is returned instead of a new one.
    deduplicated: bool = False


def _is_stale(run: ReconciliationRun) -> bool:
    last_activity = run.started_at or run.created_at
    limit = timedelta(minutes=get_settings().stuck_run_minutes)
    return last_activity < datetime.now(UTC) - limit


def _dispatch(
    db: Session, run: ReconciliationRun, dispatcher: Dispatcher, background: BackgroundTasks
) -> None:
    task_id = dispatcher(run.id, background)
    if task_id:
        run.task_id = task_id
        db.commit()


@router.post("", response_model=RunCreatedOut, status_code=status.HTTP_202_ACCEPTED)
def start_run(
    body: RunIn,
    response: Response,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    dispatcher: Dispatcher = Depends(get_dispatcher),
) -> RunCreatedOut:
    db.execute(select(func.pg_advisory_xact_lock(RUN_CREATE_LOCK_ID)))
    active = db.scalar(
        select(ReconciliationRun)
        .where(ReconciliationRun.status.in_(ACTIVE))
        .order_by(ReconciliationRun.id)
        .limit(1)
    )
    if active is not None and _is_stale(active):
        # A run this old was interrupted (worker died, or an inline run was killed when
        # a free host went to sleep). Fail it explicitly so it can't block new runs.
        active.status = RunStatus.FAILED.value
        active.error = "interrupted: no progress within STUCK_RUN_MINUTES; superseded by a new run"
        active.finished_at = datetime.now(UTC)
        active = None
    if active is not None:
        # Clicking "Run" twice shouldn't queue two identical jobs.
        db.commit()
        response.status_code = status.HTTP_200_OK
        return RunCreatedOut(**RunOut.model_validate(active).model_dump(), deduplicated=True)

    run = create_run(db, triggered_by=body.triggered_by)  # commits, releasing the lock
    _dispatch(db, run, dispatcher, background)
    return RunCreatedOut(**RunOut.model_validate(run).model_dump())


@router.get("", response_model=list[RunOut])
def list_runs(
    limit: int = Query(default=20, ge=1, le=200), db: Session = Depends(get_db)
) -> list[ReconciliationRun]:
    return list(
        db.scalars(select(ReconciliationRun).order_by(ReconciliationRun.id.desc()).limit(limit))
    )


@router.get("/{run_id}", response_model=RunOut)
def get_run(run_id: int, db: Session = Depends(get_db)) -> ReconciliationRun:
    run = db.get(ReconciliationRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    return run


@router.post("/{run_id}/retry", response_model=RunOut, status_code=status.HTTP_202_ACCEPTED)
def retry_run(
    run_id: int,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    dispatcher: Dispatcher = Depends(get_dispatcher),
) -> ReconciliationRun:
    run = db.scalar(
        select(ReconciliationRun).where(ReconciliationRun.id == run_id).with_for_update()
    )
    if run is None:
        raise HTTPException(status_code=404, detail="run not found")
    if run.status != RunStatus.FAILED.value:
        raise HTTPException(
            status_code=409, detail=f"only failed runs can be retried (status is {run.status})"
        )
    run.status = RunStatus.QUEUED.value
    db.commit()
    _dispatch(db, run, dispatcher, background)
    return run
