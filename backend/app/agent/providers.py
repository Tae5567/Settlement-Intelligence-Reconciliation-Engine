"""LLM providers behind one small interface.

* OfflineProvider (default): deterministic templates per discrepancy type. No network,
  no API key, same output every time. It only rearranges facts it was given.
* OpenAICompatibleProvider: any server speaking the OpenAI chat-completions API, such
  as a local Ollama (http://localhost:11434/v1) or a free-tier hosted API. Configured
  with AGENT_BASE_URL / AGENT_MODEL / AGENT_API_KEY. Its output goes through exactly the
  same guardrails, and falls back to the offline draft if it misbehaves.
"""

import json
from typing import Protocol

import httpx
from pydantic import ValidationError

from app.agent.schemas import Draft, Explanation, InvestigationContext
from app.money import format_display


class ProviderError(RuntimeError):
    pass


class LLMProvider(Protocol):
    name: str

    def draft(self, ctx: InvestigationContext) -> Draft: ...


# --- offline --------------------------------------------------------------------------

# Hypotheses per discrepancy type: (explanation, which records to cite).
# "all" cites every related record; "provider"/"merchant"/... cites that source only.
HYPOTHESES: dict[str, list[tuple[str, str]]] = {
    "amount_mismatch": [
        (
            "The order total may have changed on one side after checkout (a discount, delivery "
            "charge or tip applied by only one system).",
            "all",
        ),
        (
            "The provider may have captured a different amount than the merchant recorded, "
            "for example a partial capture.",
            "provider",
        ),
        ("A manual edit or data-entry error in the merchant system.", "merchant"),
    ],
    "status_mismatch": [
        (
            "The merchant may have marked the order paid on the customer's redirect, before "
            "the provider's final status arrived.",
            "merchant",
        ),
        (
            "The payment may have been declined or reversed after authorisation, and the "
            "merchant system did not receive or process the update.",
            "provider",
        ),
    ],
    "missing_in_merchant": [
        (
            "The merchant system may never have received or processed the provider's "
            "notification (webhook) for this payment.",
            "provider",
        ),
        ("The order may exist in the merchant system under a different reference.", "provider"),
    ],
    "missing_in_provider": [
        (
            "The order may have been marked paid without a completed payment (abandoned "
            "checkout, test order or manual override).",
            "merchant",
        ),
        ("The payment may have gone through a different provider or channel.", "merchant"),
        ("The reference may have been mistyped on one side.", "merchant"),
    ],
    "missing_refund": [
        (
            "The refund may have been recorded in the merchant system but never submitted "
            "to the provider.",
            "merchant",
        ),
        (
            "The provider may still be processing the refund, so it is not in the provider's "
            "records yet.",
            "merchant",
        ),
    ],
    "fee_mismatch": [
        (
            "The provider may have applied a different pricing tier (for example an "
            "international card) than the configured fee rule.",
            "provider",
        ),
        ("The configured fee rule may be out of date with the merchant's contract.", "provider"),
    ],
    "unexplained_settlement_deduction": [
        (
            "The provider may have deducted a chargeback, dispute or reserve from this batch "
            "without listing it in the report.",
            "all",
        ),
        ("A fee or adjustment from an earlier period may have been netted off.", "all"),
    ],
    "unexplained_settlement_excess": [
        (
            "The provider may have released a previously held reserve or a prior-period "
            "adjustment into this batch.",
            "all",
        ),
    ],
    "settlement_missing_from_bank": [
        (
            "The payout may still be in transit (weekend, public holiday or bank processing "
            "delay).",
            "all",
        ),
        ("The payout may have been sent to a different bank account.", "all"),
        (
            "The credit may have arrived with a narration and amount that the engine could "
            "not tie to this batch.",
            "all",
        ),
    ],
    "bank_amount_mismatch": [
        ("The bank or an intermediary may have deducted transfer charges from the payout.", "all"),
        ("The provider may have paid a different amount than it reported.", "all"),
    ],
    "unexplained_bank_credit": [
        ("It may be a settlement for a batch whose report has not been imported yet.", "all"),
        (
            "It may be unrelated to card payments, such as a direct customer transfer or a "
            "supplier refund.",
            "all",
        ),
    ],
    "missing_settlement_report": [
        ("The settlement report for this batch may not have been exported or imported yet.", "all"),
    ],
    "ambiguous_match": [
        (
            "Several records share the same reference or the same amount and time, so the "
            "engine could not tell which belong together, for example a retried payment or a "
            "duplicated order.",
            "all",
        ),
    ],
    "ambiguous_bank_match": [
        (
            "Several bank credits and settlements could belong together, so the engine left "
            "the decision to a person.",
            "all",
        ),
    ],
}

