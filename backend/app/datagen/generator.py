"""Seeded, deterministic synthetic data for one trading day.

Same seed -> byte-identical files. That matters twice over: tests can assert exact
results, and file SHA-256 idempotency means re-generating and re-importing the
samples is a no-op.

What's in a dataset:
  * ~1,000 payments across 3 settlement batches (by time of day), a few failed
    payments, and some refunds, all consistent between provider and merchant;
  * planted problems, each recorded in answer_key.json:
      missing_in_merchant, amount_mismatch, status_mismatch, missing_in_provider,
      missing_refund, unexplained_settlement_deduction, settlement_missing_from_bank,
      unexplained_bank_credit;
  * clean-but-tricky cases that must NOT be flagged (also in the answer key):
      merchant references in a different format (only a secondary match can pair
      them) and a bank credit without a settlement reference in its description.

Every problem has a `key` ("<type>:<subject>") that the reconciliation engine's
discrepancies are compared against in tests.
"""

import csv
import io
import json
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from app.fees import ILLUSTRATIVE_SCHEDULE, calculate_fee
from app.money import format_minor_units, parse_minor_units

LAGOS = timezone(timedelta(hours=1))  # WAT, no daylight saving
CURRENCY = "NGN"

PROVIDER_COLUMNS = [
    "external_id",
    "reference",
    "kind",
    "status",
    "amount",
    "fee",
    "currency",
    "occurred_at",
    "settlement_ref",
]
MERCHANT_COLUMNS = [
    "external_id",
    "reference",
    "kind",
    "status",
    "amount",
    "currency",
    "occurred_at",
]
SETTLEMENT_COLUMNS = [
    "external_id",
    "occurred_at",
    "currency",
    "gross_amount",
    "fees",
    "refunds",
    "net_amount",
    "status",
]
BANK_COLUMNS = ["external_id", "occurred_at", "currency", "amount", "description"]

# How many of each planted problem / tricky case to create.
PLANTED = {
    "missing_in_merchant": 3,
    "amount_mismatch": 3,
    "status_mismatch": 3,
    "missing_in_provider": 3,
    "missing_refund": 2,
}
NORMAL_REFUNDS = 10
REFERENCE_FORMAT_VARIANTS = 2
UNEXPLAINED_DEDUCTION_MINOR = 2_500_000  # NGN 25,000.00 withheld from batch 2
UNEXPLAINED_CREDIT_MINOR = 13_725_000  # NGN 137,250.00 from nowhere


@dataclass
class Dataset:
    provider: list[dict] = field(default_factory=list)
    merchant: list[dict] = field(default_factory=list)
    settlement: list[dict] = field(default_factory=list)
    bank: list[dict] = field(default_factory=list)
    answer_key: dict = field(default_factory=dict)


def _ts(dt: datetime) -> str:
    return dt.astimezone(LAGOS).isoformat()


def _money(minor: int) -> str:
    return format_minor_units(minor)


