"""Choosing the fee rule that applies to a payment."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass

from app.fees import FeeSchedule, calculate_fee
from app.models.settlement import ANY
from app.reconciliation.domain import ProviderRec


@dataclass(frozen=True)
class Rule:
    merchant_code: str
    provider_code: str
    currency: str
    schedule: FeeSchedule
    active: bool = True


def select_rule(
    rules: Sequence[Rule], *, merchant: str, provider: str, currency: str
) -> Rule | None:
    """Most specific active rule wins: exact merchant+provider, then merchant+*,
    then *+provider, then *+*. Currency must always match exactly."""
    preference = [(merchant, provider), (merchant, ANY), (ANY, provider), (ANY, ANY)]
    candidates = {
        (r.merchant_code, r.provider_code): r for r in rules if r.active and r.currency == currency
    }
    for scope in preference:
        if scope in candidates:
            return candidates[scope]
    return None


def fee_resolver(
    rules: Sequence[Rule], *, merchant: str, provider: str
) -> Callable[[ProviderRec], int | None]:
    """Build the engine's expected_fee callback. None means "no rule, can't judge"."""

    def expected_fee(p: ProviderRec) -> int | None:
        rule = select_rule(rules, merchant=merchant, provider=provider, currency=p.currency)
        return None if rule is None else calculate_fee(p.amount_minor, rule.schedule)

    return expected_fee
