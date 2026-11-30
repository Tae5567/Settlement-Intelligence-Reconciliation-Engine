"""Shared pytest fixtures.

Unit tests need nothing from here. Integration tests request `db_session` or `client`,
which lazily build a fresh `recon_test` database by running the real Alembic migrations,
so every test run also proves the migrations work from an empty database.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.db import Base, get_db, make_engine
from app.main import create_app
from app.reconciliation.dispatch import get_dispatcher, make_inline_dispatcher

BACKEND_DIR = Path(__file__).resolve().parents[1]


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    # Mark tests by folder, so `pytest -m "not integration"` runs the fast suite
    # without anyone having to remember to decorate each test.
    for item in items:
        parts = Path(str(item.fspath)).parts
        if "integration" in parts:
            item.add_marker(pytest.mark.integration)
        if "agent_evals" in parts:
            item.add_marker(pytest.mark.agent_eval)


def _recreate_database(url: str) -> None:
    db_name = make_url(url).database
    # Guard rail: this function drops a database. Refuse anything that isn't
    # obviously a test database so a misconfigured env var can't wipe real data.
    if not db_name or not db_name.endswith("_test"):
        raise RuntimeError(f"refusing to recreate non-test database {db_name!r}")
    admin_url = make_url(url).set(database="postgres")
    # CREATE/DROP DATABASE cannot run inside a transaction, hence AUTOCOMMIT.
    admin = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)'))
            conn.execute(text(f'CREATE DATABASE "{db_name}"'))
    finally:
        admin.dispose()


def run_migrations(url: str, revision: str = "head", *, down: bool = False) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    # ConfigParser treats % as interpolation, so escape it in passwords.
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    if down:
        command.downgrade(cfg, revision)
    else:
        command.upgrade(cfg, revision)


@pytest.fixture(scope="session")
def test_database_url() -> str:
    return get_settings().test_database_url


@pytest.fixture(scope="session")
def test_engine(test_database_url: str) -> Iterator[Engine]:
    _recreate_database(test_database_url)
    run_migrations(test_database_url)
    engine = make_engine(test_database_url)
    yield engine
    engine.dispose()


@pytest.fixture
def db_session(test_engine: Engine) -> Iterator[Session]:
    """A session on recon_test. Every table is emptied after each test.

    We truncate rather than wrap each test in a rolled-back transaction because
    the code under test commits for real, and idempotency relies on unique
    constraints being checked across separate transactions.
    """
    factory = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()
        tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
        if tables:
            with test_engine.begin() as conn:
                conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))


@pytest.fixture
def client(test_engine: Engine, db_session: Session) -> Iterator[TestClient]:
    """An HTTP client for the app, wired to recon_test instead of the dev database."""
    factory = sessionmaker(bind=test_engine, autoflush=False, expire_on_commit=False)

    def _get_test_db() -> Iterator[Session]:
        session = factory()
        try:
            yield session
        finally:
            session.close()

    app = create_app()
    app.dependency_overrides[get_db] = _get_test_db
    # Runs execute in-process against recon_test, so API tests need no Celery or Redis.
    app.dependency_overrides[get_dispatcher] = lambda: make_inline_dispatcher(factory)
    with TestClient(app) as test_client:
        yield test_client
