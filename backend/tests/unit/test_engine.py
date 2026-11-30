"""Engine behaviour on small hand-built datasets: one rule per test."""

from datetime import timedelta

import pytest

from app.reconciliation.domain import MatchMethod, Outcome
from app.reconciliation.engine import EngineConfig, reconcile
from tests.factories import T0, bank, merchant, provider, settlement


def run(provider_recs=(), merchant_recs=(), settlements=(), bank_recs=(), **config):
    return reconcile(
        list(provider_recs),
        list(merchant_recs),
        list(settlements),
        list(bank_recs),
        EngineConfig(**config),
    )


def finding_types(result) -> list[str]:
    return sorted(f.type.value for f in result.findings)


def txn_outcomes(result) -> list[str]:
    return sorted(m.outcome.value for m in result.matches if m.category == "transaction")


# --- exact matching -------------------------------------------------------------------


def test_identical_records_match_by_reference() -> None:
    result = run([provider()], [merchant()])
    assert result.findings == []
    [match] = result.matches
    assert (match.outcome, match.method) == (Outcome.MATCHED, MatchMethod.REFERENCE)


def test_reference_match_requires_same_kind() -> None:
    # A refund with the payment's reference is a different record, not the payment.
    result = run([provider(kind="payment")], [merchant(kind="refund", status="refunded")])
    assert finding_types(result) == ["missing_in_merchant", "missing_refund"]


def test_amount_mismatch_is_flagged_with_difference() -> None:
    result = run([provider(amount=100_000)], [merchant(amount=99_900)])
    [f] = result.findings
    assert f.type == Outcome.AMOUNT_MISMATCH
    assert f.amount_minor == 100
    assert f.details["difference_minor"] == 100
    assert {c.source for c in f.citations} == {"provider", "merchant"}


def test_currency_difference_is_an_amount_mismatch() -> None:
    result = run([provider(currency="NGN")], [merchant(currency="USD")])
    assert finding_types(result) == ["amount_mismatch"]


@pytest.mark.parametrize(
    ("kind", "provider_status", "merchant_status", "consistent"),
    [
        ("payment", "success", "paid", True),
        ("payment", "success", "refunded", True),  # refund itself is matched separately
        ("payment", "success", "pending", False),  # merchant never updated
        ("payment", "success", "failed", False),
        ("payment", "failed", "failed", True),
        ("payment", "failed", "paid", False),  # the classic: merchant shipped, money never came
        ("payment", "reversed", "refunded", True),
        ("payment", "reversed", "paid", False),
        ("refund", "success", "refunded", True),
        ("refund", "success", "pending", False),
        ("refund", "failed", "failed", True),
    ],
)
def test_status_equivalence(
    kind: str, provider_status: str, merchant_status: str, consistent: bool
) -> None:
    result = run(
        [provider(kind=kind, status=provider_status)], [merchant(kind=kind, status=merchant_status)]
    )
    assert finding_types(result) == ([] if consistent else ["status_mismatch"])


def test_amount_and_status_mismatch_both_reported() -> None:
    result = run([provider(status="failed", amount=1)], [merchant(status="paid", amount=2)])
    assert finding_types(result) == ["amount_mismatch", "status_mismatch"]
    assert txn_outcomes(result) == ["amount_mismatch"]  # one pair, primary outcome


# --- missing records ------------------------------------------------------------------


def test_provider_only_payment_is_missing_in_merchant() -> None:
    result = run([provider()], [])
    assert finding_types(result) == ["missing_in_merchant"]
    assert result.findings[0].key == "missing_in_merchant:payment:PAY-1"


def test_merchant_only_payment_is_missing_in_provider() -> None:
    assert finding_types(run([], [merchant()])) == ["missing_in_provider"]


def test_merchant_only_refund_is_missing_refund() -> None:
    result = run([], [merchant(kind="refund", status="refunded")])
    assert finding_types(result) == ["missing_refund"]


def test_provider_only_refund_is_missing_in_merchant() -> None:
    result = run([provider(kind="refund")], [])
    assert [f.key for f in result.findings] == ["missing_in_merchant:refund:PAY-1"]


def test_reversals_are_not_matched_against_merchant_records() -> None:
    result = run([provider(kind="reversal", status="success")], [])
    assert result.findings == []


# --- ambiguity: never guess -----------------------------------------------------------


def test_duplicate_reference_on_one_side_is_ambiguous_not_guessed() -> None:
    p1, p2 = (
        provider("PAY-1", amount=100),
        provider("PAY-1", amount=100, at=T0 + timedelta(seconds=1)),
    )
    m = merchant("PAY-1", amount=100)
    result = run([p1, p2], [m])
    [f] = result.findings
    assert f.type == Outcome.AMBIGUOUS_MATCH
    assert {c.id for c in f.citations} == {p1.id, p2.id, m.id}
    assert txn_outcomes(result) == ["ambiguous_match"] * 3
    assert not any(m.outcome == Outcome.MATCHED for m in result.matches)