def generate(
    seed: int = 42, payments: int = 1000, trading_date: date = date(2026, 3, 2)
) -> Dataset:
    # A private, seeded RNG: no global state, fully reproducible. Not for security use.
    rng = random.Random(seed)  # noqa: S311
    day = trading_date.strftime("%Y%m%d")
    day_start = datetime.combine(trading_date, time(0), LAGOS)
    batch_refs = [f"STL-{day}-{n:02d}" for n in (1, 2, 3)]

    def batch_for(moment: datetime) -> str:
        hour = moment.astimezone(LAGOS).hour
        return batch_refs[0] if hour < 8 else batch_refs[1] if hour < 16 else batch_refs[2]

    # --- base payments ------------------------------------------------------------------
    # Unique seconds and unique amounts: two clean payments can never look identical,
    # so any ambiguity the engine reports is one we planted on purpose.
    seconds = sorted(rng.sample(range(60, 86_340), payments))
    amounts: list[int] = []
    used_amounts: set[int] = set()
    while len(amounts) < payments:
        amount = rng.randint(50_000, 50_000_000)  # NGN 500.00 .. NGN 500,000.00
        if amount not in used_amounts:
            used_amounts.add(amount)
            amounts.append(amount)

    base = []
    for i, (sec, amount) in enumerate(zip(seconds, amounts, strict=True), start=1):
        at = day_start + timedelta(seconds=sec)
        base.append(
            {
                "n": i,
                "reference": f"PAY-{day}-{i:06d}",
                "provider_id": f"PRV-{day}-{i:06d}",
                "merchant_id": f"ORD-{day}-{i:06d}",
                "amount": amount,
                "at": at,
                "merchant_at": at - timedelta(seconds=rng.randint(1, 20)),
                "failed": rng.random() < 0.04,
            }
        )

    # Pick disjoint sets of successful payments for each special case.
    successful = [p["n"] for p in base if not p["failed"]]
    needed = (
        NORMAL_REFUNDS
        + PLANTED["missing_refund"]
        + PLANTED["missing_in_merchant"]
        + PLANTED["amount_mismatch"]
        + PLANTED["status_mismatch"]
        + REFERENCE_FORMAT_VARIANTS
    )
    chosen = rng.sample(successful, needed)
    cursor = 0

    def take(count: int) -> set[int]:
        nonlocal cursor
        picked = set(chosen[cursor : cursor + count])
        cursor += count
        return picked

    refunded = take(NORMAL_REFUNDS)
    missing_refund = take(PLANTED["missing_refund"])
    missing_in_merchant = take(PLANTED["missing_in_merchant"])
    amount_mismatch = take(PLANTED["amount_mismatch"])
    status_mismatch = take(PLANTED["status_mismatch"])
    reference_variant = take(REFERENCE_FORMAT_VARIANTS)

    data = Dataset()
    problems: list[dict] = []
    secondary_matches: list[dict] = []
    refund_seq = 0

    for p in base:
        n, ref, amount = p["n"], p["reference"], p["amount"]
        provider_failed = p["failed"] or n in status_mismatch
        fee = 0 if provider_failed else calculate_fee(amount, ILLUSTRATIVE_SCHEDULE)

        data.provider.append(
            {
                "external_id": p["provider_id"],
                "reference": ref,
                "kind": "payment",
                "status": "failed" if provider_failed else "success",
                "amount": _money(amount),
                "fee": _money(fee),
                "currency": CURRENCY,
                "occurred_at": _ts(p["at"]),
                "settlement_ref": "" if provider_failed else batch_for(p["at"]),
            }
        )

        # Merchant side of the payment.
        merchant_ref = ref.replace("-", "") if n in reference_variant else ref
        merchant_amount = amount
        merchant_status = "failed" if p["failed"] else "paid"
        if n in amount_mismatch:
            delta = rng.choice([-1, 1]) * rng.choice([100, 5_000, 100_000])
            merchant_amount = amount + delta if amount + delta > 0 else amount - delta
        if n in refunded or n in missing_refund:
            merchant_status = "refunded"
        if n not in missing_in_merchant:
            data.merchant.append(
                {
                    "external_id": p["merchant_id"],
                    "reference": merchant_ref,
                    "kind": "payment",
                    "status": merchant_status,
                    "amount": _money(merchant_amount),
                    "currency": CURRENCY,
                    "occurred_at": _ts(p["merchant_at"]),
                }
            )

        if n in missing_in_merchant:
            problems.append(
                {
                    "key": f"missing_in_merchant:payment:{ref}",
                    "type": "missing_in_merchant",
                    "reference": ref,
                    "provider_external_id": p["provider_id"],
                }
            )
        if n in amount_mismatch:
            problems.append(
                {
                    "key": f"amount_mismatch:payment:{ref}",
                    "type": "amount_mismatch",
                    "reference": ref,
                    "provider_amount": _money(amount),
                    "merchant_amount": _money(merchant_amount),
                }
            )
        if n in status_mismatch:
            problems.append(
                {
                    "key": f"status_mismatch:payment:{ref}",
                    "type": "status_mismatch",
                    "reference": ref,
                    "provider_status": "failed",
                    "merchant_status": merchant_status,
                }
            )
        if n in reference_variant:
            secondary_matches.append(
                {
                    "provider_external_id": p["provider_id"],
                    "merchant_external_id": p["merchant_id"],
                    "provider_reference": ref,
                    "merchant_reference": merchant_ref,
                }
            )

        # Refunds: later the same day, full or partial.
        if n in refunded or n in missing_refund:
            refund_seq += 1
            refund_at = min(
                p["at"] + timedelta(seconds=rng.randint(600, 14_400)),
                day_start + timedelta(seconds=86_399),
            )
            refund_amount = amount if rng.random() < 0.5 else rng.randint(amount // 10, amount - 1)
            merchant_refund_id = f"RFD-{day}-{refund_seq:04d}"
            data.merchant.append(
                {
                    "external_id": merchant_refund_id,
                    "reference": ref,
                    "kind": "refund",
                    "status": "refunded",
                    "amount": _money(refund_amount),
                    "currency": CURRENCY,
                    "occurred_at": _ts(refund_at - timedelta(seconds=rng.randint(1, 20))),
                }
            )
            if n in refunded:
                data.provider.append(
                    {
                        "external_id": f"PRV-R-{day}-{refund_seq:04d}",
                        "reference": ref,
                        "kind": "refund",
                        "status": "success",
                        "amount": _money(refund_amount),
                        "fee": _money(0),
                        "currency": CURRENCY,
                        "occurred_at": _ts(refund_at),
                        "settlement_ref": batch_for(refund_at),
                    }
                )
            else:
                problems.append(
                    {
                        "key": f"missing_refund:refund:{ref}",
                        "type": "missing_refund",
                        "reference": ref,
                        "merchant_external_id": merchant_refund_id,
                        "amount": _money(refund_amount),
                    }
                )

    # Merchant orders the provider never saw. Amounts avoid every provider amount so a
    # secondary (amount + time) match can't accidentally pair them with something.
    for k in range(1, PLANTED["missing_in_provider"] + 1):
        ref = f"PAY-{day}-9{k:05d}"
        amount = rng.randint(50_000, 50_000_000)
        while amount in used_amounts:
            amount += 1
        used_amounts.add(amount)
        at = day_start + timedelta(seconds=rng.randint(60, 86_340))
        data.merchant.append(
            {
                "external_id": f"ORD-{day}-9{k:05d}",
                "reference": ref,
                "kind": "payment",
                "status": "paid",
                "amount": _money(amount),
                "currency": CURRENCY,
                "occurred_at": _ts(at),
            }
        )
        problems.append(
            {
                "key": f"missing_in_provider:payment:{ref}",
                "type": "missing_in_provider",
                "reference": ref,
                "merchant_external_id": f"ORD-{day}-9{k:05d}",
            }
        )

    # --- settlement reports: computed from the provider's own records -----------------
    report_at = datetime.combine(trading_date + timedelta(days=1), time(2, 0), LAGOS)
    nets: dict[str, int] = {}
    for idx, batch_ref in enumerate(batch_refs):
        rows = [
            r
            for r in data.provider
            if r["settlement_ref"] == batch_ref and r["status"] == "success"
        ]
        gross = sum(_minor(r["amount"]) for r in rows if r["kind"] == "payment")
        fees = sum(_minor(r["fee"]) for r in rows if r["kind"] == "payment")
        refunds = sum(_minor(r["amount"]) for r in rows if r["kind"] == "refund")
        expected_net = gross - fees - refunds
        net = expected_net
        if idx == 1:  # batch 2: the provider withheld money without saying why
            net -= UNEXPLAINED_DEDUCTION_MINOR
            problems.append(
                {
                    "key": f"unexplained_settlement_deduction:{batch_ref}",
                    "type": "unexplained_settlement_deduction",
                    "settlement_ref": batch_ref,
                    "expected_net": _money(expected_net),
                    "reported_net": _money(net),
                    "difference": _money(expected_net - net),
                }
            )
        nets[batch_ref] = net
        data.settlement.append(
            {
                "external_id": batch_ref,
                "occurred_at": _ts(report_at + timedelta(minutes=5 * idx)),
                "currency": CURRENCY,
                "gross_amount": _money(gross),
                "fees": _money(fees),
                "refunds": _money(refunds),
                "net_amount": _money(net),
                "status": "success",
            }
        )

    # --- bank statement -----------------------------------------------------------------
    bank_day = trading_date + timedelta(days=1)
    bank_lines = [
        # Batch 1 arrives with a generic narration: only a secondary match can pair it.
        (time(9, 12), nets[batch_refs[0]], "NIP TRF SETTLEMENT CREDIT"),
        (time(9, 47), nets[batch_refs[1]], f"SETTLEMENT {batch_refs[1]}"),
        # Batch 3 never arrives (settlement_missing_from_bank).
        (time(11, 3), UNEXPLAINED_CREDIT_MINOR, "INWARD TRANSFER 88231 UNKNOWN SENDER"),
        (time(12, 0), -400, "SMS ALERT CHARGES"),  # debits are not reconciled
        (time(16, 30), -150_000, "ACCOUNT MAINTENANCE FEE"),
    ]
    assert UNEXPLAINED_CREDIT_MINOR not in nets.values()
    for seq, (at, amount, description) in enumerate(bank_lines, start=1):
        data.bank.append(
            {
                "external_id": f"BNK-{bank_day:%Y%m%d}-{seq:04d}",
                "occurred_at": _ts(datetime.combine(bank_day, at, LAGOS)),
                "currency": CURRENCY,
                "amount": _money(amount),
                "description": description,
            }
        )
    problems.append(
        {
            "key": f"settlement_missing_from_bank:{batch_refs[2]}",
            "type": "settlement_missing_from_bank",
            "settlement_ref": batch_refs[2],
            "expected_amount": _money(nets[batch_refs[2]]),
        }
    )
    problems.append(
        {
            "key": f"unexplained_bank_credit:{data.bank[2]['external_id']}",
            "type": "unexplained_bank_credit",
            "bank_external_id": data.bank[2]["external_id"],
            "amount": _money(UNEXPLAINED_CREDIT_MINOR),
        }
    )

    data.provider.sort(key=lambda r: (r["occurred_at"], r["external_id"]))
    data.merchant.sort(key=lambda r: (r["occurred_at"], r["external_id"]))

    counts: dict[str, int] = {}
    for prob in problems:
        counts[prob["type"]] = counts.get(prob["type"], 0) + 1
    data.answer_key = {
        "description": "Planted problems in this synthetic dataset. The reconciliation engine "
        "must report exactly these discrepancies: no more, no fewer.",
        "seed": seed,
        "trading_date": trading_date.isoformat(),
        "currency": CURRENCY,
        "fee_schedule": "illustrative only: 1.40% + NGN 50.00, capped at NGN 1,800.00",
        "counts": dict(sorted(counts.items())),
        "problems": sorted(problems, key=lambda x: x["key"]),
        "expected_secondary_matches": {
            "transactions": secondary_matches,
            "bank": [
                {"bank_external_id": data.bank[0]["external_id"], "settlement_ref": batch_refs[0]}
            ],
        },
        "generated_rows": {
            "provider": len(data.provider),
            "merchant": len(data.merchant),
            "settlement": len(data.settlement),
            "bank": len(data.bank),
        },
    }
    return data


def _minor(text: str) -> int:
    return parse_minor_units(text, allow_negative=True)


def to_csv(rows: list[dict], columns: list[str]) -> bytes:
    buffer = io.StringIO()
    # "\n" line endings and no BOM: identical bytes on every OS, so the SHA-256 is stable.
    writer = csv.DictWriter(buffer, fieldnames=columns, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue().encode("utf-8")


def render(dataset: Dataset) -> dict[str, bytes]:
    """File name -> exact bytes. Pure function, handy for tests."""
    return {
        "provider.csv": to_csv(dataset.provider, PROVIDER_COLUMNS),
        "merchant.csv": to_csv(dataset.merchant, MERCHANT_COLUMNS),
        "settlement.csv": to_csv(dataset.settlement, SETTLEMENT_COLUMNS),
        "bank.csv": to_csv(dataset.bank, BANK_COLUMNS),
        "answer_key.json": (json.dumps(dataset.answer_key, indent=2) + "\n").encode("utf-8"),
    }


def write(dataset: Dataset, out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, content in render(dataset).items():
        path = out_dir / name
        path.write_bytes(content)
        written.append(path)
    return written
