"""Database engine, session factory and declarative base."""

from collections.abc import Iterator

from sqlalchemy import Engine, MetaData, create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import get_settings

# A naming convention gives every constraint a predictable name. Alembic needs names to
# drop or alter constraints later, and predictable names make IntegrityErrors readable
# (e.g. "uq_import_batches_source" tells you exactly which rule was violated).
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)


def make_engine(url: str) -> Engine:
    return create_engine(
        url,
        # pool_pre_ping detects connections that died (e.g. Postgres restarted)
        # instead of failing the next request with a stale socket.
        pool_pre_ping=True,
        # Force the session time zone to UTC so timestamptz values come back in UTC
        # regardless of the server's or container's local time zone.
        connect_args={"options": "-c timezone=utc"},
    )


engine = make_engine(get_settings().database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
