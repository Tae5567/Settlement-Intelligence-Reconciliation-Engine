"""How a queued run gets executed: on the Celery worker, or in-process.

The API depends on `get_dispatcher`, so tests (and the "inline" deployment mode) can
swap the mechanism without touching endpoint code.
"""

import logging
from collections.abc import Callable
from typing import Protocol

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import SessionLocal
from app.reconciliation.service import execute_run

log = logging.getLogger(__name__)


class Dispatcher(Protocol):
    def __call__(self, run_id: int, background: BackgroundTasks) -> str | None:
        """Schedule the run; return a task id if there is one."""


def celery_dispatcher(run_id: int, background: BackgroundTasks) -> str | None:
    from app.worker import run_reconciliation_task  # imported lazily: no Redis needed otherwise

    return run_reconciliation_task.delay(run_id).id


def make_inline_dispatcher(session_factory: Callable[[], Session]) -> Dispatcher:
    def run_in_process(run_id: int) -> None:
        with session_factory() as db:
            try:
                execute_run(db, run_id)
            except Exception:  # the run row already records the failure
                log.exception("inline reconciliation run %s failed", run_id)

    def dispatch(run_id: int, background: BackgroundTasks) -> str | None:
        # BackgroundTasks run after the response is sent, in the API process.
        background.add_task(run_in_process, run_id)
        return None

    return dispatch


def get_dispatcher() -> Dispatcher:
    if get_settings().task_mode == "inline":
        return make_inline_dispatcher(SessionLocal)
    return celery_dispatcher
