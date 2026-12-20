"""Database-backed market snapshots and scheduled job status helpers."""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..database.base import utc_now
from ..database.session import get_db_init_error
from ..models import MarketSnapshot, SystemJobStatus

SNAPSHOT_OVERVIEW = "market_overview"
SNAPSHOT_QUOTES = "batch_quotes"
SNAPSHOT_STOCKS = "stocks_catalog"
SNAPSHOT_SECTOR_RETURNS_LIVE = "sector_returns_live"
SNAPSHOT_SCREENER_RAW = "screener_tf_raw"

JOB_LIVE_PRICE = "live_price_update"
JOB_DAILY_UPDATE = "daily_update"
JOB_DB_KEEPALIVE = "db_keepalive"
JOB_INTRADAY_COLLECT = "intraday_collect"

_MEMORY_LOCK = threading.RLock()
_MEMORY_SNAPSHOTS: dict[str, dict[str, Any]] = {}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def save_market_snapshot(
    db: Session,
    key: str,
    payload: dict[str, Any],
    *,
    as_of: str | None = None,
    source: str = "PSX_LENS",
    record_price_job: bool = False,
) -> None:
    """Persist last known real market payload in memory and database."""
    clean_payload = dict(payload)
    resolved_as_of = as_of or (clean_payload.get("last_updated") if isinstance(clean_payload.get("last_updated"), str) else None)
    serialized = json.dumps(clean_payload, separators=(",", ":"), allow_nan=False)

    with _MEMORY_LOCK:
        _MEMORY_SNAPSHOTS[key] = clean_payload

    if get_db_init_error() is not None:
        return

    try:
        row = db.scalar(select(MarketSnapshot).where(MarketSnapshot.snapshot_key == key))
        if row is None:
            row = MarketSnapshot(
                snapshot_key=key,
                payload_json=serialized,
                as_of=resolved_as_of,
                source=source,
                updated_at=utc_now(),
            )
            db.add(row)
        else:
            row.payload_json = serialized
            row.as_of = resolved_as_of or row.as_of
            row.source = source
            row.updated_at = utc_now()
        if record_price_job:
            _upsert_job_status(
                db,
                JOB_LIVE_PRICE,
                status="ok",
                success=True,
                as_of=resolved_as_of,
                detail="Live/latest real quotes fetched and cached",
            )
        db.commit()
    except Exception:
        db.rollback()


def load_market_snapshot(db: Session, key: str) -> dict[str, Any] | None:
    """Load last saved real market payload from DB, falling back to warm memory."""
    if get_db_init_error() is None:
        try:
            row = db.scalar(select(MarketSnapshot).where(MarketSnapshot.snapshot_key == key))
            if row is not None and row.payload_json:
                parsed = json.loads(row.payload_json)
                if isinstance(parsed, dict):
                    with _MEMORY_LOCK:
                        _MEMORY_SNAPSHOTS[key] = parsed
                    return dict(parsed)
        except Exception:
            pass

    with _MEMORY_LOCK:
        cached = _MEMORY_SNAPSHOTS.get(key)
        return dict(cached) if isinstance(cached, dict) else None


def mark_unavailable_fallback(
    snapshot: dict[str, Any],
    *,
    reason: str | None = None,
) -> dict[str, Any]:
    """Tag a real saved snapshot cleanly so the UI shows last real prices + unavailable notice."""
    out = dict(snapshot)
    out["freshness_status"] = "UNAVAILABLE"
    out["data_status"] = "DATA UNAVAILABLE"
    out["cache_status"] = "DB_FALLBACK"
    out["data_source_unavailable"] = True
    if reason:
        out["fallback_reason"] = reason[:240]
    return out


def _upsert_job_status(
    db: Session,
    job_key: str,
    *,
    status: str,
    success: bool,
    as_of: str | None = None,
    detail: str | None = None,
) -> None:
    now_iso = utc_now_iso()
    row = db.scalar(select(SystemJobStatus).where(SystemJobStatus.job_key == job_key))
    if row is None:
        row = SystemJobStatus(
            job_key=job_key,
            status=status,
            last_run_at=now_iso,
            last_success_at=now_iso if success else None,
            as_of=as_of,
            detail=detail[:500] if detail else None,
            updated_at=utc_now(),
        )
        db.add(row)
    else:
        row.status = status
        row.last_run_at = now_iso
        if success:
            row.last_success_at = now_iso
        if as_of:
            row.as_of = as_of
        if detail:
            row.detail = detail[:500]
        row.updated_at = utc_now()


def record_job_status(
    db: Session,
    job_key: str,
    *,
    status: str,
    success: bool = True,
    as_of: str | None = None,
    detail: str | None = None,
) -> None:
    """Safely record status & timestamps for live price refresh, daily cron, or DB keepalive."""
    if get_db_init_error() is not None:
        return
    try:
        _upsert_job_status(
            db,
            job_key,
            status=status,
            success=success,
            as_of=as_of,
            detail=detail,
        )
        db.commit()
    except Exception:
        db.rollback()


def get_job_statuses(db: Session) -> dict[str, dict[str, Any]]:
    """Return latest recorded status metadata keyed by job_key."""
    if get_db_init_error() is not None:
        return {}
    try:
        rows = db.scalars(select(SystemJobStatus)).all()
        return {
            row.job_key: {
                "status": row.status,
                "last_success_at": row.last_success_at,
                "last_run_at": row.last_run_at,
                "as_of": row.as_of,
                "detail": row.detail,
            }
            for row in rows
        }
    except Exception:
        return {}
