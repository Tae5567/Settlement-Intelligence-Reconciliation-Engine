"""The headline test: on the synthetic day, the engine finds exactly the planted problems.

Runs the pure engine on the generator's output (parsed exactly as an import would),
with no database involved. The integration suite repeats this end to end through Postgres.
"""

import pytest

from app.datagen import generate, render
from app.ingestion.service import _decode, _parse_rows
from app.models.enums import Source
from app.reconciliation.domain import BankRec, MatchMethod, MerchantRec, ProviderRec, SettlementRec
from app.reconciliation.engine import reconcile

RECORD_TYPES = {
    Source.PROVIDER: ProviderRec,
    Source.MERCHANT: MerchantRec,
    Source.SETTLEMENT: SettlementRec,
    Source.BANK: BankRec,
}


def records_from_dataset(seed: int):
    files = render(generate(seed=seed))
    out, next_id = {}, 1
    for source, rec_type in RECORD_TYPES.items():
        rows, errors, _ = _parse_rows(_decode(files[f"{source.value}.csv"]), source)
        assert errors == []
        recs = []
        for row in rows:
            recs.append(rec_type(id=next_id, **row.values))
            next_id += 1
        out[source] = recs
    return out


@pytest.mark.parametrize("seed", [42, 7, 2026])
def test_engine_finds_exactly_the_planted_problems(seed: int) -> None:
    dataset = generate(seed=seed)
    recs = records_from_dataset(seed)
    result = reconcile(
        recs[Source.PROVIDER], recs[Source.MERCHANT], recs[Source.SETTLEMENT], recs[Source.BANK]
    )

    expected = {p["key"] for p in dataset.answer_key["problems"]}
    found = {f.key for f in result.findings}
    assert found - expected == set(), "false positives"
    assert expected - found == set(), "missed problems"


def test_engine_makes_exactly_the_expected_secondary_matches() -> None:
    dataset = generate(seed=42)
    recs = records_from_dataset(42)
    by_id = {r.id: r for rs in recs.values() for r in rs}
    result = reconcile(
        recs[Source.PROVIDER], recs[Source.MERCHANT], recs[Source.SETTLEMENT], recs[Source.BANK]
    )

    secondary_txn = {
        (by_id[m.provider_id].external_id, by_id[m.merchant_id].external_id)
        for m in result.matches
        if m.category == "transaction" and m.method == MatchMethod.AMOUNT_TIME
    }
    expected_txn = {
        (s["provider_external_id"], s["merchant_external_id"])
        for s in dataset.answer_key["expected_secondary_matches"]["transactions"]
    }
    assert secondary_txn == expected_txn

    secondary_bank = {
        (by_id[m.bank_id].external_id, by_id[m.settlement_id].external_id)
        for m in result.matches
        if m.category == "bank" and m.method == MatchMethod.AMOUNT_TIME
    }
    expected_bank = {
        (s["bank_external_id"], s["settlement_ref"])
        for s in dataset.answer_key["expected_secondary_matches"]["bank"]
    }
    assert secondary_bank == expected_bank


def test_every_finding_cites_records_that_exist() -> None:
    recs = records_from_dataset(42)
    ids = {(src.value, r.id) for src, rs in recs.items() for r in rs}
    result = reconcile(
        recs[Source.PROVIDER], recs[Source.MERCHANT], recs[Source.SETTLEMENT], recs[Source.BANK]
    )
    for f in result.findings:
        assert f.citations, f.key
        for c in f.citations:
            assert (c.source, c.id) in ids
