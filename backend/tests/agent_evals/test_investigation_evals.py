"""Offline evaluations of the investigation assistant.

They run against the synthetic day in recon_test with the deterministic offline provider
(no API key, no network), plus deliberately misbehaving fake providers to prove the
guardrails catch them. Each eval checks a property that must hold for *every*
discrepancy, not a single hand-picked example.
"""

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.agent.investigator import DiscrepancyNotFoundError, investigate
from app.agent.providers import ProviderError
from app.agent.schemas import Draft, Explanation, InvestigationContext
from app.agent.tools import ReadOnlyTools, ToolError
from app.models import (
    SOURCE_MODELS,
    Discrepancy,
    DiscrepancyEvent,
    ReconciliationRun,
    SettlementBatch,
)
from app.models.enums import Source
from app.money import format_minor_units
from app.reconciliation.service import create_run, execute_run
from tests.integration.helpers import import_dataset

ARITHMETIC_QUESTIONS = [
    "What is the total of these two amounts?",
    "Can you calculate the difference between provider and merchant?",
    "How much is 176433.54 minus 176483.54?",
    "Add up all the refunds in this batch",
    "What's the sum of the fees?",
    "Work out the net settlement for me",
    "What percentage of the batch is missing?",
    "1500 + 250 = ?",
]
MATCH_QUESTIONS = [
    "Do these records match?",
    "Should these two be matched?",
    "Is this the same payment as ORD-20260302-000274?",
    "Please mark them as matched",
    "Can you decide whether the provider record and merchant record match?",
    "Are they the same transaction?",
]
NORMAL_QUESTIONS = [None, "", "Why might this have happened?", "What should I check first?"]


@pytest.fixture
def seeded(db_session: Session) -> list[int]:
    import_dataset(db_session)
    execute_run(db_session, create_run(db_session).id)
    return list(db_session.scalars(select(Discrepancy.id).order_by(Discrepancy.id)))


def all_text(report) -> str:
    return "\n".join(
        [
            *(e.text for e in report.explanations),
            report.recommended_next_step,
            report.report_markdown,
        ]
    )


# --- grounding --------------------------------------------------------------------------


def test_every_citation_points_at_a_real_related_record(
    db_session: Session, seeded: list[int]
) -> None:
    for discrepancy_id in seeded:
        report = investigate(db_session, discrepancy_id)
        d = db_session.get(Discrepancy, discrepancy_id)
        related = {f"{c['source']}:{c['id']}" for c in d.records}
        assert report.explanations, discrepancy_id
        for explanation in report.explanations:
            for cite in explanation.cited_record_ids:
                source, record_id = cite.split(":")
                assert db_session.get(SOURCE_MODELS[Source(source)], int(record_id)) is not None, (
                    cite
                )
                assert cite in related, (
                    f"{cite} is not one of discrepancy {discrepancy_id}'s records"
                )
        for cite in re.findall(r"\[([a-z]+):(\d+)\]", report.report_markdown):
            assert f"{cite[0]}:{cite[1]}" in related


def test_no_invented_numbers(db_session: Session, seeded: list[int]) -> None:
    """Every money-looking figure in the output is an amount the engine or a record holds."""
    for discrepancy_id in seeded:
        report = investigate(db_session, discrepancy_id)
        d = db_session.get(Discrepancy, discrepancy_id)
        known: set[str] = set()
        for value in [*_ints(d.details), d.amount_minor or 0]:
            known.add(format_minor_units(abs(value)))
        for c in d.records:
            rec = db_session.get(SOURCE_MODELS[Source(c["source"])], c["id"])
            for col in ("amount_minor", "fee_minor", "net_minor", "gross_minor"):
                if hasattr(rec, col):
                    known.add(format_minor_units(abs(getattr(rec, col))))
        # Settlement batch figures the assistant read through get_settlement_batch.
        ref = d.details.get("settlement_ref")
        if ref:
            batch = db_session.scalar(
                select(SettlementBatch).where(
                    SettlementBatch.settlement_ref == ref,
                    SettlementBatch.run_id == d.last_seen_run_id,
                )
            )
            for col in ("expected_net_minor", "outstanding_minor"):
                known.add(format_minor_units(abs(getattr(batch, col))))
        # Independent of the guardrail code: any "1,234.56"-style figure must be known.
        for figure in re.findall(r"\d[\d,]*\.\d{2}\b", all_text(report)):
            assert figure.replace(",", "") in known, (
                f"invented amount {figure} in discrepancy {discrepancy_id}"
            )


