import json

import httpx
import pytest

from app.agent.guardrails import allowed_numbers, classify_question, draft_problems, numbers_in
from app.agent.providers import OfflineProvider, OpenAICompatibleProvider, ProviderError
from app.agent.schemas import Draft, Explanation, InvestigationContext


def ctx() -> InvestigationContext:
    return InvestigationContext(
        discrepancy={
            "id": 7,
            "type": "amount_mismatch",
            "status": "open",
            "currency": "NGN",
            "amount_minor": 5_000,
            "summary": "Payment PAY-1: provider says NGN 1,000.00, merchant says NGN 950.00.",
            "details": {"difference_minor": 5_000, "reference": "PAY-1"},
            "records": [],
            "fingerprint": "amount_mismatch:payment:PAY-1",
        },
        records=[
            {
                "source": "provider",
                "cite": "provider:1",
                "external_id": "PRV-1",
                "reference": "PAY-1",
                "amount_minor": 100_000,
                "currency": "NGN",
                "occurred_at": "2026-03-02T09:00:00+00:00",
            },
            {
                "source": "merchant",
                "cite": "merchant:2",
                "external_id": "ORD-1",
                "reference": "PAY-1",
                "amount_minor": 95_000,
                "currency": "NGN",
                "occurred_at": "2026-03-02T08:59:55+00:00",
            },
        ],
        missing_records=[],
        settlement_batch=None,
    )


@pytest.mark.parametrize(
    ("question", "kind"),
    [
        ("what is the difference?", "arithmetic"),
        ("compute the fees", "arithmetic"),
        ("12 * 3", "arithmetic"),
        ("does this match the merchant order?", "match_decision"),
        ("mark these as matched", "match_decision"),
        ("why did this happen?", None),
        ("who should I contact?", None),
        (None, None),
    ],
)
def test_classify_question(question, kind) -> None:
    assert classify_question(question) == kind


def test_allowed_numbers_cover_every_spelling_of_facts() -> None:
    allowed = allowed_numbers(ctx())
    for token in ("1000.00", "950.00", "50.00", "100000", "2026", "1", "7"):
        assert token in allowed
    assert "123.45" not in allowed


def test_numbers_in_ignores_citation_ids_and_strips_commas() -> None:
    assert numbers_in("See [provider:12345] for NGN 1,000.00") == ["1000.00"]


def test_offline_draft_passes_its_own_checks() -> None:
    assert draft_problems(OfflineProvider().draft(ctx()), ctx()) == []


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        ("A fee of NGN 12.34 was taken.", "numbers not present"),
        # "4" appears nowhere in the facts (ids are 1, 2 and 7), so it counts as invented.
        ("The difference is NGN 50.00 across 4 records.", "numbers not present"),
        ("These records match.", "claims records match"),
        ("See [bank:9].", "cites a record it was not given"),
    ],
)
def test_draft_problems(text: str, problem: str) -> None:
    draft = Draft(
        explanations=[Explanation(text=text, cited_record_ids=["provider:1"])],
        recommended_next_step="Check.",
        report_markdown="Report.",
    )
    assert any(problem in p for p in draft_problems(draft, ctx()))


def test_quoting_fact_amounts_is_allowed() -> None:
    draft = Draft(
        explanations=[
            Explanation(
                text="Provider NGN 1,000.00 vs merchant NGN 950.00 [provider:1].",
                cited_record_ids=["provider:1", "merchant:2"],
            )
        ],
        recommended_next_step="Check.",
        report_markdown="Report.",
    )
    assert draft_problems(draft, ctx()) == []


# --- OpenAI-compatible provider, with a fake HTTP transport (no network) -------------


def provider_with(handler) -> OpenAICompatibleProvider:
    return OpenAICompatibleProvider(
        base_url="http://llm.local/v1",
        model="test-model",
        api_key="k",
        transport=httpx.MockTransport(handler),
    )


def test_openai_provider_sends_facts_and_parses_json() -> None:
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        content = json.dumps(
            {
                "explanations": [
                    {"text": "Partial capture [provider:1].", "cited_record_ids": ["provider:1"]}
                ],
                "recommended_next_step": "Check the capture.",
                "report_markdown": "# Report",
            }
        )
        return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})

    draft = provider_with(handler).draft(ctx())
    assert draft.explanations[0].cited_record_ids == ["provider:1"]
    assert seen["url"] == "http://llm.local/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    assert seen["body"]["temperature"] == 0
    assert "Never do arithmetic" in seen["body"]["messages"][0]["content"]
    assert "PRV-1" in seen["body"]["messages"][1]["content"]


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"error": "boom"}),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": [{"message": {"content": "not json"}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": '{"explanations": []}'}}]}),
    ],
)
def test_openai_provider_errors_become_provider_error(response: httpx.Response) -> None:
    with pytest.raises(ProviderError):
        provider_with(lambda request: response).draft(ctx())


def test_openai_provider_requires_configuration() -> None:
    with pytest.raises(ProviderError):
        OpenAICompatibleProvider(base_url="", model="")
