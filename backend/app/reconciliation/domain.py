"""Plain data types the engine works on. No SQLAlchemy, no HTTP.

Keeping the engine on frozen dataclasses means it can be tested with tiny hand-built
datasets in microseconds, and it can't accidentally write to the database.
"""

from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum


class Outcome(StrEnum):
    # Transaction level (provider vs merchant)
    MATCHED = "matched"
    AMOUNT_MISMATCH = "amount_mismatch"
    STATUS_MISMATCH = "status_mismatch"
    MISSING_IN_MERCHANT = "missing_in_merchant"
    MISSING_IN_PROVIDER = "missing_in_provider"
    MISSING_REFUND = "missing_refund"
    AMBIGUOUS_MATCH = "ambiguous_match"
    # Settlement level (provider records vs settlement report vs bank)
    SETTLEMENT_MATCHED = "settlement_matched"
    SETTLEMENT_PENDING = "settlement_pending"
    UNEXPLAINED_SETTLEMENT_DEDUCTION = "unexplained_settlement_deduction"
    UNEXPLAINED_SETTLEMENT_EXCESS = "unexplained_settlement_excess"
    MISSING_SETTLEMENT_REPORT = "missing_settlement_report"
    SETTLEMENT_MISSING_FROM_BANK = "settlement_missing_from_bank"
    BANK_AMOUNT_MISMATCH = "bank_amount_mismatch"
    UNEXPLAINED_BANK_CREDIT = "unexplained_bank_credit"
    AMBIGUOUS_BANK_MATCH = "ambiguous_bank_match"
    # Fee checks (Phase 4)
    FEE_MISMATCH = "fee_mismatch"


class MatchMethod(StrEnum):
    REFERENCE = "reference"  # exact reference (and kind) match
    AMOUNT_TIME = "amount_time"  # controlled secondary match: amount + currency + time window


@dataclass(frozen=True)
class ProviderRec:
    id: int
    external_id: str
    reference: str
    kind: str
    status: str
    amount_minor: int
    fee_minor: int
    currency: str
    occurred_at: datetime
    settlement_ref: str | None


@dataclass(frozen=True)
class MerchantRec:
    id: int
    external_id: str
    reference: str
    kind: str
    status: str
    amount_minor: int
    currency: str
    occurred_at: datetime


@dataclass(frozen=True)
class SettlementRec:
    id: int
    external_id: str  # the settlement reference
    occurred_at: datetime
    currency: str
    gross_minor: int
    fees_minor: int
    refunds_minor: int
    net_minor: int
    status: str


@dataclass(frozen=True)
class BankRec:
    id: int
    external_id: str
    occurred_at: datetime
    currency: str
    amount_minor: int
    description: str


@dataclass(frozen=True)
class Citation:
    """A pointer to a real stored record. Every finding cites the records behind it."""

    source: str  # provider | merchant | settlement | bank
    id: int
    external_id: str

    def as_dict(self) -> dict:
        return {"source": self.source, "id": self.id, "external_id": self.external_id}


@dataclass(frozen=True)
class Finding:
    """A discrepancy the engine established. Facts only; no guesses about causes."""

    type: Outcome
    subject: str  # what it's about, e.g. "payment:PAY-1" or "STL-01"
    currency: str
    amount_minor: int | None  # money at stake (absolute), if meaningful
    summary: str
    details: dict
    citations: tuple[Citation, ...]

    @property
    def key(self) -> str:
        # Stable identity across runs: the same problem found again maps to the same
        # discrepancy row, so its workflow status isn't lost on re-runs.
        return f"{self.type.value}:{self.subject}"


@dataclass(frozen=True)
class MatchRecord:
    """One row of match results (a pair, a lone record, or a settlement check)."""

    category: str  # "transaction" | "settlement" | "bank"
    outcome: Outcome
    method: MatchMethod | None = None
    provider_id: int | None = None
    merchant_id: int | None = None
    settlement_id: int | None = None
    bank_id: int | None = None
    details: dict = field(default_factory=dict)


@dataclass(frozen=True)
class SettlementSummary:
    """Expected vs reported vs received for one settlement batch."""

    settlement_ref: str
    currency: str
    expected_gross_minor: int
    expected_fees_minor: int
    expected_refunds_minor: int
    expected_adjustments_minor: int  # e.g. reversals (negative = deducted)
    expected_net_minor: int
    reported_net_minor: int | None
    received_minor: int | None
    report_id: int | None
    bank_id: int | None
    status: str  # report status, or "missing_report"


@dataclass
class ReconciliationResult:
    matches: list[MatchRecord] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    settlements: list[SettlementSummary] = field(default_factory=list)

    def stats(self) -> dict:
        by_outcome: dict[str, int] = {}
        for m in self.matches:
            by_outcome[m.outcome.value] = by_outcome.get(m.outcome.value, 0) + 1
        by_type: dict[str, int] = {}
        for f in self.findings:
            by_type[f.type.value] = by_type.get(f.type.value, 0) + 1
        return {
            "matches_by_outcome": dict(sorted(by_outcome.items())),
            "findings_by_type": dict(sorted(by_type.items())),
            "findings_total": len(self.findings),
            "secondary_matches": sum(
                1 for m in self.matches if m.method == MatchMethod.AMOUNT_TIME
            ),
        }
