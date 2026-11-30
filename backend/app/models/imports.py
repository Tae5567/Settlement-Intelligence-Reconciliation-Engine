"""Import batches and the four raw source-record tables.

Raw records are immutable facts about what each source said. They are never updated
(a database trigger enforces this; see migration 0001). Matching results, settlement
status and ledger entries live in their own tables and only *reference* these rows.
"""

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, declared_attr, mapped_column

from app.db import Base
from app.models.common import created_at_column, enum_check, enum_column
from app.models.enums import (
    MerchantKind,
    MerchantStatus,
    ProviderKind,
    ProviderStatus,
    SettlementStatus,
    Source,
)


class ImportBatch(Base):
    __tablename__ = "import_batches"
    __table_args__ = (
        # File-level idempotency lives in the database, not just in code: two
        # simultaneous uploads of the same file cannot both create a batch.
        UniqueConstraint("source", "file_sha256", name="uq_import_batches_source_sha256"),
        enum_check("source", Source),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    source: Mapped[str] = enum_column(Source, nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    inserted_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duplicate_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    conflict_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # Bad rows and conflicts are stored on the batch so they stay auditable after the
    # HTTP response is gone: [{"line": 7, "errors": [...]}, ...]
    errors: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    conflicts: Mapped[list] = mapped_column(JSONB, nullable=False, default=list)
    created_at: Mapped[datetime] = created_at_column()


class SourceRecordMixin:
    """Columns every raw source record has."""

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    # unique=True is the row-level idempotency guarantee: one row per external_id, ever.
    external_id: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # SHA-256 of the *normalised* values. Same hash = identical row (skip);
    # same external_id with a different hash = conflict (reject, keep the original).
    row_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # The original CSV row exactly as received, for audit and debugging.
    raw: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = created_at_column()

    @declared_attr
    def import_batch_id(cls) -> Mapped[int]:  # noqa: N805
        return mapped_column(ForeignKey("import_batches.id"), nullable=False, index=True)


class ProviderTransaction(SourceRecordMixin, Base):
    __tablename__ = "provider_transactions"
    __table_args__ = (
        enum_check("kind", ProviderKind),
        enum_check("status", ProviderStatus),
        CheckConstraint("amount_minor >= 0", name="amount_non_negative"),
        CheckConstraint("fee_minor >= 0", name="fee_non_negative"),
    )

    reference: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    kind: Mapped[str] = enum_column(ProviderKind, nullable=False)
    status: Mapped[str] = enum_column(ProviderStatus, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fee_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    settlement_ref: Mapped[str | None] = mapped_column(String(100), index=True)


class MerchantTransaction(SourceRecordMixin, Base):
    __tablename__ = "merchant_transactions"
    __table_args__ = (
        enum_check("kind", MerchantKind),
        enum_check("status", MerchantStatus),
        CheckConstraint("amount_minor >= 0", name="amount_non_negative"),
    )

    reference: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    kind: Mapped[str] = enum_column(MerchantKind, nullable=False)
    status: Mapped[str] = enum_column(MerchantStatus, nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SettlementReport(SourceRecordMixin, Base):
    """One row per settlement batch, as reported by the provider.

    Deliberately *not* validated for internal consistency at import time: a report whose
    net != gross - fees - refunds is a reconciliation finding, not a parse error.
    """

    __tablename__ = "settlement_reports"
    __table_args__ = (
        enum_check("status", SettlementStatus),
        CheckConstraint("gross_minor >= 0", name="gross_non_negative"),
        CheckConstraint("fees_minor >= 0", name="fees_non_negative"),
        CheckConstraint("refunds_minor >= 0", name="refunds_non_negative"),
    )

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    gross_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fees_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    refunds_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    net_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = enum_column(SettlementStatus, nullable=False)


class BankTransaction(SourceRecordMixin, Base):
    """A bank statement line. Credits are positive, debits negative."""

    __tablename__ = "bank_transactions"

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    amount_minor: Mapped[int] = mapped_column(BigInteger, nullable=False)
    description: Mapped[str] = mapped_column(String(500), nullable=False, default="")


SOURCE_MODELS: dict[Source, type[SourceRecordMixin]] = {
    Source.PROVIDER: ProviderTransaction,
    Source.MERCHANT: MerchantTransaction,
    Source.SETTLEMENT: SettlementReport,
    Source.BANK: BankTransaction,
}
