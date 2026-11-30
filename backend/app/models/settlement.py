"""Fee rules, settlement batches and ledger entries.

Settlement batches and ledger entries are *derived* per reconciliation run: they're the
accounting view of what the engine established, kept separate from both the raw records
and the match results.
"""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.common import created_at_column, enum_check, enum_column

ANY = "*"  # wildcard for merchant_code / provider_code in fee rules


class SettlementState(StrEnum):
    SETTLED = "settled"  # bank received exactly the expected net
    SHORT = "short"  # received less than expected
    OVER = "over"  # received more than expected
    AWAITING_FUNDS = "awaiting_funds"  # report says paid, no bank credit yet
    PENDING = "pending"  # report not final (pending/failed)
    MISSING_REPORT = "missing_report"  # transactions point at a batch with no report


class LedgerAccount(StrEnum):
    PROVIDER_RECEIVABLE = "provider_receivable"  # money the provider owes the merchant
    SALES = "sales"
    FEE_EXPENSE = "fee_expense"
    REFUNDS = "refunds"  # contra-revenue
    REVERSALS = "reversals"  # contra-revenue
    BANK = "bank"
    SUSPENSE = "suspense"  # money received that we can't yet explain


class Direction(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class FeeRule(Base):
    __tablename__ = "fee_rules"
    __table_args__ = (
        UniqueConstraint("merchant_code", "provider_code", "currency", name="uq_fee_rules_scope"),
        CheckConstraint("bps >= 0 AND bps <= 10000", name="bps_range"),
        CheckConstraint("flat_minor >= 0", name="flat_non_negative"),
        CheckConstraint("cap_minor IS NULL OR cap_minor >= 0", name="cap_non_negative"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # "*" instead of NULL for "any": NULLs are never equal in a UNIQUE constraint, so
    # NULL would allow two competing catch-all rules for the same currency.
    merchant_code: Mapped[str] = mapped_column(String(50), nullable=False, default=ANY)
    provider_code: Mapped[str] = mapped_column(String(50), nullable=False, default=ANY)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    bps: Mapped[int] = mapped_column(Integer, nullable=False)
    flat_minor: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    cap_minor: Mapped[int | None] = mapped_column(BigInteger)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    description: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    created_at: Mapped[datetime] = created_at_column()


class SettlementBatch(Base):
    __tablename__ = "settlement_batches"
    __table_args__ = (
        UniqueConstraint("run_id", "settlement_ref", name="uq_settlement_batches_run_ref"),
        enum_check("state", SettlementState),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliation_runs.id"), nullable=False, index=True
    )
    settlement_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    expected_gross_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_fees_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_refunds_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_adjustments_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    expected_net_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reported_net_minor: Mapped[int | None] = mapped_column(BigInteger)
    received_minor: Mapped[int | None] = mapped_column(BigInteger)
    # expected_net - received (0 when settled; the whole net when nothing arrived).
    outstanding_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    state: Mapped[str] = enum_column(SettlementState, nullable=False)
    settlement_report_id: Mapped[int | None] = mapped_column(ForeignKey("settlement_reports.id"))
    bank_transaction_id: Mapped[int | None] = mapped_column(ForeignKey("bank_transactions.id"))


class LedgerEntry(Base):
    """One side of a double-entry journal. Every journal's debits equal its credits."""

    __tablename__ = "ledger_entries"
    __table_args__ = (
        enum_check("account", LedgerAccount),
        enum_check("direction", Direction),
        CheckConstraint("amount_minor > 0", name="amount_positive"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("reconciliation_runs.id"), nullable=False, index=True
    )
    journal: Mapped[str] = mapped_column(String(150), nullable=False)  # groups balancing lines
    settlement_ref: Mapped[str | None] = mapped_column(String(100), index=True)
    account: Mapped[str] = enum_column(LedgerAccount, nullable=False)
    direction: Mapped[str] = enum_column(Direction, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    memo: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    source_records: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = created_at_column()
