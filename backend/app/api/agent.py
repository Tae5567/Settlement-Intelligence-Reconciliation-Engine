from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.agent.investigator import DiscrepancyNotFoundError, get_provider, investigate
from app.agent.providers import LLMProvider, ProviderError
from app.agent.schemas import InvestigationReport
from app.db import get_db

router = APIRouter(tags=["assistant"])


class InvestigateIn(BaseModel):
    question: str | None = Field(default=None, max_length=1000)


def provider_dependency() -> LLMProvider:
    try:
        return get_provider()
    except ProviderError as exc:
        raise HTTPException(status_code=503, detail=f"assistant misconfigured: {exc}") from exc


@router.post("/discrepancies/{discrepancy_id}/investigate", response_model=InvestigationReport)
def investigate_discrepancy(
    discrepancy_id: int,
    body: InvestigateIn | None = None,
    db: Session = Depends(get_db),
    provider: LLMProvider = Depends(provider_dependency),
) -> InvestigationReport:
    """Read-only: explains a discrepancy; never changes its status or any record."""
    try:
        return investigate(
            db, discrepancy_id, question=body.question if body else None, provider=provider
        )
    except DiscrepancyNotFoundError as exc:
        raise HTTPException(status_code=404, detail="discrepancy not found") from exc


@router.get("/assistant")
def assistant_info(provider: LLMProvider = Depends(provider_dependency)) -> dict:
    return {
        "provider": provider.name,
        "tools": [
            "get_discrepancy",
            "get_related_records",
            "get_settlement_batch",
            "search_records",
        ],
    }
