"""Fee calculation.

The fee schedule used in this project is ILLUSTRATIVE ONLY. It is not any real payment
provider's pricing. Real schedules vary by provider, merchant contract, card type and
channel; plug the real numbers in via fee rules.
"""

from dataclasses import dataclass

from app.money import MoneyError, bps_of


@dataclass(frozen=True)
class FeeSchedule:
    bps: int  # percentage part, in basis points (100 bps = 1%)
    flat_minor: int  # fixed part per transaction, in minor units
    cap_minor: int | None = None  # maximum total fee, in minor units (None = no cap)

    def __post_init__(self) -> None:
        if (
            self.bps < 0
            or self.flat_minor < 0
            or (self.cap_minor is not None and self.cap_minor < 0)
        ):
            raise MoneyError("fee schedule values must not be negative")


# Illustrative default: 1.40% + NGN 50.00, capped at NGN 1,800.00.
ILLUSTRATIVE_SCHEDULE = FeeSchedule(bps=140, flat_minor=5_000, cap_minor=180_000)


def calculate_fee(amount_minor: int, schedule: FeeSchedule) -> int:
    """Fee for one payment: bps (rounded half-even) + flat, then capped.

    The fee never exceeds the amount itself: a NGN 10.00 payment can't cost NGN 50.00.
    """
    if amount_minor < 0:
        raise MoneyError("amount must not be negative")
    fee = bps_of(amount_minor, schedule.bps) + schedule.flat_minor
    if schedule.cap_minor is not None:
        fee = min(fee, schedule.cap_minor)
    return min(fee, amount_minor)
