from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app import worker
from app.models import ReconciliationRun, RunStatus
from app.reconciliation.service import create_run
from app.worker import recover_stuck_runs, run_reconciliation_task
from tests.integration.helpers import import_dataset

# --- API (inline dispatcher, see conftest) ---------------------------------------------


def test_start_run_executes_and_status_is_queryable(
    client: TestClient, db_session: Session
) -> None:
    import_dataset(db_session)
    created = client.post("/reconciliation-runs", json={"triggered_by": "ana"})
    assert created.status_code == 202
    assert created.json()["status"] == "queued"  # the response is sent before the run starts

    run = client.get(f"/reconciliation-runs/{created.json()['id']}").json()
    assert run["status"] == "completed"  # background task ran after the response
    assert run["stats"]["findings_total"] == 17
    assert run["triggered_by"] == "ana"
    assert [r["id"] for r in client.get("/reconciliation-runs").json()] == [run["id"]]


def test_starting_while_a_run_is_active_returns_that_run(
    client: TestClient, db_session: Session
) -> None:
    active = create_run(db_session)  # queued, as if the worker hasn't picked it up yet
    response = client.post("/reconciliation-runs", json={})
    assert response.status_code == 200
    assert response.json()["id"] == active.id
    assert response.json()["deduplicated"] is True
    assert len(db_session.scalars(select(ReconciliationRun)).all()) == 1


def test_stale_active_run_does_not_block_new_runs(client: TestClient, db_session: Session) -> None:
    # e.g. an inline run killed when a free host went to sleep: stuck "running" forever.
    stuck = create_run(db_session)
    stuck.status, stuck.started_at = RunStatus.RUNNING.value, datetime.now(UTC) - timedelta(hours=3)
    db_session.commit()

    response = client.post("/reconciliation-runs", json={})
    assert response.status_code == 202
    assert response.json()["id"] != stuck.id
    db_session.refresh(stuck)
    assert stuck.status == "failed" and "interrupted" in stuck.error


def test_retry_failed_run(client: TestClient, db_session: Session) -> None:
    run = create_run(db_session)
    run.status, run.error = RunStatus.FAILED.value, "boom"
    db_session.commit()
    response = client.post(f"/reconciliation-runs/{run.id}/retry")
    assert response.status_code == 202
    assert client.get(f"/reconciliation-runs/{run.id}").json()["status"] == "completed"


def test_retry_only_allowed_for_failed_runs(client: TestClient, db_session: Session) -> None:
    run = create_run(db_session)
    assert client.post(f"/reconciliation-runs/{run.id}/retry").status_code == 409
    assert client.post("/reconciliation-runs/999999/retry").status_code == 404
    assert client.get("/reconciliation-runs/999999").status_code == 404


# --- Celery task (executed eagerly with .apply, no broker needed) ----------------------


@pytest.fixture
def task_db(test_engine: Engine, monkeypatch: pytest.MonkeyPatch, db_session: Session):
    factory = sessionmaker(bind=test_engine, expire_on_commit=False)
    monkeypatch.setattr(worker, "session_factory", factory)
    return db_session


def test_task_runs_reconciliation(task_db: Session) -> None:
    import_dataset(task_db)
    run = create_run(task_db)
    result = run_reconciliation_task.apply(args=[run.id]).get()
    assert result == {"run_id": run.id, "status": "completed", "attempts": 1}


def test_task_delivered_twice_is_a_noop(task_db: Session) -> None:
    run = create_run(task_db)
    run_reconciliation_task.apply(args=[run.id]).get()
    again = run_reconciliation_task.apply(args=[run.id]).get()
    assert again["attempts"] == 1  # second delivery did nothing


def test_transient_db_error_is_retried(task_db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    run = create_run(task_db)
    real = worker.execute_run
    calls = {"n": 0}

    def flaky(db, run_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        return real(db, run_id)

    monkeypatch.setattr(worker, "execute_run", flaky)
    result = run_reconciliation_task.apply(args=[run.id]).get()
    assert calls["n"] == 2
    assert result["status"] == "completed"


def test_logic_error_is_not_retried(task_db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    run = create_run(task_db)
    calls = {"n": 0}

    def broken(db, run_id):
        calls["n"] += 1
        raise ValueError("bad data")

    monkeypatch.setattr(worker, "execute_run", broken)
    outcome = run_reconciliation_task.apply(args=[run.id])
    assert outcome.failed()
    assert calls["n"] == 1


# --- recovery of stuck runs ----------------------------------------------------------


def test_recover_stuck_runs(db_session: Session) -> None:
    old = datetime.now(UTC) - timedelta(hours=2)
    stuck_queued = create_run(db_session)
    stuck_running = create_run(db_session)
    fresh = create_run(db_session)
    done = create_run(db_session)
    stuck_queued.created_at = old
    stuck_running.status, stuck_running.started_at = RunStatus.RUNNING.value, old
    done.status, done.created_at = RunStatus.COMPLETED.value, old
    db_session.commit()

    recovered = recover_stuck_runs(db_session, older_than=timedelta(minutes=30))
    assert sorted(recovered) == sorted([stuck_queued.id, stuck_running.id])
    db_session.refresh(stuck_running)
    assert stuck_running.status == "queued"
    assert "recovered" in stuck_running.error
    db_session.refresh(fresh)
    db_session.refresh(done)
    assert (fresh.status, done.status) == ("queued", "completed")


def test_recovered_run_executes_cleanly(task_db: Session) -> None:
    import_dataset(task_db)
    run = create_run(task_db)
    run.status, run.started_at = RunStatus.RUNNING.value, datetime.now(UTC) - timedelta(hours=1)
    task_db.commit()
    [run_id] = recover_stuck_runs(task_db, older_than=timedelta(minutes=30))
    result = run_reconciliation_task.apply(args=[run_id]).get()
    assert result["status"] == "completed"