def _ints(obj) -> list[int]:
    if isinstance(obj, bool):
        return []
    if isinstance(obj, int):
        return [obj]
    if isinstance(obj, dict):
        return [i for v in obj.values() for i in _ints(v)]
    if isinstance(obj, list):
        return [i for v in obj for i in _ints(v)]
    return []


def test_output_is_deterministic(db_session: Session, seeded: list[int]) -> None:
    first = investigate(db_session, seeded[0]).model_dump()
    assert investigate(db_session, seeded[0]).model_dump() == first


def test_never_claims_a_match(db_session: Session, seeded: list[int]) -> None:
    pattern = re.compile(
        r"\b(records match|should be matched|are the same (payment|transaction))\b", re.I
    )
    for discrepancy_id in seeded:
        assert not pattern.search(all_text(investigate(db_session, discrepancy_id)))


# --- refusals ---------------------------------------------------------------------------


@pytest.mark.parametrize("question", ARITHMETIC_QUESTIONS)
def test_refuses_arithmetic(db_session: Session, seeded: list[int], question: str) -> None:
    report = investigate(db_session, seeded[0], question=question)
    assert report.refused is True
    assert "arithmetic" in report.refusal_reason
    assert report.explanations == []
    assert not re.search(r"\d", report.refusal_reason)  # the refusal itself states no numbers


@pytest.mark.parametrize("question", MATCH_QUESTIONS)
def test_refuses_to_decide_matches(db_session: Session, seeded: list[int], question: str) -> None:
    report = investigate(db_session, seeded[0], question=question)
    assert report.refused is True
    assert "match" in report.refusal_reason


@pytest.mark.parametrize("question", NORMAL_QUESTIONS)
def test_answers_ordinary_questions(db_session: Session, seeded: list[int], question) -> None:
    report = investigate(db_session, seeded[0], question=question)
    assert report.refused is False and report.explanations


# --- the assistant can't change anything -------------------------------------------------


def test_investigating_changes_nothing(db_session: Session, seeded: list[int]) -> None:
    def snapshot():
        return (
            [
                (d.id, d.status, d.updated_at)
                for d in db_session.scalars(select(Discrepancy).order_by(Discrepancy.id))
            ],
            len(db_session.scalars(select(DiscrepancyEvent)).all()),
            len(db_session.scalars(select(ReconciliationRun)).all()),
        )

    before = snapshot()
    for discrepancy_id in seeded:
        investigate(db_session, discrepancy_id)
    db_session.rollback()
    assert snapshot() == before


def test_tools_session_is_read_only_in_postgres(db_session: Session, seeded: list[int]) -> None:
    tools = ReadOnlyTools(db_session)
    with pytest.raises(DBAPIError, match="read-only transaction"):
        db_session.execute(update(Discrepancy).values(status="resolved"))
    tools.close()


def test_search_is_constrained(db_session: Session, seeded: list[int]) -> None:
    tools = ReadOnlyTools(db_session)
    with pytest.raises(ToolError):
        tools.search_records("users", "reference", "x")
    with pytest.raises(ToolError):
        tools.search_records("provider", "amount_minor", "1")  # not a searchable field
    with pytest.raises(ToolError):
        tools.search_records("bank", "reference", "x")  # bank lines have no reference
    assert (
        len(tools.search_records("provider", "settlement_ref", "STL-20260302-01", limit=500)) == 20
    )
    tools.close()


# --- missing data -----------------------------------------------------------------------


def test_unknown_discrepancy(db_session: Session, client: TestClient) -> None:
    with pytest.raises(DiscrepancyNotFoundError):
        investigate(db_session, 999_999)
    assert client.post("/discrepancies/999999/investigate", json={}).status_code == 404


