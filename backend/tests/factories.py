"""Tiny builders for engine records, so tests state only what matters to them."""

from datetime import UTC, datetime, timedelta
from itertools import count

from app.reconciliation.domain import BankRec, MerchantRec, ProviderRec, SettlementRec

T0 = datetime(2026, 3, 2, 10, 0, tzinfo=UTC)
_ids = count(1)


def provider(
    reference: str = "PAY-1",
    *,
    kind: str = "payment",
    status: str = "success",
    amount: int = 100_000,
    fee: int = 0,
    currency: str = "NGN",
    at: datetime = T0,
    settlement_ref: str | None = None,
    external_id: str | None = None,
    id: int | None = None,  # noqa: A002
) -> ProviderRec:
    n = id or next(_ids)
    return ProviderRec(
        id=n,
        external_id=external_id or f"PRV-{n}",
        reference=reference,
        kind=kind,
        status=status,
        amount_minor=amount,
        fee_minor=fee,
        currency=currency,
        occurred_at=at,
        settlement_ref=settlement_ref,
    )


def merchant(
    reference: str = "PAY-1",
    *,
    kind: str = "payment",
    status: str = "paid",
    amount: int = 100_000,
    currency: str = "NGN",
    at: datetime = T0 - timedelta(seconds=5),
    external_id: str | None = None,
    id: int | None = None,  # noqa: A002
) -> MerchantRec:
    n = id or next(_ids)
    return MerchantRec(
        id=n,
        external_id=external_id or f"ORD-{n}",
        reference=reference,
        kind=kind,
        status=status,
        amount_minor=amount,
        currency=currency,
        occurred_at=at,
    )


def settlement(
    ref: str = "STL-1",
    *,
    gross: int = 0,
    fees: int = 0,
    refunds: int = 0,
    net: int | None = None,
    status: str = "success",
    currency: str = "NGN",
    at: datetime = T0 + timedelta(hours=16),
) -> SettlementRec:
    n = next(_ids)
    return SettlementRec(
        id=n,
        external_id=ref,
        occurred_at=at,
        currency=currency,
        gross_minor=gross,
        fees_minor=fees,
        refunds_minor=refunds,
        net_minor=gross - fees - refunds if net is None else net,
        status=status,
    )


def bank(
    amount: int,
    *,
    description: str = "",
    currency: str = "NGN",
    at: datetime = T0 + timedelta(days=1),
    external_id: str | None = None,
) -> BankRec:
    n = next(_ids)
    return BankRec(
        id=n,
        external_id=external_id or f"BNK-{n}",
        occurred_at=at,
        currency=currency,
        amount_minor=amount,
        description=description,
    )
