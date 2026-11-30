"""CLI: python -m app.datagen --out /data/samples --seed 42"""

import argparse
from datetime import date
from pathlib import Path

from app.datagen.generator import generate, write


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate one trading day of synthetic data.")
    parser.add_argument("--out", type=Path, default=Path("/data/samples"))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--payments", type=int, default=1000)
    parser.add_argument("--date", type=date.fromisoformat, default=date(2026, 3, 2))
    args = parser.parse_args()

    dataset = generate(seed=args.seed, payments=args.payments, trading_date=args.date)
    for path in write(dataset, args.out):
        print(f"wrote {path}")
    counts = dataset.answer_key["counts"]
    print(f"planted problems: {sum(counts.values())} {counts}")


if __name__ == "__main__":
    main()
