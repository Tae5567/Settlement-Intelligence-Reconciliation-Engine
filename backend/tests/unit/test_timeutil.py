from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.timeutil import TimestampError, ensure_utc, parse_aware_timestamp


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("2026-03-01T10:00:00Z", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        ("2026-03-01T10:00:00+00:00", datetime(2026, 3, 1, 10, 0, tzinfo=UTC)),
        # Lagos is UTC+1: 10:00 local is 09:00 UTC.
        ("2026-03-01T10:00:00+01:00", datetime(2026, 3, 1, 9, 0, tzinfo=UTC)),
        # Crossing midnight: this matters for which settlement day a payment lands in.
        ("2026-03-01T00:30:00+01:00", datetime(2026, 2, 28, 23, 30, tzinfo=UTC)),
        ("2026-03-01 10:00:00.123456-05:00", datetime(2026, 3, 1, 15, 0, 0, 123456, tzinfo=UTC)),
    ],
)
def test_parse_aware_converts_to_utc(text: str, expected: datetime) -> None:
    result = parse_aware_timestamp(text)
    assert result == expected
    assert result.utcoffset() == timedelta(0)


@pytest.mark.parametrize("text", ["2026-03-01T10:00:00", "2026-03-01 10:00", "2026-03-01"])
def test_parse_rejects_naive(text: str) -> None:
    with pytest.raises(TimestampError, match="no time zone"):
        parse_aware_timestamp(text)


@pytest.mark.parametrize(
    "text", ["", "  ", "yesterday", "2026-13-01T00:00:00Z", "01/03/2026 10:00"]
)
def test_parse_rejects_malformed(text: str) -> None:
    with pytest.raises(TimestampError):
        parse_aware_timestamp(text)


def test_parse_rejects_non_string() -> None:
    with pytest.raises(TypeError):
        parse_aware_timestamp(1700000000)  # type: ignore[arg-type]


def test_ensure_utc_rejects_naive_datetime() -> None:
    with pytest.raises(TimestampError):
        ensure_utc(datetime(2026, 3, 1, 10, 0))  # noqa: DTZ001 (naive on purpose)


def test_ensure_utc_keeps_instant_and_changes_zone() -> None:
    lagos = timezone(timedelta(hours=1))
    local = datetime(2026, 3, 1, 10, 0, tzinfo=lagos)
    converted = ensure_utc(local)
    assert converted == local  # same instant in time
    assert converted.tzinfo == UTC
    assert converted.hour == 9
