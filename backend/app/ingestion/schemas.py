"""One Pydantic model per CSV source.

Each model turns a CSV row (all strings) into typed, normalised values, reusing the
money/timestamp helpers so every rule (integer kobo, no naive timestamps, ...) is
enforced in exactly one place.
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, StringConstraints, model_validator

from app.models.enums import Source
from app.money import normalize_currency, parse_minor_units
from app.timeutil import parse_aware_timestamp


def _lower(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


def _blank_to_none(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value.strip() if isinstance(value, str) else value


Money = Annotated[int, BeforeValidator(parse_minor_units)]
SignedMoney = Annotated[int, BeforeValidator(lambda v: parse_minor_units(v, allow_negative=True))]
Timestamp = Annotated[datetime, BeforeValidator(parse_aware_timestamp)]
Currency = Annotated[str, BeforeValidator(normalize_currency)]
Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class SourceRow(BaseModel):
    # extra="ignore": unknown columns are tolerated (they are still kept in `raw`).
    # frozen: a parsed row is a fact; nothing should mutate it afterwards.
    model_config = ConfigDict(extra="ignore", frozen=True)

    external_id: Identifier


class ProviderRow(SourceRow):
    reference: Identifier
    kind: Annotated[Literal["payment", "refund", "reversal"], BeforeValidator(_lower)]
    status: Annotated[Literal["success", "failed", "reversed"], BeforeValidator(_lower)]
    amount: Money
    fee: Money
    currency: Currency
    occurred_at: Timestamp
    settlement_ref: Annotated[str | None, BeforeValidator(_blank_to_none)] = None

    @model_validator(mode="after")
    def _fee_within_amount(self) -> "ProviderRow":
        if self.fee > self.amount:
            raise ValueError("fee cannot exceed amount")
        return self


class MerchantRow(SourceRow):
    reference: Identifier
    kind: Annotated[Literal["payment", "refund"], BeforeValidator(_lower)]
    status: Annotated[Literal["paid", "pending", "failed", "refunded"], BeforeValidator(_lower)]
    amount: Money
    currency: Currency
    occurred_at: Timestamp


class SettlementRow(SourceRow):
    occurred_at: Timestamp
    currency: Currency
    gross_amount: Money
    fees: Money
    refunds: Money
    # Net can legitimately be negative (refunds exceeding sales in a batch).
    net_amount: SignedMoney
    status: Annotated[Literal["success", "pending", "failed"], BeforeValidator(_lower)]


class BankRow(SourceRow):
    occurred_at: Timestamp
    currency: Currency
    amount: SignedMoney  # credits positive, debits negative
    description: Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)] = ""


ROW_MODELS: dict[Source, type[SourceRow]] = {
    Source.PROVIDER: ProviderRow,
    Source.MERCHANT: MerchantRow,
    Source.SETTLEMENT: SettlementRow,
    Source.BANK: BankRow,
}


def required_columns(source: Source) -> set[str]:
    """CSV columns that must be present in the header (optional fields included)."""
    return set(ROW_MODELS[source].model_fields)


def to_record_values(source: Source, row: SourceRow) -> dict:
    """Map a validated row to column values of the matching DB model."""
    if isinstance(row, ProviderRow):
        return {
            "external_id": row.external_id,
            "reference": row.reference,
            "kind": row.kind,
            "status": row.status,
            "amount_minor": row.amount,
            "fee_minor": row.fee,
            "currency": row.currency,
            "occurred_at": row.occurred_at,
            "settlement_ref": row.settlement_ref,
        }
    if isinstance(row, MerchantRow):
        return {
            "external_id": row.external_id,
            "reference": row.reference,
            "kind": row.kind,
            "status": row.status,
            "amount_minor": row.amount,
            "currency": row.currency,
            "occurred_at": row.occurred_at,
        }
    if isinstance(row, SettlementRow):
        return {
            "external_id": row.external_id,
            "occurred_at": row.occurred_at,
            "currency": row.currency,
            "gross_minor": row.gross_amount,
            "fees_minor": row.fees,
            "refunds_minor": row.refunds,
            "net_minor": row.net_amount,
            "status": row.status,
        }
    if isinstance(row, BankRow):
        return {
            "external_id": row.external_id,
            "occurred_at": row.occurred_at,
            "currency": row.currency,
            "amount_minor": row.amount,
            "description": row.description,
        }
    raise TypeError(f"unknown row type for source {source}")
