from sqlalchemy.orm import Session

from app.datagen import generate, render
from app.ingestion.service import import_file
from app.models.enums import Source


def import_dataset(db: Session, seed: int = 42):
    """Import a generated day through the real import service; returns the dataset."""
    dataset = generate(seed=seed)
    files = render(dataset)
    for source in Source:
        outcome = import_file(db, source, f"{source.value}.csv", files[f"{source.value}.csv"])
        assert outcome.batch.error_rows == 0
    return dataset


def import_csv(db: Session, source: Source, text: str, name: str = "extra.csv"):
    return import_file(db, source, name, text.encode("utf-8")).batch