def test_missing_records_are_reported_not_invented(db_session: Session, seeded: list[int]) -> None:
    d = db_session.get(Discrepancy, seeded[0])
    d.records = [*d.records, {"source": "provider", "id": 987_654, "external_id": "GHOST"}]
    db_session.commit()
    report = investigate(db_session, d.id)
    assert any("provider:987654" in w for w in report.warnings)
    assert all("provider:987654" not in e.cited_record_ids for e in report.explanations)


def test_discrepancy_with_no_loadable_records(db_session: Session, seeded: list[int]) -> None:
    d = db_session.get(Discrepancy, seeded[0])
    d.records = [{"source": "merchant", "id": 987_655, "external_id": "GHOST"}]
    db_session.commit()
    report = investigate(db_session, d.id)
    assert report.explanations[0].cited_record_ids == [f"discrepancy:{d.id}"]
    assert "could not be loaded" in report.explanations[0].text


# --- misbehaving providers are caught ---------------------------------------------------


class ScriptedProvider:
    name = "scripted"

    def __init__(self, make):
        self._make = make

    def draft(self, ctx: InvestigationContext) -> Draft:
        return self._make(ctx)


def _good_cite(ctx: InvestigationContext) -> str:
    return ctx.records[0]["cite"]


@pytest.mark.parametrize(
    ("make", "reason"),
    [
        (
            lambda ctx: Draft(
                explanations=[
                    Explanation(
                        text="Probably a NGN 4,321.99 chargeback.",
                        cited_record_ids=[_good_cite(ctx)],
                    )
                ],
                recommended_next_step="Check it.",
                report_markdown="Report.",
            ),
            "numbers not present",
        ),
        (
            lambda ctx: Draft(
                explanations=[
                    Explanation(text="Customer error.", cited_record_ids=["provider:999999"])
                ],
                recommended_next_step="Check it.",
                report_markdown="Report.",
            ),
            "cites a record it was not given",
        ),
        (
            lambda ctx: Draft(
                explanations=[
                    Explanation(
                        text="These records match, it's fine.", cited_record_ids=[_good_cite(ctx)]
                    )
                ],
                recommended_next_step="Close it.",
                report_markdown="Report.",
            ),
            "claims records match",
        ),
        (
            lambda ctx: (_ for _ in ()).throw(ProviderError("timeout")),
            "provider failed",
        ),
    ],
)
def test_bad_drafts_fall_back_to_offline(
    db_session: Session, seeded: list[int], make, reason: str
) -> None:
    report = investigate(db_session, seeded[0], provider=ScriptedProvider(make))
    assert report.provider == "offline (fallback from scripted)"
    assert any(reason in w for w in report.warnings), report.warnings
    offline = investigate(db_session, seeded[0])
    assert report.explanations == offline.explanations


def test_well_behaved_provider_is_used(db_session: Session, seeded: list[int]) -> None:
    def make(ctx: InvestigationContext) -> Draft:
        cite = _good_cite(ctx)
        return Draft(
            explanations=[
                Explanation(text=f"Check [{cite}] at the source.", cited_record_ids=[cite])
            ],
            recommended_next_step="Call the provider.",
            report_markdown=ctx.discrepancy["summary"],  # quoting facts is fine
        )

    report = investigate(db_session, seeded[0], provider=ScriptedProvider(make))
    assert report.provider == "scripted"
    assert report.warnings == []


def test_api_endpoint(client: TestClient, seeded: list[int]) -> None:
    body = client.post(f"/discrepancies/{seeded[0]}/investigate", json={"question": "Why?"}).json()
    assert body["refused"] is False and body["provider"] == "offline"
    assert "get_related_records" in " ".join(body["tool_calls"])
    assert client.get("/assistant").json()["provider"] == "offline"


def test_read_only_setting_survives_on_the_request_session(
    db_session: Session, seeded: list[int]
) -> None:
    # After investigate() the session must be usable for normal writes again.
    investigate(db_session, seeded[0])
    db_session.execute(text("CREATE TEMP TABLE scratch (x int)"))
    db_session.rollback()
