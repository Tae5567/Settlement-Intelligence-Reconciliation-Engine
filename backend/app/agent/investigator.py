"""Orchestrates one investigation: gather facts with read-only tools, draft, check, report."""

from sqlalchemy.orm import Session

from app.agent import guardrails
from app.agent.providers import (
    LLMProvider,
    OfflineProvider,
    OpenAICompatibleProvider,
    ProviderError,
)
from app.agent.schemas import InvestigationContext, InvestigationReport
from app.agent.tools import ReadOnlyTools
from app.core.config import get_settings

# Types where records with the same reference elsewhere are useful context.
LOOK_FOR_SIMILAR = {"missing_in_merchant", "missing_in_provider", "missing_refund"}


class DiscrepancyNotFoundError(LookupError):
    pass


def get_provider() -> LLMProvider:
    s = get_settings()
    if s.agent_provider == "openai_compatible":
        return OpenAICompatibleProvider(
            base_url=s.agent_base_url,
            model=s.agent_model,
            api_key=s.agent_api_key or None,
            timeout=s.agent_timeout_seconds,
        )
    return OfflineProvider()


def gather(tools: ReadOnlyTools, discrepancy_id: int) -> InvestigationContext:
    d = tools.get_discrepancy(discrepancy_id)
    if d is None:
        raise DiscrepancyNotFoundError(discrepancy_id)
    records, missing = tools.get_related_records(discrepancy_id)
    ref = d["details"].get("settlement_ref")
    batch = tools.get_settlement_batch(ref) if ref else None
    similar: list[dict] = []
    if d["type"] in LOOK_FOR_SIMILAR and d["details"].get("reference"):
        cited = {r["cite"] for r in records}
        for source in ("provider", "merchant"):
            for r in tools.search_records(source, "reference", d["details"]["reference"]):
                if r["cite"] not in cited:
                    similar.append(r)
    return InvestigationContext(
        discrepancy=d,
        records=records,
        missing_records=missing,
        settlement_batch=batch,
        similar_records=similar,
    )


def investigate(
    db: Session,
    discrepancy_id: int,
    question: str | None = None,
    provider: LLMProvider | None = None,
) -> InvestigationReport:
    provider = provider or get_provider()
    tools = ReadOnlyTools(db)
    try:
        ctx = gather(tools, discrepancy_id)
        warnings: list[str] = []
        if ctx.missing_records:
            warnings.append(
                "Some cited records could not be found: " + ", ".join(ctx.missing_records)
            )

        refusal = guardrails.classify_question(question)
        offline = OfflineProvider().draft(ctx)
        if refusal:
            # Still return the grounded facts, just not an answer to the question.
            return InvestigationReport(
                discrepancy_id=discrepancy_id,
                question=question,
                refused=True,
                refusal_reason=guardrails.REFUSALS[refusal],
                explanations=[],
                recommended_next_step=offline.recommended_next_step,
                report_markdown=offline.report_markdown,
                provider=provider.name,
                warnings=warnings,
                tool_calls=tools.calls,
            )

        used = provider.name
        try:
            draft = provider.draft(ctx)
            problems = guardrails.draft_problems(draft, ctx)
        except ProviderError as exc:
            draft, problems = None, [f"provider failed: {exc}"]
        if problems:
            # Never show a draft that broke the rules; fall back to the grounded offline one.
            warnings += [f"{provider.name} draft rejected: {p}" for p in problems]
            draft, used = (
                offline,
                f"offline (fallback from {provider.name})"
                if provider.name != "offline"
                else "offline",
            )
            leftover = guardrails.draft_problems(draft, ctx)
            if leftover:  # pragma: no cover - would be a bug in the offline templates
                raise RuntimeError(f"offline draft failed its own checks: {leftover}")

        return InvestigationReport(
            discrepancy_id=discrepancy_id,
            question=question,
            refused=False,
            explanations=draft.explanations,
            recommended_next_step=draft.recommended_next_step,
            report_markdown=draft.report_markdown,
            provider=used,
            warnings=warnings,
            tool_calls=tools.calls,
        )
    finally:
        tools.close()
