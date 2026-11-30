"""Column helpers shared by all models."""

from datetime import datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, String, func
from sqlalchemy.orm import Mapped, mapped_column


def enum_column(enum_cls: type[StrEnum], **kwargs) -> Mapped[str]:
    # Enums are stored as plain VARCHAR. Native Postgres enums need a migration
    # (ALTER TYPE) for every new value and can't easily drop values; VARCHAR plus
    # a CHECK constraint gives the same safety and is trivial to change.
    length = max(len(m.value) for m in enum_cls)
    return mapped_column(String(length), **kwargs)


def enum_check(column: str, enum_cls: type[StrEnum], name: str | None = None) -> CheckConstraint:
    values = ", ".join(f"'{m.value}'" for m in enum_cls)
    return CheckConstraint(f"{column} IN ({values})", name=name or f"{column}_valid")


def created_at_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now(), nullable=False)
