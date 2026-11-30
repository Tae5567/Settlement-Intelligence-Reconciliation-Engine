from dataclasses import dataclass, field

from pydantic import BaseModel, Field


class Explanation(BaseModel):
    text: str
    # Citation keys like "provider:12": the source table and the record's id.
    cited_record_ids: list[str] = Field(min_length=1)


class Draft(BaseModel):
    """What a provider (offline or LLM) proposes. Validated before anyone sees it."""

    explanations: list[Explanation] = Field(min_length=1, max_length=5)
    recommended_next_step: str = Field(min_length=1)
    report_markdown: str = Field(min_length=1)


class InvestigationReport(BaseModel):
    discrepancy_id: int
    question: str | None
    refused: bool
    refusal_reason: str | None = None
    explanations: list[Explanation]
    recommended_next_step: str
    report_markdown: str
    provider: str
    # Why a provider's draft was replaced, missing data, etc. Shown to the user.
    warnings: list[str]
    tool_calls: list[str]
    disclaimer: str = (
        "Explanations are hypotheses for a person to verify. Amounts, differences and "
        "match outcomes come from the deterministic reconciliation engine, not the assistant."
    )


@dataclass
class InvestigationContext:
    """Everything the assistant may know, gathered by the read-only tools."""

    discrepancy: dict
    records: list[dict]
    missing_records: list[str]
    settlement_batch: dict | None
    similar_records: list[dict] = field(default_factory=list)

    @property
    def self_cite(self) -> str:
        return f"discrepancy:{self.discrepancy['id']}"

    @property
    def citable(self) -> set[str]:
        # The discrepancy itself is always citable, so a report can still point at
        # something real when its underlying records are missing.
        records = {r["cite"] for r in self.records} | {r["cite"] for r in self.similar_records}
        return records | {self.self_cite}
