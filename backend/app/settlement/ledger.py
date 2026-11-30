"""Pure functions: settlement summaries -> batch states and balanced ledger journals."""

from dataclasses import dataclass

from app.models.settlement import Direction, LedgerAccount, SettlementState
from app.reconciliation.domain import Finding, Outcome, SettlementSummary


@dataclass(frozen=True)
class LedgerLine:
    journal: str
    settlement_ref: str | None
    account: LedgerAccount
    direction: Direction
    amount_minor: int
    currency: str
    memo: str
    source_records: tuple[dict, ...] = ()


def settlement_state(s: SettlementSummary) -> SettlementState:
    if s.status == "missing_report":
        return SettlementState.MISSING_REPORT
    if s.status != "success":
        return SettlementState.PENDING
    if s.received_minor is None:
        return SettlementState.AWAITING_FUNDS
    if s.received_minor == s.expected_net_minor:
        return SettlementState.SETTLED
    return (
        SettlementState.SHORT if s.received_minor < s.expected_net_minor else SettlementState.OVER
    )


def outstanding(s: SettlementSummary) -> int:
    """What the provider still owes for this batch (negative = overpaid)."""
    return s.expected_net_minor - (s.received_minor or 0)


def _journal(
    name: str,
    ref: str | None,
    debit: LedgerAccount,
    credit: LedgerAccount,
    amount: int,
    currency: str,
    memo: str,
    sources: tuple[dict, ...] = (),
) -> list[LedgerLine]:
    # Always emitted as a balanced pair, so the ledger can't be unbalanced by construction.
    if amount == 0:
        return []
    if amount < 0:  # flip sides rather than store a negative amount
        debit, credit, amount = credit, debit, -amount
    return [
        LedgerLine(name, ref, debit, Direction.DEBIT, amount, currency, memo, sources),
        LedgerLine(name, ref, credit, Direction.CREDIT, amount, currency, memo, sources),
    ]


def build_ledger(settlements: list[SettlementSummary], findings: list[Finding]) -> list[LedgerLine]:
    """Accounting entries for one run.

    Per settlement batch (provider_receivable is what the provider owes us):
      Dr provider_receivable / Cr sales           gross successful payments
      Dr fee_expense         / Cr provider_receivable   fees
      Dr refunds             / Cr provider_receivable   refunds
      Dr reversals           / Cr provider_receivable   reversals
      Dr bank                / Cr provider_receivable   cash actually received
    Whatever remains on provider_receivable is outstanding. Unexplained bank credits go
    to suspense until someone explains them.
    """
    lines: list[LedgerLine] = []
    R = LedgerAccount  # noqa: N806
    for s in settlements:
        ref, cur = s.settlement_ref, s.currency
        lines += _journal(
            f"{ref}:sales",
            ref,
            R.PROVIDER_RECEIVABLE,
            R.SALES,
            s.expected_gross_minor,
            cur,
            "Successful payments",
        )
        lines += _journal(
            f"{ref}:fees",
            ref,
            R.FEE_EXPENSE,
            R.PROVIDER_RECEIVABLE,
            s.expected_fees_minor,
            cur,
            "Provider fees",
        )
        lines += _journal(
            f"{ref}:refunds",
            ref,
            R.REFUNDS,
            R.PROVIDER_RECEIVABLE,
            s.expected_refunds_minor,
            cur,
            "Refunds",
        )
        lines += _journal(
            f"{ref}:adjustments",
            ref,
            R.REVERSALS,
            R.PROVIDER_RECEIVABLE,
            -s.expected_adjustments_minor,
            cur,
            "Reversals",
        )
        if s.received_minor:
            sources = ({"source": "bank", "id": s.bank_id},) if s.bank_id else ()
            lines += _journal(
                f"{ref}:receipt",
                ref,
                R.BANK,
                R.PROVIDER_RECEIVABLE,
                s.received_minor,
                cur,
                "Settlement received",
                sources,
            )
    for f in findings:
        if f.type == Outcome.UNEXPLAINED_BANK_CREDIT and f.amount_minor:
            sources = tuple(c.as_dict() for c in f.citations)
            lines += _journal(
                f"suspense:{f.subject}",
                None,
                R.BANK,
                R.SUSPENSE,
                f.amount_minor,
                f.currency,
                "Unexplained bank credit",
                sources,
            )
    return lines
