"""CSV import: validation, two-level idempotency, one transaction per file.

Flow for one uploaded file:
  1. File level:  SHA-256 of the bytes. Seen before for this source -> return the
                  original batch untouched (a no-op).
  2. Decode + header check. A missing required column refuses the whole file (422).
  3. Row level:   validate each row; bad rows are collected with line numbers.
  4. Insert valid rows with ON CONFLICT (external_id) DO NOTHING. For rows that
                  already existed, compare hashes: identical -> duplicate (skipped),
                  different -> conflict (rejected; the original is kept and surfaced).
  5. Commit once. Either the whole file's outcome is saved, or nothing is.
"""

import csv
import hashlib
import io
import json
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.ingestion.schemas import ROW_MODELS, SourceRow, required_columns, to_record_values
from app.models import SOURCE_MODELS, ImportBatch
from app.models.enums import Source


class ImportFileError(Exception):
    """The file as a whole is unacceptable (encoding, header, size). Nothing is stored."""

    def __init__(self, message: str, *, status_code: int = 422, details: dict | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.details = details or {}


@dataclass(frozen=True)
class ImportOutcome:
    batch: ImportBatch
    replayed: bool  # True when this exact file was already imported for this source


@dataclass(frozen=True)
class _ParsedRow:
    line: int
    raw: dict[str, str]
    values: dict
    row_hash: str


INSERT_CHUNK_SIZE = 1000


def _chunks(items: list, size: int):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def row_hash(values: dict) -> str:
    # Hash the *normalised* values, not the raw text: "1500" and "1500.00" are the same
    # amount, and a timestamp in +01:00 equals the same instant written in Z.
    canonical = json.dumps(values, sort_keys=True, default=str, separators=(",", ":"))
    return sha256_hex(canonical.encode("utf-8"))


def _decode(content: bytes) -> str:
    if not content.strip():
        raise ImportFileError("file is empty")
    try:
        # utf-8-sig strips the byte-order mark Excel adds to "CSV UTF-8" exports; without
        # this the first header would be "﻿external_id" and fail header validation.
        return content.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportFileError(
            f"file is not valid UTF-8 (byte {exc.start}); re-save it as 'CSV UTF-8'"
        ) from exc


def _read_header(reader: csv.DictReader, source: Source) -> list[str]:
    try:
        raw_header = reader.fieldnames
    except csv.Error as exc:
        raise ImportFileError(f"could not parse CSV header: {exc}") from exc
    if not raw_header:
        raise ImportFileError("file has no header row")
    header = [h.strip().lower() for h in raw_header]
    duplicates = sorted({h for h in header if header.count(h) > 1})
    if duplicates:
        raise ImportFileError("duplicate columns in header", details={"duplicates": duplicates})
    missing = sorted(required_columns(source) - set(header))
    if missing:
        raise ImportFileError(
            f"missing required columns for {source.value}: {', '.join(missing)}",
            details={"missing_columns": missing, "found_columns": header},
        )
    reader.fieldnames = header  # use the normalised names for row dicts
    return header


def _parse_rows(text: str, source: Source) -> tuple[list[_ParsedRow], list[dict], int]:
    """Return (valid rows, row errors, total data rows)."""
    # strict=True: a malformed quote raises instead of being silently "repaired",
    # which could otherwise swallow the rest of the file into one field.
    reader = csv.DictReader(io.StringIO(text, newline=""), strict=True)
    _read_header(reader, source)
    model = ROW_MODELS[source]

    parsed: list[_ParsedRow] = []
    errors: list[dict] = []
    total = 0
    try:
        for row in reader:
            total += 1
            line = reader.line_num  # physical line, so users can find it in a spreadsheet
            if None in row:  # DictReader puts surplus values under the key None
                errors.append(
                    {"line": line, "errors": [{"field": None, "message": "too many values"}]}
                )
                continue
            if any(v is None for v in row.values()):  # and pads missing values with None
                errors.append(
                    {"line": line, "errors": [{"field": None, "message": "too few values"}]}
                )
                continue
            try:
                validated: SourceRow = model.model_validate(row)
            except ValidationError as exc:
                errors.append({"line": line, "errors": _format_validation_errors(exc)})
                continue
            values = to_record_values(source, validated)
            parsed.append(_ParsedRow(line=line, raw=row, values=values, row_hash=row_hash(values)))
    except csv.Error as exc:
        # A structurally broken file (e.g. an unterminated quote) can't be trusted at all.
        raise ImportFileError(f"malformed CSV near line {reader.line_num}: {exc}") from exc
    return parsed, errors, total


def _format_validation_errors(exc: ValidationError) -> list[dict]:
    out = []
    for err in exc.errors():
        field = ".".join(str(p) for p in err["loc"]) or None
        message = err["msg"].removeprefix("Value error, ")
        out.append({"field": field, "message": message})
    return out


def _differences(existing, incoming: dict) -> dict:
    diffs = {}
    for key, new_value in incoming.items():
        old_value = getattr(existing, key)
        if old_value != new_value:
            diffs[key] = {"existing": _jsonable(old_value), "incoming": _jsonable(new_value)}
    return diffs


def _jsonable(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def find_batch(db: Session, source: Source, file_sha256: str) -> ImportBatch | None:
    return db.scalar(
        select(ImportBatch).where(
            ImportBatch.source == source.value, ImportBatch.file_sha256 == file_sha256
        )
    )


def import_file(db: Session, source: Source, filename: str, content: bytes) -> ImportOutcome:
    digest = sha256_hex(content)

    # Level 1: the exact same file was imported before -> return the original result.
    existing = find_batch(db, source, digest)
    if existing is not None:
        return ImportOutcome(batch=existing, replayed=True)

    text = _decode(content)
    rows, errors, total = _parse_rows(text, source)

    batch = ImportBatch(
        source=source.value,
        filename=filename[:255] or "upload.csv",
        file_sha256=digest,
        file_size=len(content),
        total_rows=total,
        error_rows=len(errors),
        errors=errors,
        conflicts=[],
    )
    db.add(batch)
    try:
        db.flush()  # get batch.id; also where a concurrent identical upload collides
    except IntegrityError:
        # Another request imported the same file between our check and our insert.
        # The unique constraint caught it; return that request's result instead.
        db.rollback()
        winner = find_batch(db, source, digest)
        if winner is None:
            raise
        return ImportOutcome(batch=winner, replayed=True)

    model = SOURCE_MODELS[source]
    conflicts: list[dict] = []
    duplicates = 0

    # Same external_id twice *within* this file: keep the first, classify the rest.
    first_by_id: dict[str, _ParsedRow] = {}
    unique_rows: list[_ParsedRow] = []
    for row in rows:
        first = first_by_id.get(row.values["external_id"])
        if first is None:
            first_by_id[row.values["external_id"]] = row
            unique_rows.append(row)
        elif first.row_hash == row.row_hash:
            duplicates += 1
        else:
            conflicts.append(
                {
                    "line": row.line,
                    "external_id": row.values["external_id"],
                    "existing_record_id": None,
                    "existing_line": first.line,
                    "reason": "same external_id appears earlier in this file with different values",
                }
            )

    inserted_ids: set[str] = set()
    # Chunked because Postgres allows at most 65,535 bind parameters per statement.
    for chunk in _chunks(unique_rows, INSERT_CHUNK_SIZE):
        stmt = (
            insert(model)
            .values(
                [
                    {
                        **r.values,
                        "import_batch_id": batch.id,
                        "line_number": r.line,
                        "row_hash": r.row_hash,
                        "raw": r.raw,
                    }
                    for r in chunk
                ]
            )
            # Level 2: the unique constraint on external_id decides, atomically, which
            # rows are new. Rows that already exist are left exactly as they were.
            .on_conflict_do_nothing(index_elements=["external_id"])
            .returning(model.external_id)
        )
        inserted_ids.update(db.scalars(stmt))

    skipped = [r for r in unique_rows if r.values["external_id"] not in inserted_ids]
    if skipped:
        existing_rows = {}
        for chunk in _chunks(skipped, INSERT_CHUNK_SIZE):
            ids = [r.values["external_id"] for r in chunk]
            existing_rows.update(
                {
                    rec.external_id: rec
                    for rec in db.scalars(select(model).where(model.external_id.in_(ids)))
                }
            )
        for row in skipped:
            original = existing_rows[row.values["external_id"]]
            if original.row_hash == row.row_hash:
                duplicates += 1
            else:
                conflicts.append(
                    {
                        "line": row.line,
                        "external_id": row.values["external_id"],
                        "existing_record_id": original.id,
                        "existing_batch_id": original.import_batch_id,
                        "differences": _differences(original, row.values),
                    }
                )

    batch.inserted_rows = len(inserted_ids)
    batch.duplicate_rows = duplicates
    batch.conflict_rows = len(conflicts)
    batch.conflicts = sorted(conflicts, key=lambda c: c["line"])
    db.commit()
    db.refresh(batch)
    return ImportOutcome(batch=batch, replayed=False)
