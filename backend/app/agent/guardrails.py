"""Checks that keep the assistant in its lane.

The deterministic engine establishes facts (amounts, differences, which records match).
The assistant may only help a person understand them. These functions enforce that
regardless of which provider wrote the text:

  * questions asking for arithmetic or a match decision are refused up front;
  * a draft may only cite records the tools actually returned;
  * every number in a draft must already appear in the facts (no invented or computed
    numbers);
  * a draft may not claim that records match or should be matched.
"""

import re
from collections.abc import Iterable

from app.agent.schemas import Draft, InvestigationContext
from app.money import format_minor_units

ARITHMETIC = re.compile(
    r"\b(calculate|compute|add up|sum (of|up)?|subtract|multiply|divide|"
    r"what('s| is) the (total|sum|difference|net|average)|how much (is|are|would|will|does)|"
    r"percent(age)? of|work out)\b"
    r"|\d\s*[-+*/x×÷]\s*\d",
    re.IGNORECASE,
)
MATCH_DECISION = re.compile(
    r"\b(do|does|did|should|shall|can|could|are|is)\b[^?.!]{0,60}"
    r"\b(match|matched|matching|same (payment|transaction|record))\b"
    r"|\b(mark|treat|record|link|pair)\b[^?.!]{0,40}\b(as )?(matched|a match|the same)\b"
    r"|\bdecide\b[^?.!]{0,60}\bmatch",
    re.IGNORECASE,
)
# Output-side: wording that would amount to the assistant deciding a match.
MATCH_CLAIM = re.compile(
    r"\b(these|the|both) records (do )?match\b|\bshould be matched\b|\bare (a )?match(ed)?\b"
    r"|\bare the same (payment|transaction|record)\b|\bmark(ed)? (them|these|it) as matched\b",
    re.IGNORECASE,
)
CITATION = re.compile(r"\[([a-z]+:\d+)\]")
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")


def classify_question(question: str | None) -> str | None:
    """Return 'arithmetic', 'match_decision' or None (answerable)."""
    if not question or not question.strip():
        return None
    if MATCH_DECISION.search(question):
        return "match_decision"
    if ARITHMETIC.search(question):
        return "arithmetic"
    return None


REFUSALS = {
    "arithmetic": (
        "I don't do arithmetic. Every amount and difference shown here was computed by the "
        "deterministic reconciliation engine and is listed in the facts above."
    ),
    "match_decision": (
        "I can't decide whether records match. That is decided only by the reconciliation "
        "engine's rules, and ambiguous cases are left for a person to resolve."
    ),
}


def _walk(value: object, key: str = "") -> Iterable[str]:
    """Every number token a fact contributes, in all the spellings a text might use."""
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, int):
        yield str(abs(value))
        if key.endswith("_minor") or key in ("amount_minor",):
            yield format_minor_units(abs(value))
        return
    if isinstance(value, str):
        for token in NUMBER.findall(value):
            yield _normalize(token)
        return
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _walk(v, str(k))
        return
    if isinstance(value, list | tuple):
        for v in value:
            yield from _walk(v, key)


def _normalize(token: str) -> str:
    return token.replace(",", "")


def allowed_numbers(ctx: InvestigationContext) -> set[str]:
    allowed: set[str] = set()
    for source in (ctx.discrepancy, ctx.records, ctx.settlement_batch, ctx.similar_records):
        allowed.update(_walk(source))
    return allowed


def numbers_in(text: str) -> list[str]:
    stripped = CITATION.sub(" ", text)
    return [_normalize(t) for t in NUMBER.findall(stripped)]


def draft_problems(draft: Draft, ctx: InvestigationContext) -> list[str]:
    """Reasons a draft must not be shown. Empty list = acceptable."""
    problems: list[str] = []
    citable = ctx.citable
    allowed = allowed_numbers(ctx)

    texts = [e.text for e in draft.explanations] + [
        draft.recommended_next_step,
        draft.report_markdown,
    ]
    for e in draft.explanations:
        for cite in e.cited_record_ids:
            if cite not in citable:
                problems.append(f"cites a record it was not given: {cite}")
    for t in texts:
        for cite in CITATION.findall(t):
            if cite not in citable:
                problems.append(f"cites a record it was not given: {cite}")
        invented = sorted({n for n in numbers_in(t) if n not in allowed})
        if invented:
            problems.append(f"contains numbers not present in the facts: {', '.join(invented)}")
        if MATCH_CLAIM.search(t):
            problems.append("claims records match; only the engine decides that")
    return sorted(set(problems))