NEXT_STEPS: dict[str, str] = {
    "amount_mismatch": (
        "Open the order in the merchant system and the transaction in the provider "
        "dashboard, and confirm which amount the customer was actually charged."
    ),
    "status_mismatch": (
        "Confirm the final payment status with the provider before fulfilling or "
        "refunding the order."
    ),
    "missing_in_merchant": (
        "Search the merchant system for an order with the same amount and time, and check"
        " the webhook delivery log."
    ),
    "missing_in_provider": (
        "Check whether the customer was actually charged (provider dashboard, other "
        "channels) before treating the order as paid."
    ),
    "missing_refund": (
        "Check the refund queue in the merchant system and the provider dashboard; "
        "resubmit the refund if it was never sent."
    ),
    "fee_mismatch": (
        "Compare the charged fee with the merchant's contract and the card type; update "
        "the fee rule or raise a fee dispute."
    ),
    "unexplained_settlement_deduction": (
        "Ask the provider for an itemised statement of this settlement batch, including "
        "chargebacks and reserves."
    ),
    "unexplained_settlement_excess": (
        "Ask the provider for an itemised statement of this settlement batch to identify "
        "the extra amount."
    ),
    "settlement_missing_from_bank": (
        "Check the bank statement for the following days and ask the provider for the "
        "payout trace reference."
    ),
    "bank_amount_mismatch": (
        "Ask the bank for the transfer details, including any charges, and compare with "
        "the provider's payout record."
    ),
    "unexplained_bank_credit": (
        "Ask the bank for the sender details, then check for a settlement report or "
        "another income source that explains it."
    ),
    "missing_settlement_report": (
        "Export the settlement report for this batch from the provider and import it."
    ),
    "ambiguous_match": (
        "Review the listed records side by side and decide which belong together; record "
        "the decision in a note."
    ),
    "ambiguous_bank_match": (
        "Review the listed credits and settlements and decide which belong together; "
        "record the decision in a note."
    ),
}
GENERIC = [("The cited records disagree; a person should compare them at the source.", "all")]
GENERIC_STEP = "Compare the cited records in the source systems and record what you find in a note."


def _record_line(r: dict, currency: str) -> str:
    parts = [f"[{r['cite']}] {r['source']} {r['external_id']}"]
    for key in ("reference", "kind", "status"):
        if r.get(key):
            parts.append(f"{key} {r[key]}")
    for key in ("amount_minor", "net_minor"):
        if r.get(key) is not None:
            parts.append(format_display(r[key], r.get("currency") or currency))
    if r.get("description"):
        parts.append(f"'{r['description']}'")
    return ", ".join(parts)


class OfflineProvider:
    name = "offline"

    def draft(self, ctx: InvestigationContext) -> Draft:
        d = ctx.discrepancy
        by_source: dict[str, list[str]] = {}
        for r in ctx.records:
            by_source.setdefault(r["source"], []).append(r["cite"])
        everything = [r["cite"] for r in ctx.records]

        explanations = []
        for text, scope in HYPOTHESES.get(d["type"], GENERIC):
            cites = everything if scope == "all" else by_source.get(scope, everything)
            if cites:
                explanations.append(Explanation(text=text, cited_record_ids=cites))
        if not explanations:
            # No related records could be loaded: say so rather than guess.
            explanations = [
                Explanation(
                    text="The records behind this discrepancy could not be loaded, so no "
                    "explanation can be grounded in evidence.",
                    cited_record_ids=[ctx.self_cite],
                )
            ]
        step = NEXT_STEPS.get(d["type"], GENERIC_STEP)

        lines = [
            f"# Investigation: {d['type'].replace('_', ' ')} (discrepancy {d['id']})",
            "",
            "## What the engine found",
            d["summary"],
            "",
            "## Records",
            *(f"- {_record_line(r, d['currency'])}" for r in ctx.records),
        ]
        if ctx.missing_records:
            lines += [
                "",
                "Some cited records could not be found: " + ", ".join(ctx.missing_records),
            ]
        if ctx.settlement_batch:
            b = ctx.settlement_batch
            lines += [
                "",
                "## Settlement batch",
                f"- {b['settlement_ref']}: state {b['state']}, expected "
                f"{format_display(b['expected_net_minor'], b['currency'])}, outstanding "
                f"{format_display(b['outstanding_minor'], b['currency'])}",
            ]
        lines += ["", "## Plausible explanations"]
        lines += [
            f"- {e.text} ({', '.join(f'[{c}]' for c in e.cited_record_ids if c != 'none')})"
            for e in explanations
        ]
        lines += ["", "## Recommended next step", step]
        return Draft(
            explanations=explanations, recommended_next_step=step, report_markdown="\n".join(lines)
        )


# --- OpenAI-compatible ----------------------------------------------------------------

SYSTEM_PROMPT = """You help a payments operations analyst understand ONE reconciliation discrepancy.
Rules you must follow:
- Use ONLY the facts in the user message. Do not invent records, amounts, dates or IDs.
- Never do arithmetic and never state a number that is not already in the facts.
- Never say or imply that records match or should be matched; a deterministic engine
  decides that.
- Cite records with their "cite" keys, e.g. [provider:12], and list them in cited_record_ids.
- Offer plausible explanations (hypotheses), a recommended next step for a human, and a
  short report.
Reply with JSON only:
{"explanations": [{"text": "...", "cited_record_ids": ["provider:12"]}],
 "recommended_next_step": "...", "report_markdown": "..."}"""


class OpenAICompatibleProvider:
    name = "openai_compatible"

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout: float = 30.0,
        transport: httpx.BaseTransport | None = None,  # tests inject a fake transport
    ):
        if not base_url or not model:
            raise ProviderError("AGENT_BASE_URL and AGENT_MODEL are required for this provider")
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self._client = httpx.Client(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout, transport=transport
        )
        self._model = model

    def draft(self, ctx: InvestigationContext) -> Draft:
        facts = {
            "discrepancy": ctx.discrepancy,
            "records": ctx.records,
            "missing_records": ctx.missing_records,
            "settlement_batch": ctx.settlement_batch,
        }
        payload = {
            "model": self._model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": json.dumps(facts, default=str)},
            ],
        }
        try:
            response = self._client.post("/chat/completions", json=payload)
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            return Draft.model_validate(json.loads(content))
        except (
            httpx.HTTPError,
            KeyError,
            IndexError,
            TypeError,
            json.JSONDecodeError,
            ValidationError,
        ) as exc:
            raise ProviderError(f"{type(exc).__name__}: {exc}") from exc
