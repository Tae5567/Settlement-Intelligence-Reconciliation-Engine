"""CLI: run one reconciliation synchronously.  python -m app.reconciliation"""

import json

from app.db import SessionLocal
from app.reconciliation.service import create_run, execute_run


def main() -> None:
    with SessionLocal() as db:
        run = create_run(db, triggered_by="cli")
        run = execute_run(db, run.id)
        print(f"run #{run.id}: {run.status}")
        print(json.dumps(run.stats, indent=2))


if __name__ == "__main__":
    main()
