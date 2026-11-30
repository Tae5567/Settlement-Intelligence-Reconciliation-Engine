from decimal import Decimal

import pytest

from app.money import (
    MAX_MINOR_UNITS,
    MoneyError,
    bps_of,
    format_minor_units,
    normalize_currency,
    parse_minor_units,
)

# --- parse_minor_units: valid input -------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("0", 0),
        ("0.00", 0),
        ("1", 100),
        ("1.5", 150),  # one decimal place is fine: means 1.50
        ("1.05", 105),
        ("0.01", 1),  # smallest unit
        ("1234.56", 123456),
        ("  42.10 ", 4210),  # surrounding whitespace from CSV cells is tolerated
        ("007.00", 700),  # leading zeros don't change the value
    ],
)
def test_parse_valid_amounts(text: str, expected: int) -> None:
    assert parse_minor_units(text) == expected


def test_parse_is_exact_where_float_would_drift() -> None:
    # float(0.29) * 100 == 28.999999999999996, so int() would give 28. Decimal gives 29.
    assert int(float("0.29") * 100) == 28
    assert parse_minor_units("0.29") == 29


def test_parse_largest_value_that_fits_bigint() -> None:
    biggest = format_minor_units(MAX_MINOR_UNITS)
    assert parse_minor_units(biggest) == MAX_MINOR_UNITS


def test_parse_rejects_value_beyond_bigint() -> None:
    too_big = format_minor_units(MAX_MINOR_UNITS + 1)
    with pytest.raises(MoneyError, match="too large"):
        parse_minor_units(too_big)


# --- parse_minor_units: invalid input -----------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "1.005",  # three decimals: rejected, never rounded
        "1.000",  # three decimals even though the value is "round"
        "NaN",
        "nan",
        "Infinity",
        "-Infinity",
        "inf",
        "1e3",  # scientific notation
        "1E-2",
        "1,000.00",  # thousands separators are ambiguous across locales
        "1.000,00",
        "+5",
        ".5",
        "5.",
        "abc",
        "12 34",
        "١٢٣",  # Arabic-Indic digits: \d would accept these, [0-9] does not
        "₦100",
        "--1",
    ],
)
def test_parse_rejects_malformed(text: str) -> None:
    with pytest.raises(MoneyError):
        parse_minor_units(text)


@pytest.mark.parametrize("text", ["", "   "])
def test_parse_rejects_empty(text: str) -> None:
    with pytest.raises(MoneyError, match="empty"):
        parse_minor_units(text)


def test_parse_rejects_negative_by_default() -> None:
    with pytest.raises(MoneyError, match="negative"):
        parse_minor_units("-1.00")


def test_parse_allows_negative_when_asked() -> None:
    assert parse_minor_units("-1.50", allow_negative=True) == -150


def test_negative_zero_is_zero_and_allowed() -> None:
    assert parse_minor_units("-0.00") == 0


def test_parse_refuses_float_type() -> None:
    with pytest.raises(TypeError, match="floats"):
        parse_minor_units(1.5)  # type: ignore[arg-type]


@pytest.mark.parametrize("value", [150, Decimal("1.50"), None])
def test_parse_refuses_non_string_types(value: object) -> None:
    with pytest.raises(TypeError):
        parse_minor_units(value)  # type: ignore[arg-type]


# --- format_minor_units -------------------------------------------------------------


@pytest.mark.parametrize(
    ("minor", "expected"),
    [(0, "0.00"), (1, "0.01"), (10, "0.10"), (123456, "1234.56"), (-150, "-1.50"), (-1, "-0.01")],
)
def test_format(minor: int, expected: str) -> None:
    assert format_minor_units(minor) == expected


@pytest.mark.parametrize("minor", [0, 1, 99, 100, 123456, -1, -98765, MAX_MINOR_UNITS])
def test_format_then_parse_round_trips(minor: int) -> None:
    assert parse_minor_units(format_minor_units(minor), allow_negative=True) == minor


@pytest.mark.parametrize("bad", [1.5, True, "100"])
def test_format_refuses_non_int(bad: object) -> None:
    with pytest.raises(TypeError):
        format_minor_units(bad)  # type: ignore[arg-type]


# --- bps_of (the only place rounding is allowed) -------------------------------------


@pytest.mark.parametrize(
    ("amount", "bps", "expected"),
    [
        (100_000, 150, 1_500),  # 1.5% of 1,000.00 = 15.00 exactly
        (0, 150, 0),
        (100_000, 0, 0),
        (12_345, 10_000, 12_345),  # 100%
        # Half-even: exact halves go to the nearest even integer.
        (50, 1_000, 5),  # 10% of 50 = 5.0, no rounding
        (25, 1_000, 2),  # 2.5 -> 2 (2 is even)
        (35, 1_000, 4),  # 3.5 -> 4 (4 is even)
        (45, 1_000, 4),  # 4.5 -> 4
        (55, 1_000, 6),  # 5.5 -> 6
        (26, 1_000, 3),  # 2.6 -> 3: not a half, rounds normally
        (24, 1_000, 2),  # 2.4 -> 2
        (1, 1, 0),  # 0.0001 -> 0
    ],
)
def test_bps_of_rounds_half_even(amount: int, bps: int, expected: int) -> None:
    assert bps_of(amount, bps) == expected


def test_half_even_is_unbiased_over_many_halves() -> None:
    # Half-up would round all ten halves up (+5.0 total drift); half-even nets to zero.
    amounts = [5, 15, 25, 35, 45, 55, 65, 75, 85, 95]  # 10% of each ends in .5
    exact_total = sum(Decimal(a) / 10 for a in amounts)
    rounded_total = sum(bps_of(a, 1_000) for a in amounts)
    assert rounded_total == exact_total


def test_bps_of_rejects_negative_bps() -> None:
    with pytest.raises(MoneyError):
        bps_of(100, -1)


@pytest.mark.parametrize(("amount", "bps"), [(1.0, 100), (100, 1.5), (True, 100), (100, True)])
def test_bps_of_refuses_non_int(amount: object, bps: object) -> None:
    with pytest.raises(TypeError):
        bps_of(amount, bps)  # type: ignore[arg-type]


# --- currency -----------------------------------------------------------------------


@pytest.mark.parametrize(("code", "expected"), [("NGN", "NGN"), ("ngn", "NGN"), (" usd ", "USD")])
def test_normalize_currency(code: str, expected: str) -> None:
    assert normalize_currency(code) == expected


@pytest.mark.parametrize("code", ["", "NG", "NAIRA", "XYZ", "JPY", None])
def test_normalize_currency_rejects_unknown(code: object) -> None:
    with pytest.raises(MoneyError):
        normalize_currency(code)  # type: ignore[arg-type]
