"""Read-only tools the investigation assistant may use.

Constraints, enforced here rather than trusted to the model:
  * the database transaction is READ ONLY: Postgres itself rejects any write;
  * only four narrow lookups exist; there is no free-form SQL;
  * searches are exact-match on whitelisted fields and capped in size;
  * every call is recorded in `calls` so the report can show its work.
"""

from datetime import datetime

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.models import SOURCE_MODELS, Discrepancy, SettlementBatch
from app.models.enums import Source
from app.reconciliation.service import latest_completed_run

MAX_SEARCH_RESULTS = 20
SEARCHABLE_FIELDS = {"external_id", "reference", "settlement_ref"}


class ToolError(ValueError):
    pass


def _row(source: str, rec) -> dict:
    out = {"source": source, "cite": f"{source}:{rec.id}"}
    for column in rec.__table__.columns:
        if column.key in ("row_hash", "import_batch_id", "line_number", "created_at"):
            continue
        value = getattr(rec, column.key)
        out[column.key] = value.isoformat() if isinstance(value, datetime) else value
    return out


class ReadOnlyTools:
    def __init__(self, db: Session):
        self._db = db
        self.calls: list[str] = []
        # End whatever transaction the session had, then start a read-only one. From here
        # on, an INSERT/UPDATE/DELETE fails inside Postgres, whatever the code tries.
        db.rollback()
        db.execute(text("SET TRANSACTION READ ONLY"))

    def close(self) -> None:
        self._db.rollback()

    def get_discrepancy(self, discrepancy_id: int) -> dict | None:
        self.calls.append(f"get_discrepancy({discrepancy_id})")
        d = self._db.get(Discrepancy, discrepancy_id)
        if d is None:
            return None
        return {
            "id": d.id,
            "type": d.type,
            "status": d.status,
            "currency": d.currency,
            "amount_minor": d.amount_minor,
            "summary": d.summary,
            "details": d.details,
            "records": d.records,
            "fingerprint": d.fingerprint,
        }

    def get_related_records(self, discrepancy_id: int) -> tuple[list[dict], list[str]]:
        """Records cited by the discrepancy, plus a list of citations that couldn't be found."""
        self.calls.append(f"get_related_records({discrepancy_id})")
        d = self._db.get(Discrepancy, discrepancy_id)
        if d is None:
            return [], []
        found, missing = [], []
        for c in d.records:
            try:
                model = SOURCE_MODELS[Source(c["source"])]
            except (KeyError, ValueError):
                missing.append(f"{c.get('source')}:{c.get('id')}")
                continue
            rec = self._db.get(model, c["id"])
            if rec is None:
                missing.append(f"{c['source']}:{c['id']}")
            else:
                found.append(_row(c["source"], rec))
        return found, missing

    def get_settlement_batch(self, settlement_ref: str) -> dict | None:
        self.calls.append(f"get_settlement_batch({settlement_ref!r})")
        run = latest_completed_run(self._db)
        if run is None:
            return None
        b = self._db.scalar(
            select(SettlementBatch).where(
                SettlementBatch.run_id == run.id, SettlementBatch.settlement_ref == settlement_ref
            )
        )
        if b is None:
            return None
        return {c.key: getattr(b, c.key) for c in b.__table__.columns}

    def search_records(self, source: str, field: str, value: str, limit: int = 10) -> list[dict]:
        self.calls.append(f"search_records({source!r}, {field!r}, {value!r})")
        try:
            model = SOURCE_MODELS[Source(source)]
        except ValueError as exc:
            raise ToolError(f"unknown source {source!r}") from exc
        if field not in SEARCHABLE_FIELDS or not hasattr(model, field):
            raise ToolError(f"cannot search {source} by {field!r}")
        limit = max(1, min(limit, MAX_SEARCH_RESULTS))
        rows = self._db.scalars(
            select(model).where(getattr(model, field) == value).order_by(model.id).limit(limit)
        )
        return [_row(source, r) for r in rows]
