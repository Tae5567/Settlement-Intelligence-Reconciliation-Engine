from collections.abc import Iterator

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from app.db import get_db, make_engine
from app.main import create_app


def test_health_ok_against_real_database(client: TestClient) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "ok"}


def test_health_returns_503_when_database_unreachable() -> None:
    # Port 1 on localhost: nothing listens there, so the connection is refused quickly.
    dead_engine = make_engine("postgresql+psycopg://recon:recon@127.0.0.1:1/recon")
    factory = sessionmaker(bind=dead_engine)

    def _dead_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app = create_app()
    app.dependency_overrides[get_db] = _dead_db
    with TestClient(app) as client:
        response = client.get("/health")
    dead_engine.dispose()
    assert response.status_code == 503
    assert response.json()["database"] == "unreachable"


def test_tests_use_the_recon_test_database(db_session: Session) -> None:
    # Guards against a config mistake that would point tests at the dev database.
    assert db_session.execute(text("SELECT current_database()")).scalar_one() == "recon_test"


def test_session_time_zone_is_utc(db_session: Session) -> None:
    assert db_session.execute(text("SHOW timezone")).scalar_one() == "UTC"


def test_api_title_uses_plain_project_name(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()
    assert schema["info"]["title"] == "Settlement & Reconciliation Engine"


def test_every_router_is_mounted(client: TestClient) -> None:
    # Guards against a router being written but never included in create_app().
    paths = set(client.get("/openapi.json").json()["paths"])
    expected = {
        "/health",
        "/imports/{source}",
        "/imports",
        "/reconciliation-runs",
        "/reconciliation-runs/{run_id}",
        "/discrepancies",
        "/discrepancies/{discrepancy_id}/transitions",
        "/fee-rules",
        "/settlements",
        "/settlements/outstanding",
        "/ledger",
        "/dashboard/summary",
    }
    assert expected <= paths, expected - paths
