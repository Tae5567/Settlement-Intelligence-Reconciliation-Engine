import json
from collections import Counter
from pathlib import Path

import pytest

from app.datagen import generate, render
from app.fees import ILLUSTRATIVE_SCHEDULE, calculate_fee
from app.ingestion.service import _decode, _parse_rows
from app.models.enums import Source
from app.money import parse_minor_units

# backend/tests/unit/x.py -> repo root (or "/" inside the container, where data is at /data).
SAMPLES_DIR = Path(__file__).resolve().parents[3] / "data" / "samples"

EXPECTED_TYPES = {
    "missing_in_merchant",
    "amount_mismatch",
    "status_mismatch",
    "missing_in_provider",
    "missing_refund",
    "unexplained_settlement_deduction",
    "settlement_missing_from_bank",
    "unexplained_bank_credit",
}


@pytest.fixture(scope="module")
def dataset():
    return generate(seed=42)


def test_same_seed_gives_identical_bytes() -> None:
    assert render(generate(seed=7)) == render(generate(seed=7))


def test_different_seed_gives_different_data() -> None:
    assert render(generate(seed=1))["provider.csv"] != render(generate(seed=2))["provider.csv"]


def test_every_problem_type_is_planted(dataset) -> None:
    types = {p["type"] for p in dataset.answer_key["problems"]}
    assert types == EXPECTED_TYPES


def test_problem_keys_are_unique_and_counts_match(dataset) -> None:
    problems = dataset.answer_key["problems"]
    keys = [p["key"] for p in problems]
    assert len(keys) == len(set(keys))
    assert dataset.answer_key["counts"] == dict(
        sorted(Counter(p["type"] for p in problems).items())
    )


def test_about_one_thousand_payments_in_three_batches(dataset) -> None:
    payments = [r for r in dataset.provider if r["kind"] == "payment"]
    assert len(payments) == 1000
    batches = {r["settlement_ref"] for r in dataset.provider if r["settlement_ref"]}
    assert len(batches) == 3
    assert len(dataset.settlement) == 3


def test_all_generated_files_pass_import_validation(dataset) -> None:
    files = render(dataset)
    for source in Source:
        rows, errors, total = _parse_rows(_decode(files[f"{source.value}.csv"]), source)
        assert errors == [], source
        assert len(rows) == total


def test_provider_fees_follow_the_illustrative_schedule(dataset) -> None:
    for row in dataset.provider:
        amount = parse_minor_units(row["amount"])
        expected = (
            calculate_fee(amount, ILLUSTRATIVE_SCHEDULE)
            if row["kind"] == "payment" and row["status"] == "success"
            else 0
        )
        assert parse_minor_units(row["fee"]) == expected, row["external_id"]


def test_only_the_planted_batch_has_an_unexplained_deduction(dataset) -> None:
    planted = {
        p["settlement_ref"]
        for p in dataset.answer_key["problems"]
        if p["type"] == "unexplained_settlement_deduction"
    }
    for report in dataset.settlement:
        gross, fees, refunds, net = (
            parse_minor_units(report[k], allow_negative=True)
            for k in ("gross_amount", "fees", "refunds", "net_amount")
        )
        consistent = net == gross - fees - refunds
        assert consistent == (report["external_id"] not in planted)


def test_committed_samples_match_the_generator() -> None:
    # Guards against editing the generator without regenerating data/samples.
    if not SAMPLES_DIR.exists():
        pytest.skip(f"samples not mounted at {SAMPLES_DIR}")
    for name, content in render(generate(seed=42)).items():
        assert (SAMPLES_DIR / name).read_bytes() == content, f"{name} is stale; regenerate it"


def test_answer_key_is_valid_json_with_required_fields(dataset) -> None:
    key = json.loads(render(dataset)["answer_key.json"])
    assert {
        "seed",
        "trading_date",
        "problems",
        "counts",
        "expected_secondary_matches",
    } <= key.keys()
