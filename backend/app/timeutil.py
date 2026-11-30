"""Timestamp helpers: timezone-aware in, UTC out.

A naive timestamp ("2026-03-01 10:00") is ambiguous: 10:00 in Lagos is 09:00 UTC.
Guessing a zone could move a transaction to a different settlement day, so naive
timestamps are rejected instead of assumed.
"""

from datetime import UTC, datetime


class TimestampError(ValueError):
    """Raised when a timestamp is missing, malformed or naive."""


def parse_aware_timestamp(value: str) -> datetime:
    """Parse an ISO 8601 timestamp that includes an offset; return it in UTC."""
    if not isinstance(value, str):
        raise TypeError(f"expected str, got {type(value).__name__}")
    text = value.strip()
    if not text:
        raise TimestampError("timestamp is empty")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise TimestampError(f"invalid ISO 8601 timestamp {value!r}") from exc
    return ensure_utc(parsed)


def ensure_utc(value: datetime) -> datetime:
    """Convert an aware datetime to UTC; reject naive datetimes."""
    # utcoffset() is None for naive datetimes (and for a tzinfo that can't
    # answer), which is the officially documented "is this aware?" check.
    if value.tzinfo is None or value.utcoffset() is None:
        raise TimestampError(
            f"timestamp {value.isoformat()!r} has no time zone; include an offset like +01:00 or Z"
        )
    return value.astimezone(UTC)
