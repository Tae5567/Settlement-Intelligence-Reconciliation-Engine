from datetime import datetime

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db import get_db
from app.ingestion.service import ImportFileError, import_file
from app.models import ImportBatch
from app.models.enums import Source

router = APIRouter(prefix="/imports", tags=["imports"])


class ImportBatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    filename: str
    file_sha256: str
    file_size: int
    total_rows: int
    inserted_rows: int
    duplicate_rows: int
    conflict_rows: int
    error_rows: int
    errors: list[dict]
    conflicts: list[dict]
    created_at: datetime


class ImportResultOut(ImportBatchOut):
    # True when this exact file had already been imported: nothing was written and the
    # original batch is returned. Clients can retry uploads safely.
    replayed: bool


@router.post("/{source}", response_model=ImportResultOut, status_code=status.HTTP_201_CREATED)
def upload(
    source: Source,
    response: Response,
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
) -> ImportResultOut:
    limit = get_settings().max_upload_bytes
    # Read at most limit+1 bytes: enough to know the file is too big without
    # loading an arbitrarily large upload into memory.
    content = file.file.read(limit + 1)
    if len(content) > limit:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"file exceeds the {limit // (1024 * 1024)} MB limit",
        )
    try:
        outcome = import_file(db, source, file.filename or "upload.csv", content)
    except ImportFileError as exc:
        raise HTTPException(
            status_code=exc.status_code, detail={"message": exc.message, **exc.details}
        ) from exc
    if outcome.replayed:
        response.status_code = status.HTTP_200_OK
    batch_out = ImportBatchOut.model_validate(outcome.batch)
    return ImportResultOut(**batch_out.model_dump(), replayed=outcome.replayed)


@router.get("", response_model=list[ImportBatchOut])
def list_imports(
    source: Source | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
) -> list[ImportBatch]:
    stmt = select(ImportBatch).order_by(ImportBatch.id.desc()).limit(limit)
    if source is not None:
        stmt = stmt.where(ImportBatch.source == source.value)
    return list(db.scalars(stmt))


@router.get("/{batch_id}", response_model=ImportBatchOut)
def get_import(batch_id: int, db: Session = Depends(get_db)) -> ImportBatch:
    batch = db.get(ImportBatch, batch_id)
    if batch is None:
        raise HTTPException(status_code=404, detail="import batch not found")
    return batch
