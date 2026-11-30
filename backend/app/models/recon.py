"""Reconciliation runs, match results, discrepancies and their audit trail.

These are kept apart from the raw records on purpose: raw rows say what each source
claimed; match results say what one run concluded; discrepancies are the long-lived
problems people work on, with a status history that survives re-runs.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import BigInteger, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.common import created_at_column, enum_check, enum_column
from app.reconciliation.domain import MatchMethod, Outcome


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class DiscrepancyStatus(StrEnum):
    OPEN = "open"
    INVESTIGATING = "investigating"
    RESOLVED = "resolved"
    WRITTEN_OFF = "written_off"


class MatchCategory(StrEnum):
    TRANSACTION = "transaction"
    SETTLEMENT = "settlement"
    BANK = "bank"


SYSTEM_ACTOR = "system"


class ReconciliationRun(Base):
    __tablename__ = "reconciliation_runs"
    __table_args__ = (enum_check("status", RunStatus),)

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    status: Mapped[str] = enum_column(RunStatus, nullable=False, default=RunStatus.QUEUED.value)
    triggered_by: Mapped[str] = mapped_column(String(100), nullable=False, default=SYSTEM_ACTOR)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    task_id: Mapped[str | None] = mapped_column(String(100))
    error: Mapped[str | None] = mapped_column(Text)
    stats: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    created_at: Mapped[datetime] = created_at_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MatchResult(Base):
    __tablename__ = "match_results"
    __table_args__ = (
        enum_check("category", MatchCategory),
        enum_check("outcome", Outcome),
        enum_check("method", MatchMethod),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliation_runs.id"), nullable=False, index=True
    )
    category: Mapped[str] = enum_column(MatchCategory, nullable=False)
    outcome: Mapped[str] = enum_column(Outcome, nullable=False)
    method: Mapped[str | None] = enum_column(MatchMethod)
    provider_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("provider_transactions.id"), index=True
    )
    merchant_transaction_id: Mapped[int | None] = mapped_column(
        ForeignKey("merchant_transactions.id"), index=True
    )
    settlement_report_id: Mapped[int | None] = mapped_column(ForeignKey("settlement_reports.id"))
    bank_transaction_id: Mapped[int | None] = mapped_column(ForeignKey("bank_transactions.id"))
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)


class Discrepancy(Base):
    __tablename__ = "discrepancies"
    __table_args__ = (
        enum_check("type", Outcome),
        enum_check("status", DiscrepancyStatus),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # "<type>:<subject>": the same problem found by a later run updates this row instead
    # of creating a duplicate. UNIQUE so even concurrent runs can't duplicate it.
    fingerprint: Mapped[str] = mapped_column(String(500), nullable=False, unique=True)
    type: Mapped[str] = enum_column(Outcome, nullable=False)
    status: Mapped[str] = enum_column(
        DiscrepancyStatus, nullable=False, default=DiscrepancyStatus.OPEN.value
    )
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount_minor: Mapped[int | None] = mapped_column(BigInteger)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, nullable=False, default=dict)
    # Citations: [{"source": "provider", "id": 12, "external_id": "PRV-..."}]
    records: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    first_seen_run_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliation_runs.id"), nullable=False
    )
    last_seen_run_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliation_runs.id"), nullable=False, index=True
    )
    created_at: Mapped[datetime] = created_at_column()
    updated_at: Mapped[datetime] = created_at_column()
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_by: Mapped[str | None] = mapped_column(String(100))
    resolution_note: Mapped[str | None] = mapped_column(Text)


class DiscrepancyEvent(Base):
    """Append-only audit log: who did what to which discrepancy, and when."""

    __tablename__ = "discrepancy_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    discrepancy_id: Mapped[int] = mapped_column(
        ForeignKey("discrepancies.id"), nullable=False, index=True
    )
    run_id: Mapped[int | None] = mapped_column(ForeignKey("reconciliation_runs.id"))
    actor: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = created_at_column()
