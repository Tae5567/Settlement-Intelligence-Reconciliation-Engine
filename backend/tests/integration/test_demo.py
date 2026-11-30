from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app import demo
from app.models import Discrepancy, ImportBatch, ReconciliationRun

SAMPLES = Path(__file__).resolve().parents[3] / "data" / "samples"


def test_demo_is_repeatable(
    test_engine, db_session: Session, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    if not SAMPLES.exists():
        pytest.skip("samples not available")
    monkeypatch.setattr(
        demo, "SessionLocal", sessionmaker(bind=test_engine, expire_on_commit=False)
    )
    monkeypatch.setattr("sys.argv", ["demo", "--samples", str(SAMPLES)])

    demo.main()
    demo.main()  # second time: files are replays, a new run finds the same problems

    out = capsys.readouterr().out
    assert "already imported" in out
    assert db_session.scalar(select(func.count()).select_from(ImportBatch)) == 4
    assert db_session.scalar(select(func.count()).select_from(ReconciliationRun)) == 2
    assert db_session.scalar(select(func.count()).select_from(Discrepancy)) == 17
