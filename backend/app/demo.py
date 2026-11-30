"""One-command demo: import the committed sample day and reconcile it.

    docker compose exec api python -m app.demo

Safe to run repeatedly: re-importing the same files is a no-op (file SHA-256), and a
new run simply re-confirms the same discrepancies.
"""

import argparse
from pathlib import Path

from sqlalchemy import select

from app.db import SessionLocal
from app.ingestion.service import import_file
from app.models import FeeRule
from app.models.enums import Source
from app.models.settlement import ANY
from app.reconciliation.service import create_run, execute_run


def ensure_default_fee_rule(db) -> None:
    # Migration 0003 seeds this; recreate it if someone deleted it. Illustrative only.
    if (
        db.scalar(select(FeeRule).where(FeeRule.currency == "NGN", FeeRule.merchant_code == ANY))
        is None
    ):
        db.add(
            FeeRule(
                currency="NGN",
                bps=140,
                flat_minor=5_000,
                cap_minor=180_000,
                description="Illustrative only; not any real provider's pricing",
            )
        )
        db.commit()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--samples", type=Path, default=Path("/data/samples"))
    args = parser.parse_args()

    with SessionLocal() as db:
        ensure_default_fee_rule(db)
        for source in Source:
            path = args.samples / f"{source.value}.csv"
            outcome = import_file(db, source, path.name, path.read_bytes())
            b = outcome.batch
            note = "already imported" if outcome.replayed else "imported"
            print(
                f"{source.value:<10} {note:<16} rows={b.total_rows} "
                f"new={b.inserted_rows} errors={b.error_rows}"
            )
        run = execute_run(db, create_run(db, triggered_by="demo").id)
        print(f"run #{run.id}: {run.status}, {run.stats['findings_total']} discrepancies")
        for kind, count in run.stats["findings_by_type"].items():
            print(f"  {kind:<34} {count}")
    print("\nOpen the dashboard: http://localhost:5173  (API docs: http://localhost:8000/docs)")


if __name__ == "__main__":
    main()
