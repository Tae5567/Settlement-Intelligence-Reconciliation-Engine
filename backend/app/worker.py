"""Celery application and the reconciliation task.

Start a worker:  celery -A app.worker worker --loglevel=INFO
"""

import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from celery import Celery
from celery.signals import worker_ready
from sqlalchemy import or_, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import SessionLocal
from app.models import ReconciliationRun, RunStatus
from app.reconciliation.service import execute_run

log = logging.getLogger(__name__)
settings = get_settings()

celery_app = Celery("reconciliation", broker=settings.redis_url, backend=settings.redis_url)
celery_app.conf.update(
    # acks_late + reject_on_worker_lost: a message is only acknowledged after the task
    # finishes. If the worker dies mid-run, Redis redelivers it to another worker.
    # That's safe only because execute_run is idempotent (a completed run is a no-op).
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    # Take one task at a time; reconciliation is heavy and serialised by a DB lock anyway.
    worker_prefetch_multiplier=1,
    task_serializer="json",
    result_serializer="json",
    accept_content=["json"],
    result_expires=24 * 3600,
    broker_connection_retry_on_startup=True,
)

# Tests point this at the recon_test session factory.
session_factory: Callable[[], Session] = SessionLocal


@celery_app.task(
    bind=True,
    name="reconciliation.run",
    # Retry only *transient* failures (database restarting, connection dropped). A bug
    # or bad data would fail the same way every time, so retrying it just wastes time.
    autoretry_for=(OperationalError,),
    retry_backoff=True,  # 1s, 2s, 4s, ... between attempts
    retry_backoff_max=60,
    retry_jitter=True,
    max_retries=3,
)
def run_reconciliation_task(self, run_id: int) -> dict:
    with session_factory() as db:
        run = execute_run(db, run_id)
        return {"run_id": run.id, "status": run.status, "attempts": run.attempts}


def recover_stuck_runs(db: Session, *, older_than: timedelta) -> list[int]:
    """Find runs left queued/running by a crash and put them back in the queue state.

    Returns their ids so the caller can enqueue them again. Re-running is safe: a run's
    results are written in one transaction, so a crashed attempt left nothing behind.
    """
    cutoff = datetime.now(UTC) - older_than
    stuck = db.scalars(
        select(ReconciliationRun)
        .where(
            or_(
                (ReconciliationRun.status == RunStatus.QUEUED.value)
                & (ReconciliationRun.created_at < cutoff),
                (ReconciliationRun.status == RunStatus.RUNNING.value)
                & (ReconciliationRun.started_at < cutoff),
            )
        )
        .with_for_update(skip_locked=True)
    ).all()
    for run in stuck:
        run.status = RunStatus.QUEUED.value
        run.error = "recovered after a worker interruption"
    db.commit()
    return [run.id for run in stuck]


@worker_ready.connect
def _requeue_on_startup(**_: object) -> None:
    with session_factory() as db:
        ids = recover_stuck_runs(db, older_than=timedelta(minutes=settings.stuck_run_minutes))
    for run_id in ids:
        log.warning("re-queueing stuck reconciliation run %s", run_id)
        run_reconciliation_task.delay(run_id)