def test_secondary_match_when_exactly_one_candidate() -> None:
    result = run([provider("PAY-1")], [merchant("pay1")])
    assert result.findings == []
    assert result.matches[0].method == MatchMethod.AMOUNT_TIME


def test_secondary_match_still_checks_status() -> None:
    result = run([provider("PAY-1", status="failed")], [merchant("pay1", status="paid")])
    assert finding_types(result) == ["status_mismatch"]


def test_two_secondary_candidates_are_ambiguous() -> None:
    p = provider("PAY-1")
    m1 = merchant("A", at=T0 - timedelta(seconds=5))
    m2 = merchant("B", at=T0 + timedelta(seconds=5))
    result = run([p], [m1, m2])
    assert finding_types(result) == ["ambiguous_match"]
    assert result.findings[0].details["stage"] == "amount_time"


def test_secondary_requires_mutual_uniqueness() -> None:
    # One merchant record is the only candidate for two provider records: still ambiguous.
    p1 = provider("PAY-1", at=T0)
    p2 = provider("PAY-2", at=T0 + timedelta(minutes=1))
    m = merchant("X", at=T0 + timedelta(seconds=30))
    assert finding_types(run([p1, p2], [m])) == ["ambiguous_match"]


@pytest.mark.parametrize(
    ("offset", "matched"),
    [
        (timedelta(minutes=15), True),  # boundary is inclusive
        (timedelta(minutes=15, seconds=1), False),
        (-timedelta(minutes=15), True),
    ],
)
def test_secondary_time_window_boundary(offset: timedelta, matched: bool) -> None:
    result = run([provider("PAY-1", at=T0)], [merchant("X", at=T0 + offset)])
    assert (result.findings == []) is matched


def test_secondary_requires_same_amount_and_currency() -> None:
    assert len(run([provider("PAY-1", amount=100)], [merchant("X", amount=101)]).findings) == 2
    assert (
        len(run([provider("PAY-1", currency="NGN")], [merchant("X", currency="USD")]).findings) == 2
    )


def test_secondary_never_steals_a_reference_matched_record() -> None:
    p_exact, m_exact = provider("PAY-1"), merchant("PAY-1")
    p_orphan = provider("PAY-2", at=T0 + timedelta(seconds=2))  # same amount & time as m_exact
    result = run([p_exact, p_orphan], [m_exact])
    assert finding_types(result) == ["missing_in_merchant"]
    assert result.findings[0].citations[0].id == p_orphan.id


def test_repeated_keys_are_disambiguated() -> None:
    # Two provider-only payments sharing a reference must yield two distinct discrepancies.
    a = provider("PAY-1", amount=1, external_id="PRV-A")
    b = provider("PAY-1", amount=2, external_id="PRV-B", at=T0 + timedelta(hours=2))
    keys = [f.key for f in run([a, b], []).findings]
    assert keys == [
        "missing_in_merchant:payment:PAY-1:PRV-A",
        "missing_in_merchant:payment:PAY-1:PRV-B",
    ]


# --- settlements ----------------------------------------------------------------------


def batch(*, deduction: int = 0, settled: bool = True):
    payments = [
        provider("P1", amount=100_000, fee=1_000, settlement_ref="STL-1"),
        provider("P2", amount=50_000, fee=500, settlement_ref="STL-1", at=T0 + timedelta(hours=1)),
        provider(
            "P1", kind="refund", amount=20_000, settlement_ref="STL-1", at=T0 + timedelta(hours=2)
        ),
        provider("P3", status="failed", amount=70_000, at=T0 + timedelta(hours=3)),  # never settles
    ]
    report = settlement("STL-1", gross=150_000, fees=1_500, refunds=20_000)
    if deduction:
        report = settlement(
            "STL-1", gross=150_000, fees=1_500, refunds=20_000, net=report.net_minor - deduction
        )
    return payments, report


def test_consistent_settlement_and_bank_credit_reconcile() -> None:
    payments, report = batch()
    result = run(payments, [], [report], [bank(128_500, description="SETTLEMENT STL-1")])
    settlement_findings = [
        f for f in result.findings if f.type.value.startswith(("settlement", "unexplained", "bank"))
    ]
    assert settlement_findings == []
    [summary] = result.settlements
    assert (summary.expected_net_minor, summary.reported_net_minor, summary.received_minor) == (
        128_500,
        128_500,
        128_500,
    )


def test_settlement_short_of_expected_is_unexplained_deduction() -> None:
    payments, report = batch(deduction=2_500)
    result = run(payments, [], [report], [bank(report.net_minor, description="STL-1")])
    [f] = [f for f in result.findings if f.type == Outcome.UNEXPLAINED_SETTLEMENT_DEDUCTION]
    assert f.amount_minor == 2_500
    assert f.details["report_internally_consistent"] is False


