import json
import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database import get_db
from ..database.base import utc_now
from ..models.chart_drawing import ChartDrawingDocument
from .routes import _commit_with_log, _get_user, bearer
from fastapi.security import HTTPAuthorizationCredentials

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/chart/drawings")


class DrawingDocumentInput(BaseModel):
    drawings: list[dict[str, Any]] = Field(max_length=500)
    hidden: bool = False


def _iso(value):
    return value.isoformat() if value else None


@router.get("/{symbol}")
def get_chart_drawings(
    symbol: str,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    user = _get_user(db, credentials)
    normalized = symbol.strip().upper()
    row = db.scalar(
        select(ChartDrawingDocument).where(
            ChartDrawingDocument.user_id == user.id,
            ChartDrawingDocument.symbol == normalized,
        )
    )
    if row is None:
        return {"symbol": normalized, "drawings": [], "hidden": False, "updated_at": None}
    try:
        document = json.loads(row.document_json)
    except json.JSONDecodeError as error:
        raise HTTPException(status_code=500, detail="Saved chart drawings are invalid.") from error
    return {"symbol": normalized, **document, "updated_at": _iso(row.updated_at)}


@router.put("/{symbol}")
def save_chart_drawings(
    symbol: str,
    payload: DrawingDocumentInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    normalized = symbol.strip().upper()
    document_json = json.dumps(payload.model_dump(), separators=(",", ":"), allow_nan=False)
    if len(document_json) > 2_000_000:
        raise HTTPException(status_code=413, detail="Chart drawings exceed the 2 MB limit.")
    row = db.scalar(
        select(ChartDrawingDocument).where(
            ChartDrawingDocument.user_id == user.id,
            ChartDrawingDocument.symbol == normalized,
        )
    )
    if row is None:
        row = ChartDrawingDocument(
            user_id=user.id,
            symbol=normalized,
            document_json=document_json,
        )
        db.add(row)
    else:
        row.document_json = document_json
        row.updated_at = utc_now()
    _commit_with_log(db, f"save chart drawings for {normalized}", user.id)
    db.refresh(row)
    return {"symbol": normalized, "drawings": payload.drawings, "hidden": payload.hidden, "updated_at": _iso(row.updated_at)}
