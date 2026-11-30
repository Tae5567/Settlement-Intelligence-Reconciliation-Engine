from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from app.ingestion.schemas import BankRow, MerchantRow, ProviderRow, SettlementRow

PROVIDER = {
    "external_id": "PRV-1",
    "reference": "PAY-1",
    "kind": "payment",
    "status": "success",
    "amount": "1500.00",
    "fee": "71.00",
    "currency": "NGN",
    "occurred_at": "2026-03-02T10:00:00+01:00",
    "settlement_ref": "STL-1",
}


def test_provider_row_parses_into_minor_units_and_utc() -> None:
    row = ProviderRow.model_validate(PROVIDER)
    assert row.amount == 150_000
    assert row.fee == 7_100
    assert row.occurred_at == datetime(2026, 3, 2, 9, 0, tzinfo=UTC)


def test_values_are_normalised() -> None:
    row = ProviderRow.model_validate(
        {
            **PROVIDER,
            "kind": " Payment ",
            "status": "SUCCESS",
            "currency": "ngn",
            "external_id": " PRV-1 ",
        }
    )
    assert (row.kind, row.status, row.currency, row.external_id) == (
        "payment",
        "success",
        "NGN",
        "PRV-1",
    )


def test_blank_settlement_ref_becomes_none() -> None:
    assert ProviderRow.model_validate({**PROVIDER, "settlement_ref": "  "}).settlement_ref is None


def test_extra_columns_are_ignored() -> None:
    row = ProviderRow.model_validate({**PROVIDER, "channel": "card"})
    assert not hasattr(row, "channel")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("amount", "15.005"),  # too many decimals
        ("amount", "-1.00"),  # negative payment amount
        ("amount", "NaN"),
        ("fee", "Infinity"),
        ("kind", "chargeback"),  # not in the vocabulary
        ("status", "pending"),  # provider has no pending status
        ("currency", "XYZ"),
        ("occurred_at", "2026-03-02T10:00:00"),  # naive timestamp
        ("external_id", ""),
        ("external_id", "x" * 101),
    ],
)
def test_provider_row_rejects_invalid_values(field: str, value: str) -> None:
    with pytest.raises(ValidationError) as exc_info:
        ProviderRow.model_validate({**PROVIDER, field: value})
    assert exc_info.value.errors()[0]["loc"][0] == field


def test_provider_fee_cannot_exceed_amount() -> None:
    with pytest.raises(ValidationError, match="fee cannot exceed amount"):
        ProviderRow.model_validate({**PROVIDER, "amount": "10.00", "fee": "10.01"})


def test_merchant_row_accepts_its_own_statuses_only() -> None:
    base = {
        k: PROVIDER[k] for k in ("external_id", "reference", "amount", "currency", "occurred_at")
    }
    assert (
        MerchantRow.model_validate({**base, "kind": "refund", "status": "refunded"}).status
        == "refunded"
    )
    with pytest.raises(ValidationError):
        MerchantRow.model_validate({**base, "kind": "payment", "status": "success"})
    with pytest.raises(ValidationError):
        MerchantRow.model_validate({**base, "kind": "reversal", "status": "paid"})


def test_settlement_row_allows_negative_net_but_not_negative_gross() -> None:
    row = {
        "external_id": "STL-1",
        "occurred_at": "2026-03-03T02:00:00Z",
        "currency": "NGN",
        "gross_amount": "100.00",
        "fees": "1.00",
        "refunds": "200.00",
        "net_amount": "-101.00",
        "status": "success",
    }
    assert SettlementRow.model_validate(row).net_amount == -10_100
    with pytest.raises(ValidationError):
        SettlementRow.model_validate({**row, "gross_amount": "-1.00"})


def test_settlement_row_is_not_checked_for_internal_consistency() -> None:
    # net != gross - fees - refunds is a reconciliation finding, not a parse error.
    row = SettlementRow.model_validate(
        {
            "external_id": "STL-1",
            "occurred_at": "2026-03-03T02:00:00Z",
            "currency": "NGN",
            "gross_amount": "100.00",
            "fees": "1.00",
            "refunds": "0.00",
            "net_amount": "50.00",
            "status": "success",
        }
    )
    assert row.net_amount == 5_000


def test_bank_row_debits_are_negative() -> None:
    row = BankRow.model_validate(
        {
            "external_id": "B1",
            "occurred_at": "2026-03-03T12:00:00+01:00",
            "currency": "NGN",
            "amount": "-4.00",
            "description": "SMS ALERT",
        }
    )
    assert row.amount == -400
