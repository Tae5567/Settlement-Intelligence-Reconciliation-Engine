from sqlalchemy import Engine, inspect

from app.db import Base
from tests.conftest import run_migrations


def test_migrations_downgrade_and_upgrade_cleanly(
    test_engine: Engine, test_database_url: str
) -> None:
    # Down to nothing and back up again: proves every downgrade() actually works.
    run_migrations(test_database_url, "base", down=True)
    assert set(inspect(test_engine).get_table_names()) <= {"alembic_version"}
    run_migrations(test_database_url, "head")
    assert set(Base.metadata.tables) <= set(inspect(test_engine).get_table_names())


def test_models_match_migrations(test_engine: Engine) -> None:
    # If someone edits a model but forgets a migration, autogenerate finds a diff.
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    with test_engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []
