from collections import defaultdict

import pytest

from app.fees import ILLUSTRATIVE_SCHEDULE, FeeSchedule, calculate_fee
from app.models.settlement import Direction, LedgerAccount, SettlementState
from app.money import MoneyError
from app.reconciliation.domain import Citation, Finding, Outcome, SettlementSummary
from app.settlement.fees import Rule, fee_resolver, select_rule
from app.settlement.ledger import build_ledger, outstanding, settlement_state
from tests.factories import provider

# --- fee calculation -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        (100_000, 1_400 + 5_000),  # NGN 1,000.00: 1.4% = 14.00, + 50.00 flat
        (10_000_000, 140_000 + 5_000),  # NGN 100,000.00: 1,400 + 50 = 1,450.00 (under cap)
        (50_000_000, 180_000),  # NGN 500,000.00: 7,000 + 50 capped at 1,800.00
        (3_000, 3_000),  # NGN 30.00: fee would be 50.42, but never more than the amount
        (0, 0),
    ],
)
def test_illustrative_fee(amount: int, expected: int) -> None:
    assert calculate_fee(amount, ILLUSTRATIVE_SCHEDULE) == expected


def test_fee_rounds_half_even_on_the_percentage_part() -> None:
    # 1 bps of 5,000 minor = 0.5 -> 0 (even); of 15,000 = 1.5 -> 2 (even)
    schedule = FeeSchedule(bps=1, flat_minor=0)
    assert calculate_fee(5_000, schedule) == 0
    assert calculate_fee(15_000, schedule) == 2


def test_no_cap_means_no_cap() -> None:
    assert calculate_fee(100_000_000, FeeSchedule(bps=100, flat_minor=0)) == 1_000_000


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bps": -1, "flat_minor": 0},
        {"bps": 1, "flat_minor": -1},
        {"bps": 1, "flat_minor": 0, "cap_minor": -5},
    ],
)
def test_negative_schedule_values_rejected(kwargs: dict) -> None:
    with pytest.raises(MoneyError):
        FeeSchedule(**kwargs)


def test_negative_amount_rejected() -> None:
    with pytest.raises(MoneyError):
        calculate_fee(-1, ILLUSTRATIVE_SCHEDULE)


# --- rule selection --------------------------------------------------------------------


def rule(m: str, p: str, bps: int, currency: str = "NGN", active: bool = True) -> Rule:
    return Rule(m, p, currency, FeeSchedule(bps=bps, flat_minor=0), active)


RULES = [
    rule("*", "*", 100),
    rule("*", "prov", 200),
    rule("shop", "*", 300),
    rule("shop", "prov", 400),
]


@pytest.mark.parametrize(
    ("merchant", "provider_code", "bps"),
    [
        ("shop", "prov", 400),
        ("shop", "other", 300),
        ("other", "prov", 200),
        ("other", "other", 100),
    ],
)
def test_most_specific_rule_wins(merchant: str, provider_code: str, bps: int) -> None:
    chosen = select_rule(RULES, merchant=merchant, provider=provider_code, currency="NGN")
    assert chosen is not None and chosen.schedule.bps == bps


def test_inactive_rules_are_skipped() -> None:
    rules = [rule("*", "*", 100), rule("shop", "prov", 400, active=False)]
    assert select_rule(rules, merchant="shop", provider="prov", currency="NGN").schedule.bps == 100


def test_no_rule_for_currency_means_none() -> None:
    assert select_rule(RULES, merchant="shop", provider="prov", currency="USD") is None
    resolver = fee_resolver(RULES, merchant="shop", provider="prov")
    assert resolver(provider(currency="USD")) is None
    assert resolver(provider(amount=100_000)) == 4_000


# --- settlement states and ledger ------------------------------------------------------


def summary(**overrides) -> SettlementSummary:
    base = dict(
        settlement_ref="STL-1",
        currency="NGN",
        expected_gross_minor=100_000,
        expected_fees_minor=2_000,
        expected_refunds_minor=10_000,
        expected_adjustments_minor=-5_000,
        expected_net_minor=83_000,
        reported_net_minor=83_000,
        received_minor=83_000,
        report_id=1,
        bank_id=2,
        status="success",
    )
    return SettlementSummary(**{**base, **overrides})


@pytest.mark.parametrize(
    ("overrides", "state", "owed"),
    [
        ({}, SettlementState.SETTLED, 0),
        ({"received_minor": 80_000}, SettlementState.SHORT, 3_000),
        ({"received_minor": 90_000}, SettlementState.OVER, -7_000),
        ({"received_minor": None, "bank_id": None}, SettlementState.AWAITING_FUNDS, 83_000),
        ({"status": "pending", "received_minor": None}, SettlementState.PENDING, 83_000),
        (
            {"status": "missing_report", "received_minor": None},
            SettlementState.MISSING_REPORT,
            83_000,
        ),
    ],
)
def test_settlement_state_and_outstanding(
    overrides: dict, state: SettlementState, owed: int
) -> None:
    s = summary(**overrides)
    assert settlement_state(s) == state
    assert outstanding(s) == owed


def balances(lines) -> dict:
    out: dict = defaultdict(int)
    for line in lines:
        out[line.account] += (
            line.amount_minor if line.direction == Direction.DEBIT else -line.amount_minor
        )
    return out


@pytest.mark.parametrize("received", [83_000, 80_000, None])
def test_every_journal_balances_and_receivable_equals_outstanding(received: int | None) -> None:
    s = summary(received_minor=received)
    lines = build_ledger([s], [])
    by_journal: dict = defaultdict(int)
    for line in lines:
        assert line.amount_minor > 0
        by_journal[line.journal] += (
            line.amount_minor if line.direction == Direction.DEBIT else -line.amount_minor
        )
    assert all(total == 0 for total in by_journal.values())
    assert balances(lines)[LedgerAccount.PROVIDER_RECEIVABLE] == outstanding(s)


def test_zero_amounts_produce_no_lines() -> None:
    lines = build_ledger([summary(expected_refunds_minor=0, expected_adjustments_minor=0)], [])
    assert {line.journal for line in lines} == {"STL-1:sales", "STL-1:fees", "STL-1:receipt"}


def test_reversals_debit_reversals_account() -> None:
    lines = build_ledger([summary()], [])
    assert balances(lines)[LedgerAccount.REVERSALS] == 5_000


def test_unexplained_credit_goes_to_suspense() -> None:
    finding = Finding(
        type=Outcome.UNEXPLAINED_BANK_CREDIT,
        subject="BNK-9",
        currency="NGN",
        amount_minor=7_777,
        summary="",
        details={},
        citations=(Citation("bank", 9, "BNK-9"),),
    )
    lines = build_ledger([], [finding])
    assert balances(lines) == {LedgerAccount.BANK: 7_777, LedgerAccount.SUSPENSE: -7_777}
    assert lines[0].source_records == ({"source": "bank", "id": 9, "external_id": "BNK-9"},)
