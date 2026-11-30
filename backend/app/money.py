"""Money helpers. All amounts inside the system are integers in minor units (kobo).

Why integers? Binary floats cannot represent most decimal fractions exactly
(0.1 + 0.2 != 0.3), and in reconciliation a one-kobo drift is a real discrepancy.
Integers add, subtract and compare exactly. Decimal is used only at the edges:
turning text into minor units, and computing percentage-based fees.
"""

import re
from decimal import ROUND_HALF_EVEN, Decimal

MINOR_UNITS_PER_MAJOR = 100

# Every supported currency uses 2 decimal places (exponent 2). Adding a currency
# with a different exponent (e.g. JPY=0) would need a per-currency exponent.
SUPPORTED_CURRENCIES = frozenset({"NGN", "USD", "GBP", "EUR"})

# Largest value a Postgres BIGINT column can hold.
MAX_MINOR_UNITS = 2**63 - 1

# Strict format: optional minus, ASCII digits, optional 1-2 decimal places.
# [0-9] instead of \d on purpose: \d also matches non-ASCII digits like "١٢٣".
# This regex rejects "1e3", "1,000.00", "+5", ".5", "5." and anything with
# more than two decimals. That's deliberate: ambiguous input should fail rather than guess.
_AMOUNT_RE = re.compile(r"-?[0-9]+(\.[0-9]{1,2})?")


class MoneyError(ValueError):
    """Raised when an amount or currency is invalid."""


def parse_minor_units(value: str, *, allow_negative: bool = False) -> int:
    """Parse a decimal string like "1234.50" into minor units (123450).

    Never rounds: "1.005" is rejected, not rounded to 1.00 or 1.01. Rounding while
    parsing would silently change what the source system said.
    """
    if isinstance(value, float):
        # Refuse floats outright: by the time a value is a float, precision may already be lost.
        raise TypeError("floats are not accepted for money; pass a string")
    if not isinstance(value, str):
        raise TypeError(f"expected str, got {type(value).__name__}")

    text = value.strip()
    if not text:
        raise MoneyError("amount is empty")
    # The regex also rejects "NaN", "Infinity" and "inf", which Decimal() would accept.
    if not _AMOUNT_RE.fullmatch(text):
        raise MoneyError(f"invalid amount {value!r}: expected digits with at most 2 decimal places")

    # Decimal arithmetic is exact here because the input has at most 2 decimals,
    # so multiplying by 100 always produces a whole number.
    minor = int(Decimal(text) * MINOR_UNITS_PER_MAJOR)

    if minor < 0 and not allow_negative:
        raise MoneyError(f"negative amount {value!r} is not allowed here")
    if abs(minor) > MAX_MINOR_UNITS:
        raise MoneyError(f"amount {value!r} is too large")
    return minor


def format_minor_units(minor: int) -> str:
    """Format minor units as a plain decimal string: 123450 -> "1234.50"."""
    _require_int(minor, "minor")
    sign = "-" if minor < 0 else ""
    major, cents = divmod(abs(minor), MINOR_UNITS_PER_MAJOR)
    return f"{sign}{major}.{cents:02d}"


def format_display(minor: int, currency: str) -> str:
    """Human-friendly: 123456789 -> "NGN 1,234,567.89". For text, never for storage."""
    plain = format_minor_units(minor)
    sign = "-" if plain.startswith("-") else ""
    major, cents = plain.lstrip("-").split(".")
    return f"{sign}{currency} {int(major):,}.{cents}"


def bps_of(amount_minor: int, bps: int) -> int:
    """Return `bps` basis points of an amount (1 bps = 0.01%), rounded half-even.

    This is the only place rounding happens. Half-even ("banker's rounding") rounds
    exact halves to the nearest even number, so over many transactions the rounding
    errors cancel out instead of always drifting upwards like half-up does.
    """
    _require_int(amount_minor, "amount_minor")
    _require_int(bps, "bps")
    if bps < 0:
        raise MoneyError("bps must not be negative")
    exact = Decimal(amount_minor) * Decimal(bps) / Decimal(10_000)
    return int(exact.quantize(Decimal(1), rounding=ROUND_HALF_EVEN))


def normalize_currency(code: str) -> str:
    """Validate an ISO 4217 code against the supported set; returns it upper-cased."""
    if not isinstance(code, str):
        raise MoneyError("currency must be a string")
    normalized = code.strip().upper()
    if normalized not in SUPPORTED_CURRENCIES:
        raise MoneyError(f"unsupported currency {code!r}")
    return normalized


def _require_int(value: object, name: str) -> None:
    # bool is a subclass of int in Python (True == 1); treating True as one kobo
    # would hide bugs, so reject it explicitly.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int, got {type(value).__name__}")