def test_settlement_above_expected_is_unexplained_excess() -> None:
    payments, _ = batch()
    report = settlement("STL-1", gross=150_000, fees=1_500, refunds=20_000, net=130_000)
    result = run(payments, [], [report], [bank(130_000, description="STL-1")])
    assert Outcome.UNEXPLAINED_SETTLEMENT_EXCESS in {f.type for f in result.findings}


def test_reversal_reduces_expected_net() -> None:
    payments, _ = batch()
    reversal = provider(
        "P2", kind="reversal", amount=50_000, settlement_ref="STL-1", at=T0 + timedelta(hours=4)
    )
    report = settlement("STL-1", gross=150_000, fees=1_500, refunds=20_000, net=78_500)
    result = run([*payments, reversal], [], [report], [bank(78_500, description="STL-1")])
    assert [f.type for f in result.findings if f.type != Outcome.MISSING_IN_MERCHANT] == []
    assert result.settlements[0].expected_adjustments_minor == -50_000


def test_provider_records_without_report_flag_missing_settlement_report() -> None:
    payments, _ = batch()
    result = run(payments, [], [], [])
    assert Outcome.MISSING_SETTLEMENT_REPORT in {f.type for f in result.findings}


def test_settlement_without_bank_credit_is_missing_from_bank() -> None:
    payments, report = batch()
    result = run(payments, [], [report], [])
    assert [f.key for f in result.findings if f.type == Outcome.SETTLEMENT_MISSING_FROM_BANK] == [
        "settlement_missing_from_bank:STL-1"
    ]


def test_pending_settlement_is_not_expected_in_bank() -> None:
    payments, _ = batch()
    report = settlement("STL-1", gross=150_000, fees=1_500, refunds=20_000, status="pending")
    result = run(payments, [], [report], [])
    assert not {f.type for f in result.findings} & {
        Outcome.SETTLEMENT_MISSING_FROM_BANK,
        Outcome.UNEXPLAINED_SETTLEMENT_DEDUCTION,
    }


def test_bank_credit_matched_by_amount_when_narration_has_no_reference() -> None:
    payments, report = batch()
    result = run(payments, [], [report], [bank(128_500, description="NIP TRANSFER")])
    [bank_match] = [m for m in result.matches if m.category == "bank"]
    assert (bank_match.outcome, bank_match.method) == (
        Outcome.SETTLEMENT_MATCHED,
        MatchMethod.AMOUNT_TIME,
    )


def test_bank_credit_outside_window_is_not_matched_by_amount() -> None:
    payments, report = batch()
    late = bank(128_500, at=report.occurred_at + timedelta(days=6))
    types = {f.type for f in run(payments, [], [report], [late]).findings}
    assert {Outcome.SETTLEMENT_MISSING_FROM_BANK, Outcome.UNEXPLAINED_BANK_CREDIT} <= types


def test_bank_credit_with_reference_but_wrong_amount() -> None:
    payments, report = batch()
    result = run(payments, [], [report], [bank(128_000, description="STL-1")])
    [f] = [f for f in result.findings if f.type == Outcome.BANK_AMOUNT_MISMATCH]
    assert f.amount_minor == 500


def test_two_identical_credits_for_one_settlement_are_ambiguous() -> None:
    payments, report = batch()
    credits = [bank(128_500, description="X"), bank(128_500, description="Y")]
    types = [f.type for f in run(payments, [], [report], credits).findings]
    assert types.count(Outcome.AMBIGUOUS_BANK_MATCH) == 1
    assert Outcome.UNEXPLAINED_BANK_CREDIT not in types


def test_unexplained_credit_and_debits_ignored() -> None:
    result = run(
        [], [], [], [bank(5_000, description="GIFT"), bank(-400, description="SMS CHARGE")]
    )
    assert finding_types(result) == ["unexplained_bank_credit"]


# --- fees (Phase 4 hook) --------------------------------------------------------------


def test_fee_check_flags_wrong_fee_and_uses_rule_fee_for_expected_net() -> None:
    p = provider("P1", amount=100_000, fee=1_200, settlement_ref="STL-1")
    report = settlement("STL-1", gross=100_000, fees=1_200)
    result = run(
        [p],
        [merchant("P1")],
        [report],
        [bank(98_800, description="STL-1")],
        expected_fee=lambda _: 1_000,
    )
    types = {f.type for f in result.findings}
    assert Outcome.FEE_MISMATCH in types
    # Expected net uses the *rule* fee, so the extra 2.00 charged shows up as a deduction.
    assert Outcome.UNEXPLAINED_SETTLEMENT_DEDUCTION in types
    assert result.settlements[0].expected_fees_minor == 1_000


def test_engine_is_deterministic() -> None:
    # Same records in a different input order must give the same findings in the same order.
    payments, report = batch(deduction=10)
    merchants, credits = [merchant("P1")], [bank(1, description="?")]
    a = run(payments, merchants, [report], credits)
    b = run(list(reversed(payments)), merchants, [report], credits)
    assert [f.key for f in a.findings] == [f.key for f in b.findings]
