"""CSV-level rules, tested without a database (pure parsing functions)."""

import pytest

from app.ingestion.service import ImportFileError, _decode, _parse_rows, row_hash
from app.models.enums import Source

BANK_HEADER = "external_id,occurred_at,currency,amount,description\n"
BANK_ROW = "B1,2026-03-03T09:00:00+01:00,NGN,100.00,credit\n"


def parse(text: str, source: Source = Source.BANK):
    return _parse_rows(text, source)


def test_valid_file_parses() -> None:
    rows, errors, total = parse(BANK_HEADER + BANK_ROW)
    assert (len(rows), errors, total) == (1, [], 1)
    assert rows[0].values["amount_minor"] == 10_000
    assert rows[0].line == 2  # header is line 1


def test_excel_bom_is_tolerated() -> None:
    text = _decode(("﻿" + BANK_HEADER + BANK_ROW).encode("utf-8"))
    rows, errors, _ = parse(text)
    assert len(rows) == 1 and errors == []


def test_non_utf8_is_refused() -> None:
    latin1 = (BANK_HEADER + "B1,2026-03-03T09:00:00Z,NGN,1.00,caf\xe9\n").encode("latin-1")
    with pytest.raises(ImportFileError, match="not valid UTF-8"):
        _decode(latin1)


@pytest.mark.parametrize("content", [b"", b"   \n\n"])
def test_empty_file_is_refused(content: bytes) -> None:
    with pytest.raises(ImportFileError, match="empty"):
        _decode(content)


def test_missing_required_column_refuses_whole_file() -> None:
    with pytest.raises(ImportFileError) as exc_info:
        parse("external_id,occurred_at,currency,description\n" + "B1,2026-03-03T09:00:00Z,NGN,x\n")
    assert exc_info.value.status_code == 422
    assert exc_info.value.details["missing_columns"] == ["amount"]


def test_header_is_case_and_whitespace_insensitive_and_order_free() -> None:
    header = " Amount , EXTERNAL_ID,description,currency,occurred_at\n"
    rows, errors, _ = parse(header + "100.00,B1,x,NGN,2026-03-03T09:00:00Z\n")
    assert errors == [] and rows[0].values["external_id"] == "B1"


def test_duplicate_header_column_is_refused() -> None:
    with pytest.raises(ImportFileError, match="duplicate"):
        parse("external_id,occurred_at,currency,amount,amount,description\n")


def test_bad_rows_are_reported_with_line_numbers_and_good_rows_kept() -> None:
    text = (
        BANK_HEADER
        + BANK_ROW  # line 2: fine
        + "B2,2026-03-03T09:00:00,NGN,1.00,naive\n"  # line 3: naive timestamp
        + "B3,2026-03-03T09:00:00Z,NGN,1.001,x\n"  # line 4: 3 decimals
        + "B4,2026-03-03T09:00:00Z,NGN,5.00\n"  # line 5: too few values
        + "B5,2026-03-03T09:00:00Z,NGN,5.00,x,extra\n"  # line 6: too many values
        + "B6,2026-03-03T09:00:00Z,NGN,6.00,ok\n"  # line 7: fine
    )
    rows, errors, total = parse(text)
    assert total == 6
    assert [r.values["external_id"] for r in rows] == ["B1", "B6"]
    assert [e["line"] for e in errors] == [3, 4, 5, 6]
    assert errors[0]["errors"][0]["field"] == "occurred_at"
    assert errors[2]["errors"][0]["message"] == "too few values"
    assert errors[3]["errors"][0]["message"] == "too many values"


def test_line_numbers_account_for_quoted_multiline_fields() -> None:
    text = BANK_HEADER + 'B1,2026-03-03T09:00:00Z,NGN,1.00,"two\nlines"\n' + "B2,bad,NGN,1.00,x\n"
    _, errors, _ = parse(text)
    assert errors[0]["line"] == 4  # B2 starts on physical line 4


def test_blank_lines_are_skipped() -> None:
    rows, errors, total = parse(BANK_HEADER + "\n" + BANK_ROW + "\n")
    assert (len(rows), errors, total) == (1, [], 1)


def test_unterminated_quote_refuses_file() -> None:
    # Without strict mode the reader would swallow everything after the stray quote
    # into one field; we'd rather refuse the file than import a mangled row.
    with pytest.raises(ImportFileError, match="malformed CSV"):
        parse(BANK_HEADER + BANK_ROW + 'B2,2026-03-03T09:00:00Z,NGN,1.00,"oops\nB3,x\n')


def test_row_hash_uses_normalised_values() -> None:
    a = parse(BANK_HEADER + "B1,2026-03-03T09:00:00+01:00,ngn,100,x\n")[0][0]
    b = parse(BANK_HEADER + "B1,2026-03-03T08:00:00Z,NGN,100.00,x\n")[0][0]
    assert a.row_hash == b.row_hash  # same facts, different spelling


def test_row_hash_changes_when_a_value_changes() -> None:
    assert row_hash({"a": 1}) != row_hash({"a": 2})
