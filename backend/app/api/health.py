from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health(db: Session = Depends(get_db)) -> JSONResponse:
    # A plain "def" endpoint: FastAPI runs it in a thread pool, so the blocking
    # database call doesn't freeze the event loop for other requests.
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        # 503 (not 500) tells load balancers / orchestrators "not ready, try later".
        return JSONResponse(status_code=503, content={"status": "error", "database": "unreachable"})
    return JSONResponse(content={"status": "ok", "database": "ok"})
