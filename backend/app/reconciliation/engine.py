"""The deterministic reconciliation engine: a pure function from records to findings.

Matching rules (in order, and never relaxed silently):
  1. Exact match on (reference, kind). One record on each side -> a pair. More than one
     on either side -> AMBIGUOUS_MATCH for a human; none of them are paired.
  2. Controlled secondary match for whatever is left: same kind, same currency, same
     amount, timestamps within a window. Accepted only when the candidate graph pairs
     exactly one provider record with exactly one merchant record. Anything bigger is
     AMBIGUOUS_MATCH. We never pick "the closest one".
  3. Whatever is still unpaired is missing on the other side.

Settlement checks:
  expected net (from the provider's own transactions) vs the settlement report's net,
  then settlement report vs bank credits (reference in the narration first, then a
  unique amount + currency + date-window match).
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import TypeVar

from app.money import format_display as fmt
from app.reconciliation.domain import (
    BankRec,
    Citation,
    Finding,
    MatchMethod,
    MatchRecord,
    MerchantRec,
    Outcome,
    ProviderRec,
    ReconciliationResult,
    SettlementRec,
    SettlementSummary,
)

L = TypeVar("L")
R = TypeVar("R")


@dataclass(frozen=True)
class EngineConfig:
    # Merchant systems usually log an order seconds before the provider confirms it;
    # 15 minutes is generous for that but far too narrow to sweep in unrelated sales.
    secondary_window: timedelta = timedelta(minutes=15)
    # A settlement credit can land up to a few days after the report (weekends, holidays).
    bank_window_after: timedelta = timedelta(days=5)
    bank_window_before: timedelta = timedelta(days=1)
    # Phase 4: returns the fee the rules say a provider payment should cost, or None
    # if no rule applies. When None, the provider's reported fee is taken as expected.
    expected_fee: Callable[[ProviderRec], int | None] | None = None


STAGE_TEXT = {
    MatchMethod.REFERENCE: "same reference",
    MatchMethod.AMOUNT_TIME: "same amount and time window",
}
BANK_STAGE_TEXT = {
    MatchMethod.REFERENCE: "reference in narration",
    MatchMethod.AMOUNT_TIME: "same amount and date window",
}

# Which merchant statuses are consistent with each provider status, per kind.
# A provider "success" payment is consistent with the merchant marking it paid, or
# refunded (the refund itself is a separate record that is matched on its own).
STATUS_EQUIVALENCE: dict[str, dict[str, frozenset[str]]] = {
    "payment": {
        "success": frozenset({"paid", "refunded"}),
        "failed": frozenset({"failed"}),
        "reversed": frozenset({"refunded", "failed"}),
    },
    "refund": {
        "success": frozenset({"refunded"}),
        "failed": frozenset({"failed"}),
        "reversed": frozenset({"failed"}),
    },
}


def reconcile(
    provider: Sequence[ProviderRec],
    merchant: Sequence[MerchantRec],
    settlements: Sequence[SettlementRec],
    bank: Sequence[BankRec],
    config: EngineConfig | None = None,
) -> ReconciliationResult:
    config = config or EngineConfig()
    result = ReconciliationResult()
    _reconcile_transactions(provider, merchant, config, result)
    if config.expected_fee is not None:
        _check_fees(provider, config, result)
    _reconcile_settlements(provider, settlements, bank, config, result)
    result.findings = _with_unique_keys(result.findings)
    result.findings.sort(key=lambda f: f.key)
    return result


# --- generic helpers ------------------------------------------------------------------


def _group(items: Iterable, key: Callable) -> dict:
    groups: dict = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return groups


def _components(
    left: Sequence[L], right: Sequence[R], edges: set[tuple[int, int]]
) -> list[tuple[list[L], list[R]]]:
    """Connected components of a bipartite candidate graph (only those with edges).

    A component with one left and one right node is an unambiguous pair. Any larger
    component means at least one record had a rival candidate: ambiguous.
    """
    adj: dict[tuple[str, int], set[tuple[str, int]]] = defaultdict(set)
    for li, ri in edges:
        adj[("L", li)].add(("R", ri))
        adj[("R", ri)].add(("L", li))
    seen: set[tuple[str, int]] = set()
    out = []
    for start in sorted(adj):
        if start in seen:
            continue
        stack, comp = [start], []
        seen.add(start)
        while stack:
            node = stack.pop()
            comp.append(node)
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        lefts = [left[i] for side, i in sorted(comp) if side == "L"]
        rights = [right[i] for side, i in sorted(comp) if side == "R"]
        out.append((lefts, rights))
    return out


def _cite(source: str, rec) -> Citation:
    return Citation(source=source, id=rec.id, external_id=rec.external_id)


def _with_unique_keys(findings: list[Finding]) -> list[Finding]:
    # Two findings with the same key would collapse into one discrepancy. That can
    # happen if a source reuses a reference (e.g. two provider-only payments with the
    # same reference). Disambiguate with the first cited record's external_id.
    by_key = _group(findings, lambda f: f.key)
    out = []
    for key in sorted(by_key):
        group = by_key[key]
        if len(group) == 1:
            out.append(group[0])
            continue
        for f in group:
            out.append(
                Finding(
                    type=f.type,
                    subject=f"{f.subject}:{f.citations[0].external_id}",
                    currency=f.currency,
                    amount_minor=f.amount_minor,
                    summary=f.summary,
                    details=f.details,
                    citations=f.citations,
                )
            )
    return out


# --- transactions ---------------------------------------------------------------------


def _reconcile_transactions(
    provider: Sequence[ProviderRec],
    merchant: Sequence[MerchantRec],
    config: EngineConfig,
    result: ReconciliationResult,
) -> None:
    # Reversals are provider-side adjustments with no merchant counterpart; they are
    # accounted for in the settlement checks, not matched against merchant records.
    matchable = [p for p in provider if p.kind in ("payment", "refund")]

    key = lambda r: (r.reference, r.kind)  # noqa: E731
    p_by_key, m_by_key = _group(matchable, key), _group(merchant, key)
    pairs: list[tuple[ProviderRec, MerchantRec, MatchMethod]] = []
    left_p: list[ProviderRec] = []
    left_m: list[MerchantRec] = []

    # Step 1: exact (reference, kind).
    for k in sorted(set(p_by_key) | set(m_by_key)):
        ps, ms = p_by_key.get(k, []), m_by_key.get(k, [])
        if len(ps) == 1 and len(ms) == 1:
            pairs.append((ps[0], ms[0], MatchMethod.REFERENCE))
        elif ps and ms:
            _ambiguous(ps, ms, MatchMethod.REFERENCE, result)
        else:
            left_p.extend(ps)
            left_m.extend(ms)

    # Step 2: controlled secondary match on the leftovers.
    m_index = _group(
        range(len(left_m)), lambda i: (left_m[i].kind, left_m[i].currency, left_m[i].amount_minor)
    )
    edges: set[tuple[int, int]] = set()
    for pi, p in enumerate(left_p):
        for mi in m_index.get((p.kind, p.currency, p.amount_minor), []):
            if abs(left_m[mi].occurred_at - p.occurred_at) <= config.secondary_window:
                edges.add((pi, mi))
    paired_p: set[int] = set()
    paired_m: set[int] = set()
    for ps, ms in _components(left_p, left_m, edges):
        if len(ps) == 1 and len(ms) == 1:
            pairs.append((ps[0], ms[0], MatchMethod.AMOUNT_TIME))
        else:
            _ambiguous(ps, ms, MatchMethod.AMOUNT_TIME, result)
        paired_p.update(p.id for p in ps)
        paired_m.update(m.id for m in ms)

    for p, m, method in pairs:
        _compare_pair(p, m, method, result)

    # Step 3: still unpaired -> missing on the other side.
    for p in left_p:
        if p.id in paired_p:
            continue
        result.matches.append(
            MatchRecord(
                category="transaction", outcome=Outcome.MISSING_IN_MERCHANT, provider_id=p.id
            )
        )
        result.findings.append(
            Finding(
                type=Outcome.MISSING_IN_MERCHANT,
                subject=f"{p.kind}:{p.reference}",
                currency=p.currency,
                amount_minor=p.amount_minor,
                summary=(
                    f"Provider {p.kind} {p.reference} ({p.external_id}, {p.status}) for "
                    f"{fmt(p.amount_minor, p.currency)} has no merchant record."
                ),
                details={
                    "reference": p.reference,
                    "kind": p.kind,
                    "provider_status": p.status,
                    "amount_minor": p.amount_minor,
                    "occurred_at": p.occurred_at.isoformat(),
                    "settlement_ref": p.settlement_ref,
                },
                citations=(_cite("provider", p),),
            )
        )
    for m in left_m:
        if m.id in paired_m:
            continue
        outcome = Outcome.MISSING_REFUND if m.kind == "refund" else Outcome.MISSING_IN_PROVIDER
        result.matches.append(
            MatchRecord(category="transaction", outcome=outcome, merchant_id=m.id)
        )
        what = (
            "Merchant recorded a refund the provider never processed"
            if outcome == Outcome.MISSING_REFUND
            else "Merchant payment has no provider record"
        )
        result.findings.append(
            Finding(
                type=outcome,
                subject=f"{m.kind}:{m.reference}",
                currency=m.currency,
                amount_minor=m.amount_minor,
                summary=(
                    f"{what}: {m.reference} ({m.external_id}, {m.status}) for "
                    f"{fmt(m.amount_minor, m.currency)}."
                ),
                details={
                    "reference": m.reference,
                    "kind": m.kind,
                    "merchant_status": m.status,
                    "amount_minor": m.amount_minor,
                    "occurred_at": m.occurred_at.isoformat(),
                },
                citations=(_cite("merchant", m),),
            )
        )


def _ambiguous(
    ps: list[ProviderRec], ms: list[MerchantRec], stage: MatchMethod, result: ReconciliationResult
) -> None:
    for p in ps:
        result.matches.append(
            MatchRecord(
                category="transaction",
                outcome=Outcome.AMBIGUOUS_MATCH,
                method=stage,
                provider_id=p.id,
            )
        )
    for m in ms:
        result.matches.append(
            MatchRecord(
                category="transaction",
                outcome=Outcome.AMBIGUOUS_MATCH,
                method=stage,
                merchant_id=m.id,
            )
        )
    anchor = sorted([*ps, *ms], key=lambda r: r.external_id)
    kind = anchor[0].kind
    currency = anchor[0].currency
    citations = tuple(_cite("provider", p) for p in ps) + tuple(_cite("merchant", m) for m in ms)
    result.findings.append(
        Finding(
            type=Outcome.AMBIGUOUS_MATCH,
            subject=f"{kind}:" + ",".join(r.external_id for r in anchor),
            currency=currency,
            amount_minor=max(r.amount_minor for r in anchor),
            summary=(
                f"{len(ps)} provider and {len(ms)} merchant {kind} records could match each other "
                f"({STAGE_TEXT[stage]}); "
                "a person must decide which belong together."
            ),
            details={
                "stage": stage.value,
                "provider_external_ids": [p.external_id for p in ps],
                "merchant_external_ids": [m.external_id for m in ms],
                "references": sorted({r.reference for r in anchor}),
            },
            citations=citations,
        )
    )


def _compare_pair(
    p: ProviderRec, m: MerchantRec, method: MatchMethod, result: ReconciliationResult
) -> None:
    subject = f"{p.kind}:{p.reference}"
    citations = (_cite("provider", p), _cite("merchant", m))
    base = {
        "match_method": method.value,
        "provider_reference": p.reference,
        "merchant_reference": m.reference,
    }
    outcomes: list[Outcome] = []

    if p.amount_minor != m.amount_minor or p.currency != m.currency:
        outcomes.append(Outcome.AMOUNT_MISMATCH)
        diff = p.amount_minor - m.amount_minor if p.currency == m.currency else None
        result.findings.append(
            Finding(
                type=Outcome.AMOUNT_MISMATCH,
                subject=subject,
                currency=p.currency,
                amount_minor=abs(diff) if diff is not None else p.amount_minor,
                summary=(
                    f"{p.kind.capitalize()} {p.reference}: provider says "
                    f"{fmt(p.amount_minor, p.currency)}, merchant says "
                    f"{fmt(m.amount_minor, m.currency)}."
                ),
                details={
                    **base,
                    "provider_amount_minor": p.amount_minor,
                    "merchant_amount_minor": m.amount_minor,
                    "provider_currency": p.currency,
                    "merchant_currency": m.currency,
                    "difference_minor": diff,
                },
                citations=citations,
            )
        )

    if m.status not in STATUS_EQUIVALENCE[p.kind].get(p.status, frozenset()):
        outcomes.append(Outcome.STATUS_MISMATCH)
        result.findings.append(
            Finding(
                type=Outcome.STATUS_MISMATCH,
                subject=subject,
                currency=p.currency,
                amount_minor=p.amount_minor,
                summary=(
                    f"{p.kind.capitalize()} {p.reference}: provider status is '{p.status}' "
                    f"but merchant status is '{m.status}'."
                ),
                details={**base, "provider_status": p.status, "merchant_status": m.status},
                citations=citations,
            )
        )

    result.matches.append(
        MatchRecord(
            category="transaction",
            outcome=outcomes[0] if outcomes else Outcome.MATCHED,
            method=method,
            provider_id=p.id,
            merchant_id=m.id,
            details={**base, "outcomes": [o.value for o in outcomes]} if outcomes else base,
        )
    )


# --- fees (Phase 4) -------------------------------------------------------------------


def _check_fees(
    provider: Sequence[ProviderRec], config: EngineConfig, result: ReconciliationResult
) -> None:
    assert config.expected_fee is not None
    for p in provider:
        if p.kind != "payment" or p.status != "success":
            continue
        expected = config.expected_fee(p)
        if expected is None or expected == p.fee_minor:
            continue
        result.findings.append(
            Finding(
                type=Outcome.FEE_MISMATCH,
                subject=f"{p.kind}:{p.reference}",
                currency=p.currency,
                amount_minor=abs(p.fee_minor - expected),
                summary=(
                    f"Payment {p.reference} was charged {fmt(p.fee_minor, p.currency)} "
                    f"in fees; the fee rules give {fmt(expected, p.currency)}."
                ),
                details={
                    "reference": p.reference,
                    "amount_minor": p.amount_minor,
                    "charged_fee_minor": p.fee_minor,
                    "expected_fee_minor": expected,
                    "difference_minor": p.fee_minor - expected,
                    "settlement_ref": p.settlement_ref,
                },
                citations=(_cite("provider", p),),
            )
        )


# --- settlements ----------------------------------------------------------------------


def _reconcile_settlements(
    provider: Sequence[ProviderRec],
    settlements: Sequence[SettlementRec],
    bank: Sequence[BankRec],
    config: EngineConfig,
    result: ReconciliationResult,
) -> None:
    by_ref = _group((p for p in provider if p.settlement_ref), lambda p: p.settlement_ref)
    reports = {s.external_id: s for s in settlements}
    summaries: dict[str, dict] = {}

    for ref in sorted(set(by_ref) | set(reports)):
        recs = by_ref.get(ref, [])
        report = reports.get(ref)
        payments = [p for p in recs if p.kind == "payment" and p.status == "success"]
        gross = sum(p.amount_minor for p in payments)
        fees = sum(_expected_fee(p, config) for p in payments)
        refunds = sum(p.amount_minor for p in recs if p.kind == "refund" and p.status == "success")
        # Reversals pull money back out of a batch: a negative adjustment.
        adjustments = -sum(
            p.amount_minor for p in recs if p.kind == "reversal" and p.status != "failed"
        )
        expected_net = gross - fees - refunds + adjustments
        currency = report.currency if report else (recs[0].currency if recs else "")
        summaries[ref] = {
            "settlement_ref": ref,
            "currency": currency,
            "expected_gross_minor": gross,
            "expected_fees_minor": fees,
            "expected_refunds_minor": refunds,
            "expected_adjustments_minor": adjustments,
            "expected_net_minor": expected_net,
            "reported_net_minor": report.net_minor if report else None,
            "received_minor": None,
            "report_id": report.id if report else None,
            "bank_id": None,
            "status": report.status if report else "missing_report",
        }
        cited = tuple(_cite("provider", p) for p in recs)

        if report is None:
            result.matches.append(
                MatchRecord(
                    category="settlement",
                    outcome=Outcome.MISSING_SETTLEMENT_REPORT,
                    details={"settlement_ref": ref},
                )
            )
            result.findings.append(
                Finding(
                    type=Outcome.MISSING_SETTLEMENT_REPORT,
                    subject=ref,
                    currency=currency,
                    amount_minor=abs(expected_net),
                    summary=(
                        f"{len(recs)} provider records reference settlement {ref}, "
                        "but no settlement "
                        "report exists for it "
                        f"(expected net {fmt(expected_net, currency)})."
                    ),
                    details=summaries[ref],
                    citations=cited[:50],  # cap: the full list is reachable via settlement_ref
                )
            )
            continue

        if report.status != "success":
            result.matches.append(
                MatchRecord(
                    category="settlement",
                    outcome=Outcome.SETTLEMENT_PENDING,
                    settlement_id=report.id,
                )
            )
            continue

        difference = expected_net - report.net_minor
        details = {
            **summaries[ref],
            "reported_gross_minor": report.gross_minor,
            "reported_fees_minor": report.fees_minor,
            "reported_refunds_minor": report.refunds_minor,
            "difference_minor": difference,
            "report_internally_consistent": report.net_minor
            == report.gross_minor - report.fees_minor - report.refunds_minor,
        }
        if difference != 0:
            outcome = (
                Outcome.UNEXPLAINED_SETTLEMENT_DEDUCTION
                if difference > 0
                else Outcome.UNEXPLAINED_SETTLEMENT_EXCESS
            )
            result.matches.append(
                MatchRecord(
                    category="settlement", outcome=outcome, settlement_id=report.id, details=details
                )
            )
            verb = "less" if difference > 0 else "more"
            result.findings.append(
                Finding(
                    type=outcome,
                    subject=ref,
                    currency=currency,
                    amount_minor=abs(difference),
                    summary=(
                        f"Settlement {ref} reports a net of {fmt(report.net_minor, currency)}, "
                        f"{fmt(abs(difference), currency)} {verb} than the "
                        f"{fmt(expected_net, currency)} expected from the "
                        "provider's transactions."
                    ),
                    details=details,
                    citations=(_cite("settlement", report),),
                )
            )

    _reconcile_bank(settlements, bank, config, result, summaries)
    result.settlements = [SettlementSummary(**summaries[ref]) for ref in sorted(summaries)]


def _expected_fee(p: ProviderRec, config: EngineConfig) -> int:
    if config.expected_fee is None:
        return p.fee_minor
    expected = config.expected_fee(p)
    return p.fee_minor if expected is None else expected


def _reconcile_bank(
    settlements: Sequence[SettlementRec],
    bank: Sequence[BankRec],
    config: EngineConfig,
    result: ReconciliationResult,
    summaries: dict[str, dict],
) -> None:
    # Only successful settlements are expected to arrive, and only credits can be them.
    # Debits (bank charges etc.) are out of scope.
    expected = sorted(
        (s for s in settlements if s.status == "success" and s.net_minor > 0),
        key=lambda s: s.external_id,
    )
    credits = sorted((b for b in bank if b.amount_minor > 0), key=lambda b: b.external_id)
    pairs: list[tuple[SettlementRec, BankRec, MatchMethod]] = []
    claimed_s: set[int] = set()
    claimed_b: set[int] = set()

    # Step 1: the settlement reference appears in the bank narration.
    ref_edges = {
        (si, bi)
        for si, s in enumerate(expected)
        for bi, b in enumerate(credits)
        if s.external_id.upper() in b.description.upper()
    }
    for ss, bs in _components(expected, credits, ref_edges):
        _take_bank_component(ss, bs, MatchMethod.REFERENCE, pairs, result)
        claimed_s.update(s.id for s in ss)
        claimed_b.update(b.id for b in bs)

    # Step 2: unique amount + currency + date window, for what's left.
    rest_s = [s for s in expected if s.id not in claimed_s]
    rest_b = [b for b in credits if b.id not in claimed_b]
    amt_edges = {
        (si, bi)
        for si, s in enumerate(rest_s)
        for bi, b in enumerate(rest_b)
        if s.currency == b.currency
        and s.net_minor == b.amount_minor
        and -config.bank_window_before <= b.occurred_at - s.occurred_at <= config.bank_window_after
    }
    for ss, bs in _components(rest_s, rest_b, amt_edges):
        _take_bank_component(ss, bs, MatchMethod.AMOUNT_TIME, pairs, result)
        claimed_s.update(s.id for s in ss)
        claimed_b.update(b.id for b in bs)

    for s, b, method in pairs:
        summaries[s.external_id]["received_minor"] = b.amount_minor
        summaries[s.external_id]["bank_id"] = b.id
        if b.amount_minor != s.net_minor or b.currency != s.currency:
            diff = s.net_minor - b.amount_minor
            result.matches.append(
                MatchRecord(
                    category="bank",
                    outcome=Outcome.BANK_AMOUNT_MISMATCH,
                    method=method,
                    settlement_id=s.id,
                    bank_id=b.id,
                )
            )
            result.findings.append(
                Finding(
                    type=Outcome.BANK_AMOUNT_MISMATCH,
                    subject=s.external_id,
                    currency=s.currency,
                    amount_minor=abs(diff),
                    summary=(
                        f"Settlement {s.external_id} reported {fmt(s.net_minor, s.currency)} "
                        f"but the bank credit {b.external_id} is "
                        f"{fmt(b.amount_minor, b.currency)}."
                    ),
                    details={
                        "settlement_ref": s.external_id,
                        "reported_net_minor": s.net_minor,
                        "bank_amount_minor": b.amount_minor,
                        "difference_minor": diff,
                        "match_method": method.value,
                    },
                    citations=(_cite("settlement", s), _cite("bank", b)),
                )
            )
        else:
            result.matches.append(
                MatchRecord(
                    category="bank",
                    outcome=Outcome.SETTLEMENT_MATCHED,
                    method=method,
                    settlement_id=s.id,
                    bank_id=b.id,
                )
            )

    for s in expected:
        if s.id in claimed_s:
            continue
        result.matches.append(
            MatchRecord(
                category="bank", outcome=Outcome.SETTLEMENT_MISSING_FROM_BANK, settlement_id=s.id
            )
        )
        result.findings.append(
            Finding(
                type=Outcome.SETTLEMENT_MISSING_FROM_BANK,
                subject=s.external_id,
                currency=s.currency,
                amount_minor=s.net_minor,
                summary=(
                    f"Settlement {s.external_id} ({fmt(s.net_minor, s.currency)}, reported "
                    f"{s.occurred_at.date().isoformat()}) has no matching bank credit."
                ),
                details={
                    "settlement_ref": s.external_id,
                    "reported_net_minor": s.net_minor,
                    "reported_at": s.occurred_at.isoformat(),
                },
                citations=(_cite("settlement", s),),
            )
        )
    for b in credits:
        if b.id in claimed_b:
            continue
        result.matches.append(
            MatchRecord(category="bank", outcome=Outcome.UNEXPLAINED_BANK_CREDIT, bank_id=b.id)
        )
        result.findings.append(
            Finding(
                type=Outcome.UNEXPLAINED_BANK_CREDIT,
                subject=b.external_id,
                currency=b.currency,
                amount_minor=b.amount_minor,
                summary=(
                    f"Bank credit {b.external_id} of {fmt(b.amount_minor, b.currency)} "
                    f"('{b.description}') matches no settlement."
                ),
                details={
                    "amount_minor": b.amount_minor,
                    "description": b.description,
                    "occurred_at": b.occurred_at.isoformat(),
                },
                citations=(_cite("bank", b),),
            )
        )


def _take_bank_component(
    ss: list[SettlementRec],
    bs: list[BankRec],
    method: MatchMethod,
    pairs: list[tuple[SettlementRec, BankRec, MatchMethod]],
    result: ReconciliationResult,
) -> None:
    if len(ss) == 1 and len(bs) == 1:
        pairs.append((ss[0], bs[0], method))
        return
    for s in ss:
        result.matches.append(
            MatchRecord(
                category="bank",
                outcome=Outcome.AMBIGUOUS_BANK_MATCH,
                method=method,
                settlement_id=s.id,
            )
        )
    for b in bs:
        result.matches.append(
            MatchRecord(
                category="bank", outcome=Outcome.AMBIGUOUS_BANK_MATCH, method=method, bank_id=b.id
            )
        )
    currency = ss[0].currency
    result.findings.append(
        Finding(
            type=Outcome.AMBIGUOUS_BANK_MATCH,
            subject=",".join(sorted([s.external_id for s in ss] + [b.external_id for b in bs])),
            currency=currency,
            amount_minor=max([s.net_minor for s in ss] + [b.amount_minor for b in bs]),
            summary=(
                f"{len(ss)} settlements and {len(bs)} bank credits could belong together "
                f"({BANK_STAGE_TEXT[method]}); "
                "a person must decide."
            ),
            details={
                "stage": method.value,
                "settlement_refs": [s.external_id for s in ss],
                "bank_external_ids": [b.external_id for b in bs],
            },
            citations=tuple(_cite("settlement", s) for s in ss)
            + tuple(_cite("bank", b) for b in bs),
        )
    )


__all__ = ["STATUS_EQUIVALENCE", "EngineConfig", "reconcile"]
