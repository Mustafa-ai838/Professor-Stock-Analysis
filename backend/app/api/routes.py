import json
import logging
import math
import os
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Body, Depends, Header, HTTPException, Query, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload

from ..database import get_db
from ..database.base import utc_now
from ..database.session import (
    get_db_init_error,
    is_ephemeral_storage,
    sanitize_db_error,
    set_db_init_state,
    storage_backend_label,
)
from ..models import (
    DividendRecord,
    HistoricalPrice,
    IntradayTick,
    PortfolioHolding,
    PriceAlert,
    ScreenerSetting,
    Sector,
    SectorDailyClose,
    Stock,
    StockNote,
    User,
    UserPreference,
    WatchlistGroup,
    WatchlistGroupItem,
    WatchlistStock,
)
from ..models.chart_drawing import ChartDrawingDocument
from ..schemas import (
    AuthInput,
    FavoriteSectorInput,
    FavoriteStockInput,
    HoldingInput,
    PreferenceInput,
    PriceAlertCreate,
    PriceAlertUpdate,
    SectorReturnsSettingsInput,
    UserImportPayload,
    WatchlistGroupCreate,
    WatchlistGroupUpdate,
    WatchlistInput,
)
from ..services import (
    calculate_indicators,
    create_access_token,
    get_market_data_provider,
    hash_password,
    read_access_token,
    verify_password,
)
from ..services.intraday_collector import (
    _parse_iso_utc,
    build_intraday_candles,
    build_intraday_candles_with_meta,
    collect_once_if_due,
    is_intraday_symbol_enabled,
    record_ticks_from_quotes,
)
from ..services.cache import market_data_cache
from ..services.config import market_data_config
from ..services.market_state import (
    JOB_DAILY_UPDATE,
    JOB_DB_KEEPALIVE,
    JOB_INTRADAY_COLLECT,
    JOB_LIVE_PRICE,
    SNAPSHOT_OVERVIEW,
    SNAPSHOT_QUOTES,
    SNAPSHOT_SCREENER_RAW,
    SNAPSHOT_SECTOR_RETURNS_LIVE,
    SNAPSHOT_STOCKS,
    get_job_statuses,
    load_market_snapshot,
    mark_unavailable_fallback,
    record_job_status,
    save_market_snapshot,
    utc_now_iso,
)
from ..services.corporate_actions import adjust_bars_for_corporate_actions, filter_isolated_typo_outliers
from ..services.provider_errors import DataUnavailable, ProviderNotFound, ProviderUnavailable
from ..services.screener_enrichment import export_raw_tf_snapshot, get_timeframe_metrics_map, hydrate_tf_cache_from_snapshot
from ..services.eod_history import (
    get_db_history_last_date,
    is_weekend_date,
    load_readonly_kse100_bars,
    load_readonly_stock_baseline_bars,
    normalize_ohlc_values,
    reconcile_symbol_history_gap,
    run_eod_catchup,
    source_rank,
)
from ..services.sector_mapping import gics_sector_for, matches_sector_filter
from ..services.sector_returns import _extract_bundle_overlay, get_sector_returns_payload
from ..services.user_settings import (
    CURRENT_SETTINGS_VERSION,
    DEFAULT_APP_SETTINGS,
    DEFAULT_SECTOR_RETURNS_SETTINGS,
    build_migrated_preference_payload,
    ensure_schema_columns,
    get_or_create_preference,
    get_or_create_screener_setting,
    migrate_fill_missing,
    normalize_string_list,
    normalize_symbol_list,
    safe_json_loads,
)

router = APIRouter(prefix="/api")
logger = logging.getLogger(__name__)
bearer = HTTPBearer(auto_error=False)


def _commit_with_log(db: Session, action: str, user_id: int) -> None:
    try:
        db.commit()
    except Exception as error:
        db.rollback()
        logger.exception("Database save failed during %s (user_id=%s): %s", action, user_id, type(error).__name__)
        raise HTTPException(
            status_code=500,
            detail=f"Database save failed ({action}): {type(error).__name__}.",
        ) from error
DEMO_USER_ID = 1
DEMO_USER_EMAIL = "guest@demo.invalid"
provider = get_market_data_provider()
_KAGGLE_SYMBOLS_CACHE: set[str] | None = None


def _mark_runtime_db_unavailable(error: Exception) -> None:
    set_db_init_state(False, f"{type(error).__name__}: {sanitize_db_error(str(error))}")


def _load_readonly_equity_daily_bars(
    normalized_symbol: str,
) -> tuple[dict[str, dict[str, Any]], int, int, str | None, str | None]:
    """Assemble genuine non-DB equity daily OHLCV bars from bundled archives + live PSX Lens."""
    daily_by_date, weekend_filtered, omitted_bars = load_readonly_stock_baseline_bars(normalized_symbol)
    live_quote_ts: str | None = None
    live_quote_freshness: str | None = None
    upstream_not_found = False

    if _uses_psx_lens():
        try:
            upstream = provider.history(normalized_symbol, "5Y")
        except ProviderNotFound:
            upstream = None
            upstream_not_found = True
        except (DataUnavailable, ProviderUnavailable):
            upstream = None
        if isinstance(upstream, dict):
            live_quote_ts = upstream.get("last_updated")
            live_quote_freshness = upstream.get("freshness_status")
            prio = source_rank("PSX_LENS")
            for pt in upstream.get("items") or []:
                if not isinstance(pt, dict):
                    continue
                dt_str = str(pt.get("timestamp") or "")[:10]
                try:
                    if not dt_str or is_weekend_date(dt_str):
                        continue
                except ValueError:
                    continue
                norm = normalize_ohlc_values(
                    pt.get("open"), pt.get("high"), pt.get("low"), pt.get("close"), pt.get("volume") or 0
                )
                if norm is None:
                    continue
                op, hi, lo, cl, vol, was_norm = norm
                daily_by_date[dt_str] = {
                    "timestamp": dt_str,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "volume": vol,
                    "_priority": prio,
                    "_rank": (prio, 1 if hi > lo else 0, 1 if vol > 0 else 0, 0),
                    "_normalized": was_norm,
                    "_source": "PSX_LENS",
                }

    if not daily_by_date and upstream_not_found:
        raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")
    if not daily_by_date:
        # Verify whether the symbol is unknown in live catalog when archives had zero bars
        if _uses_psx_lens():
            try:
                provider.stock_detail(normalized_symbol)
            except ProviderNotFound as error:
                raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
            except (DataUnavailable, ProviderUnavailable):
                pass
        else:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")

    return daily_by_date, weekend_filtered, omitted_bars, live_quote_ts, live_quote_freshness


def _load_deduped_historical_daily_bars(
    db: Session, stock_id: int
) -> tuple[dict[str, dict[str, Any]], int, int, int]:
    """Load, normalize, and deduplicate daily HistoricalPrice rows by source priority."""
    try:
        rows = db.execute(
            select(
                HistoricalPrice.id,
                HistoricalPrice.timestamp,
                HistoricalPrice.open,
                HistoricalPrice.high,
                HistoricalPrice.low,
                HistoricalPrice.close,
                HistoricalPrice.volume,
                HistoricalPrice.flag,
                HistoricalPrice.source,
            )
            .where(HistoricalPrice.stock_id == stock_id)
            .order_by(HistoricalPrice.timestamp.asc(), HistoricalPrice.id.asc())
        ).all()
    except Exception:
        # Legacy PostgreSQL/SQLite schemas prior to flag/source ALTER TABLE migration
        db.rollback()
        raw_rows = db.execute(
            select(
                HistoricalPrice.id,
                HistoricalPrice.timestamp,
                HistoricalPrice.open,
                HistoricalPrice.high,
                HistoricalPrice.low,
                HistoricalPrice.close,
                HistoricalPrice.volume,
            )
            .where(HistoricalPrice.stock_id == stock_id)
            .order_by(HistoricalPrice.timestamp.asc(), HistoricalPrice.id.asc())
        ).all()
        rows = [(*r, 0, None) for r in raw_rows]

    daily_by_date: dict[str, dict[str, Any]] = {}
    duplicates_removed = 0
    weekend_filtered = 0
    omitted_bars = 0

    for pt_id, pt_ts, pt_open, pt_high, pt_low, pt_close, pt_volume, pt_flag, pt_source in rows:
        dt_str = pt_ts.strftime("%Y-%m-%d") if hasattr(pt_ts, "strftime") else str(pt_ts)[:10]
        try:
            if is_weekend_date(dt_str):
                weekend_filtered += 1
                continue
        except ValueError:
            omitted_bars += 1
            continue
        norm = normalize_ohlc_values(pt_open, pt_high, pt_low, pt_close, pt_volume)
        if norm is None:
            omitted_bars += 1
            continue
        op, hi, lo, cl, vol, was_norm = norm
        rank = (
            source_rank(pt_source),
            1 if (hi > lo and vol > 0) else 0,
            1 if vol > 0 else 0,
            1 if (pt_flag or 0) == 0 else 0,
            1 if (pt_open is not None and pt_open > 0) else 0,
            int(pt_id or 0),
        )
        existing = daily_by_date.get(dt_str)
        if existing is not None:
            duplicates_removed += 1
            if rank <= existing["_rank"]:
                continue
        daily_by_date[dt_str] = {
            "timestamp": dt_str,
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": vol,
            "_priority": rank[0],
            "_rank": rank,
            "_normalized": was_norm,
            "_source": pt_source or "unknown",
        }
    return daily_by_date, duplicates_removed, weekend_filtered, omitted_bars


def _get_kaggle_symbols() -> set[str]:
    global _KAGGLE_SYMBOLS_CACHE
    if _KAGGLE_SYMBOLS_CACHE is not None:
        return _KAGGLE_SYMBOLS_CACHE
    import gzip
    import sqlite3
    import tempfile
    from pathlib import Path

    syms: set[str] = set()
    seed_gz = Path(__file__).resolve().parents[2] / "kaggle_seed.db.gz"
    if seed_gz.is_file():
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(suffix=".db", delete=False) as tf:
                tmp_path = Path(tf.name)
            with gzip.open(seed_gz, "rb") as fi, tmp_path.open("wb") as fo:
                fo.write(fi.read())
            conn = sqlite3.connect(str(tmp_path))
            try:
                syms = {str(r[0]).upper() for r in conn.execute("SELECT DISTINCT symbol FROM stocks").fetchall() if r[0]}
            finally:
                conn.close()
        except Exception:
            syms = set()
        finally:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
    _KAGGLE_SYMBOLS_CACHE = syms
    return syms


RANGE_DAYS = {
    "5M": 3,
    "15M": 6,
    "1H": 15,
    "4H": 45,
    "1D": 2,
    "1W": 5,
    "1M": 21,
    "3M": 63,
    "6M": 126,
    "1Y": 252,
    "5Y": 1260,
    "ALL": 100000,
}
SECTOR_LOOKBACKS = {"1D": 1, "1W": 5, "1M": 21, "3M": 63, "6M": 126, "1Y": 252}


def _stock_dict(stock: Stock) -> dict:
    change = round(stock.price * (stock.change_pct / 100), 2) if stock.change_pct else 0.0
    return {
        "symbol": stock.symbol,
        "name": stock.name,
        "sector": stock.sector.name,
        "price": stock.price,
        "change": change,
        "change_pct": stock.change_pct,
        "volume": stock.volume,
        "market_cap": stock.market_cap,
        "dividend_yield": stock.dividend_yield,
        "updated_at": _utc_iso(stock.updated_at),
        "data_source": provider.source,
    }


def _utc_iso(value: datetime | None) -> str:
    if value is None:
        value = utc_now()
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _latest_updated(stocks: list[Stock]) -> str | None:
    return _utc_iso(max(stock.updated_at for stock in stocks)) if stocks else None


def _cached_response(key: str, category: str, loader):
    try:
        result = market_data_cache.get_or_load(key, category, loader)
    except DataUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    response = result.value
    if not isinstance(response, dict):
        raise RuntimeError(f"Cached market response for {key} must be an object.")
    upstream_cache_status = response.get("cache_status")
    response["cache_status"] = (
        "STALE"
        if result.cache_status == "STALE" or upstream_cache_status == "STALE"
        else result.cache_status
    )
    if response["cache_status"] == "STALE":
        response["freshness_status"] = "STALE"
    elif "freshness_status" not in response:
        response["freshness_status"] = result.freshness_status
    if result.last_updated is not None:
        response["last_updated"] = result.last_updated
    return response


def _uses_psx_lens() -> bool:
    return provider.source == "PSX_LENS"


def _persist_provider_stock(db: Session, stock_data: dict) -> Stock:
    sector_name = stock_data["sector"]
    sector = db.scalar(select(Sector).where(Sector.name == sector_name))
    if sector is None:
        sector = Sector(name=sector_name)
        db.add(sector)
        db.flush()
    stock = db.scalar(select(Stock).where(Stock.symbol == stock_data["symbol"]))
    if stock is None:
        stock = Stock(
            symbol=stock_data["symbol"],
            name=stock_data["name"],
            sector=sector,
            price=stock_data["price"],
            change_pct=stock_data["change_pct"],
            volume=stock_data.get("volume") or 0,
            market_cap=stock_data.get("market_cap") or 0,
            dividend_yield=stock_data.get("dividend_yield") or 0,
            updated_at=utc_now(),
        )
        db.add(stock)
    else:
        stock.name = stock_data["name"]
        stock.sector = sector
        stock.price = stock_data["price"]
        stock.change_pct = stock_data["change_pct"]
        stock.volume = stock_data.get("volume") or 0
        stock.market_cap = stock_data.get("market_cap") or 0
        stock.dividend_yield = stock_data.get("dividend_yield") or 0
        stock.updated_at = utc_now()
    db.flush()
    return stock


def _get_user(db: Session, credentials: HTTPAuthorizationCredentials | None) -> User:
    if credentials is None:
        user = db.get(User, DEMO_USER_ID)
    else:
        user_id = read_access_token(credentials.credentials)
        if user_id is None:
            raise HTTPException(status_code=401, detail="Invalid or expired access token.")
        user = db.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="Account no longer exists.")
    if user is None:
        raise HTTPException(status_code=503, detail="Market database has not been initialized.")
    return user


def _rsi(closes: list[float]) -> float | None:
    return calculate_indicators(closes)["latest_rsi"]


def _no_store(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"


@router.api_route("/health", methods=["GET", "HEAD"])
def health(response: Response, db: Session = Depends(get_db)):
    _no_store(response)
    init_err = get_db_init_error()
    db_ok = init_err is None
    db_error: str | None = init_err
    if db_ok:
        try:
            db.execute(select(1))
        except Exception as error:
            db_ok = False
            db_error = f"{type(error).__name__}: {sanitize_db_error(str(error))}"

    market_hours = market_data_config.market_hours_dict()
    job_statuses = get_job_statuses(db) if db_ok else {}
    last_daily = job_statuses.get(JOB_DAILY_UPDATE, {})
    last_price = job_statuses.get(JOB_LIVE_PRICE, {})
    last_keepalive = job_statuses.get(JOB_DB_KEEPALIVE, {})
    last_intraday = job_statuses.get(JOB_INTRADAY_COLLECT, {})
    history_last_date = get_db_history_last_date(db) if db_ok else None
    last_success_time = last_daily.get("last_success_at")
    last_daily_status = last_daily.get("status")
    last_daily_error = last_daily.get("detail") if last_daily_status in {"error", "degraded"} else None

    if not db_ok:
        return JSONResponse(
            status_code=503,
            content={
                "status": "error",
                "site": {"status": "ok"},
                "database": {"status": "error", "detail": db_error, "backend": storage_backend_label(), "persistent": not is_ephemeral_storage()},
                "data_source_health": {"status": "unknown", "source": provider.source},
                "data_source": provider.source,
                "market_hours": market_hours,
                "storage_backend": storage_backend_label(),
                "storage_persistent": not is_ephemeral_storage(),
            },
        )

    if _uses_psx_lens():
        try:
            status = provider.health_status()
            data_ok = status.get("data_status") != "DATA UNAVAILABLE"
            payload = {
                "status": "ok" if data_ok else "degraded",
                "site": {"status": "ok"},
                "database": {"status": "ok", "backend": storage_backend_label(), "persistent": not is_ephemeral_storage()},
                "data_source_health": {
                    "status": "ok" if data_ok else "unavailable",
                    "source": provider.source,
                    "detail": status.get("data_status"),
                },
                "data_source_unavailable": not data_ok,
                "data_source": provider.source,
                "market_data_status": status["data_status"],
                "market_status": status["market_status"],
                "market_is_open": bool(status.get("market_is_open")),
                "market_hours": market_hours,
                "last_updated": status["last_updated"],
                "checked_at": status.get("checked_at"),
                "last_price_update": last_price.get("last_success_at") or status["last_updated"],
                "last_daily_update": last_daily.get("last_success_at") or last_daily.get("as_of"),
                "last_daily_as_of": last_daily.get("as_of"),
                "last_success_time": last_success_time,
                "history_last_date": history_last_date,
                "last_daily_status": last_daily_status,
                "last_daily_error": last_daily_error,
                "last_db_keepalive": last_keepalive.get("last_success_at"),
                "last_intraday_collect": last_intraday.get("last_success_at") or last_intraday.get("last_run_at"),
                "last_intraday_status": last_intraday.get("status"),
                "last_intraday_detail": last_intraday.get("detail"),
                "frontend_poll_interval_seconds": market_data_config.frontend_poll_interval,
                "storage_backend": storage_backend_label(),
                "storage_persistent": not is_ephemeral_storage(),
            }
            return payload
        except (DataUnavailable, ProviderUnavailable, Exception) as error:
            is_open = market_data_config.is_market_open_now()
            saved_overview = load_market_snapshot(db, SNAPSHOT_OVERVIEW)
            saved_quotes = load_market_snapshot(db, SNAPSHOT_QUOTES)
            fallback_updated = (
                (saved_quotes or {}).get("last_updated")
                or (saved_overview or {}).get("last_updated")
                or last_price.get("as_of")
            )
            return {
                "status": "degraded",
                "site": {"status": "ok"},
                "database": {"status": "ok", "backend": storage_backend_label(), "persistent": not is_ephemeral_storage()},
                "data_source_health": {
                    "status": "unavailable",
                    "source": provider.source,
                    "detail": str(error)[:240],
                },
                "data_source_unavailable": True,
                "data_source": provider.source,
                "market_data_status": "DATA UNAVAILABLE",
                "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
                "market_is_open": is_open,
                "market_hours": market_hours,
                "last_updated": fallback_updated,
                "checked_at": utc_now_iso(),
                "last_price_update": last_price.get("last_success_at") or fallback_updated,
                "last_daily_update": last_daily.get("last_success_at") or last_daily.get("as_of"),
                "last_daily_as_of": last_daily.get("as_of"),
                "last_success_time": last_success_time,
                "history_last_date": history_last_date,
                "last_daily_status": last_daily_status,
                "last_daily_error": last_daily_error,
                "last_db_keepalive": last_keepalive.get("last_success_at"),
                "last_intraday_collect": last_intraday.get("last_success_at") or last_intraday.get("last_run_at"),
                "last_intraday_status": last_intraday.get("status"),
                "last_intraday_detail": last_intraday.get("detail"),
                "frontend_poll_interval_seconds": market_data_config.frontend_poll_interval,
                "storage_backend": storage_backend_label(),
                "storage_persistent": not is_ephemeral_storage(),
            }

    latest_update = db.scalar(select(func.max(Stock.updated_at)))
    is_open = market_data_config.is_market_open_now()
    last_updated_iso = _utc_iso(latest_update) if latest_update is not None else None
    return {
        "status": "ok",
        "site": {"status": "ok"},
        "database": {"status": "ok", "backend": storage_backend_label(), "persistent": not is_ephemeral_storage()},
        "data_source_health": {"status": "ok", "source": provider.source},
        "data_source_unavailable": False,
        "data_source": provider.source,
        "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
        "market_is_open": is_open,
        "market_hours": market_hours,
        "last_updated": last_updated_iso,
        "last_price_update": last_price.get("last_success_at") or last_updated_iso,
        "last_daily_update": last_daily.get("last_success_at") or last_updated_iso,
        "last_daily_as_of": last_daily.get("as_of"),
        "last_success_time": last_success_time,
        "history_last_date": history_last_date,
        "last_daily_status": last_daily_status,
        "last_daily_error": last_daily_error,
        "last_db_keepalive": last_keepalive.get("last_success_at"),
        "last_intraday_collect": last_intraday.get("last_success_at") or last_intraday.get("last_run_at"),
        "last_intraday_status": last_intraday.get("status"),
        "last_intraday_detail": last_intraday.get("detail"),
        "frontend_poll_interval_seconds": market_data_config.frontend_poll_interval,
        "storage_backend": storage_backend_label(),
        "storage_persistent": not is_ephemeral_storage(),
    }


@router.get("/config/chart")
def chart_config(response: Response):
    _no_store(response)
    return {
        "default_symbol": market_data_config.default_chart_symbol,
        "default_name": "KSE-100 Index",
        "settings_version": CURRENT_SETTINGS_VERSION,
    }


def _require_persistent_account_db() -> None:
    if is_ephemeral_storage():
        raise HTTPException(
            status_code=503,
            detail="User accounts require a permanent shared PostgreSQL database. Configure DATABASE_URL; hosted SQLite storage is temporary and disabled for accounts.",
        )


@router.post("/auth/register", status_code=201)
def register(payload: AuthInput, db: Session = Depends(get_db)):
    _require_persistent_account_db()
    if db.scalar(select(User).where(User.email == payload.email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists.")
    user = User(email=payload.email, password_hash=hash_password(payload.password))
    db.add(user)
    db.flush()
    get_or_create_preference(db, user.id)
    get_or_create_screener_setting(db, user.id)
    db.commit()
    db.refresh(user)
    return {
        "access_token": create_access_token(user.id),
        "token_type": "bearer",
        "user": {"id": user.id, "email": user.email},
        "storage_backend": storage_backend_label(),
        "storage_persistent": not is_ephemeral_storage(),
    }


@router.post("/auth/login")
def login(payload: AuthInput, db: Session = Depends(get_db)):
    _require_persistent_account_db()
    user = db.scalar(select(User).where(User.email == payload.email))
    if user is None or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password.")
    return {
        "access_token": create_access_token(user.id),
        "token_type": "bearer",
        "user": {"id": user.id, "email": user.email},
        "storage_backend": storage_backend_label(),
        "storage_persistent": not is_ephemeral_storage(),
    }


@router.get("/auth/me")
def current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    return {
        "id": user.id,
        "email": user.email,
        "is_demo": user.id == DEMO_USER_ID,
        "authenticated": user.id != DEMO_USER_ID,
        "storage_backend": storage_backend_label(),
        "storage_persistent": not is_ephemeral_storage(),
    }


def _fallback_stock_detail_from_snapshots(db: Session, normalized_symbol: str) -> dict | None:
    overview = load_market_snapshot(db, SNAPSHOT_OVERVIEW)
    quotes = load_market_snapshot(db, SNAPSHOT_QUOTES)
    last_updated = (quotes or {}).get("last_updated") or (overview or {}).get("last_updated")
    if normalized_symbol in {"KSE100", "KSE-100"} and isinstance(overview, dict):
        idx = overview.get("index")
        if isinstance(idx, dict) and idx.get("value"):
            return {
                "symbol": "KSE100",
                "name": idx.get("name") or "KSE-100 Index",
                "sector": "Market Index",
                "price": idx["value"],
                "change": idx.get("change"),
                "change_pct": idx.get("change_pct") or 0.0,
                "volume": overview.get("market_volume"),
                "market_cap": overview.get("market_cap"),
                "dividend_yield": None,
                "pe_ratio": None,
                "high_52w": None,
                "low_52w": None,
                "open": idx["value"],
                "high": idx["value"],
                "low": idx["value"],
                "previous_close": None,
                "rsi": None,
                "sma20": None,
                "updated_at": last_updated,
                "data_source": provider.source,
                "freshness_status": "UNAVAILABLE",
                "data_source_unavailable": True,
                "cache_status": "DB_FALLBACK",
                "market_status": "MARKET OPEN" if market_data_config.is_market_open_now() else "MARKET CLOSED",
            }
    base_row: dict | None = None
    if isinstance(overview, dict):
        for item in overview.get("stocks", []):
            if isinstance(item, dict) and str(item.get("symbol", "")).upper() == normalized_symbol:
                base_row = dict(item)
                break
    if base_row is None and isinstance(quotes, dict):
        for item in quotes.get("items", []):
            if isinstance(item, dict) and str(item.get("symbol", "")).upper() == normalized_symbol:
                base_row = dict(item)
                break
    if base_row is None:
        return None
    base_row.setdefault("name", normalized_symbol)
    base_row.setdefault("sector", "Unknown")
    base_row.setdefault("open", base_row.get("price"))
    base_row.setdefault("high", base_row.get("price"))
    base_row.setdefault("low", base_row.get("price"))
    base_row.setdefault("previous_close", None)
    base_row.setdefault("rsi", None)
    base_row.setdefault("sma20", None)
    base_row.setdefault("updated_at", last_updated)
    base_row["data_source"] = provider.source
    base_row["freshness_status"] = "UNAVAILABLE"
    base_row["data_source_unavailable"] = True
    base_row["cache_status"] = "DB_FALLBACK"
    base_row["market_status"] = "MARKET OPEN" if market_data_config.is_market_open_now() else "MARKET CLOSED"
    return base_row


@router.get("/market/overview")
def market_overview(response: Response, db: Session = Depends(get_db)):
    _no_store(response)
    if _uses_psx_lens():
        try:
            payload = provider.market_overview()
            save_market_snapshot(
                db,
                SNAPSHOT_OVERVIEW,
                payload,
                as_of=payload.get("last_updated"),
                source=provider.source,
                record_price_job=True,
            )
            return payload
        except (DataUnavailable, ProviderUnavailable) as error:
            record_job_status(db, JOB_LIVE_PRICE, status="degraded", success=False, detail=str(error))
            fallback = load_market_snapshot(db, SNAPSHOT_OVERVIEW)
            if fallback is not None:
                return mark_unavailable_fallback(fallback, reason=str(error))
            raise HTTPException(status_code=503, detail=str(error)) from error

    def load_overview():
        stocks = db.scalars(select(Stock).options(joinedload(Stock.sector))).all()
        if not stocks:
            raise HTTPException(status_code=503, detail="Market data is not available.")
        changes = [stock.change_pct for stock in stocks]
        return {
            "index": {"name": "KSE-100 Index", "value": 168342.75, "change": 2458.32, "change_pct": 1.48},
            "market_volume": sum(stock.volume for stock in stocks),
            "market_cap": sum(stock.market_cap for stock in stocks),
            "total_trades": 125430,
            "advances": sum(value > 0 for value in changes),
            "declines": sum(value < 0 for value in changes),
            "stocks": [_stock_dict(stock) for stock in stocks],
            "gainers": [_stock_dict(stock) for stock in sorted(stocks, key=lambda item: item.change_pct, reverse=True)[:5]],
            "losers": [_stock_dict(stock) for stock in sorted(stocks, key=lambda item: item.change_pct)[:5]],
            "active": [_stock_dict(stock) for stock in sorted(stocks, key=lambda item: item.volume, reverse=True)[:5]],
            "sectors": _sectors(db, "1D")["items"],
            "data_source": provider.source,
            "last_updated": _latest_updated(stocks),
        }

    return _cached_response("quotes:market-overview", "quote", load_overview)


@router.get("/quotes")
def batch_quotes(
    response: Response,
    symbols: str = "",
    db: Session = Depends(get_db),
):
    _no_store(response)
    requested = [s.strip().upper() for s in symbols.split(",") if s.strip()]
    if _uses_psx_lens():
        try:
            payload = provider.batch_quotes(requested or None)
            if not requested:
                save_market_snapshot(
                    db,
                    SNAPSHOT_QUOTES,
                    payload,
                    as_of=payload.get("last_updated"),
                    source=provider.source,
                    record_price_job=True,
                )
            if market_data_config.is_market_open_now():
                live_items = [
                    item for item in payload.get("items", [])
                    if isinstance(item, dict) and item.get("freshness_status") == "LIVE"
                ]
                if live_items:
                    try:
                        source_dt = _parse_iso_utc(payload.get("last_updated"))
                        inserted_ticks = record_ticks_from_quotes(db, live_items, recorded_at=source_dt)
                        if inserted_ticks > 0:
                            record_job_status(
                                db,
                                JOB_INTRADAY_COLLECT,
                                status="ok",
                                success=True,
                                as_of=payload.get("last_updated"),
                                detail=f"Captured {inserted_ticks} PSX intraday ticks",
                            )
                    except Exception:
                        pass
            return payload
        except (DataUnavailable, ProviderUnavailable) as error:
            record_job_status(db, JOB_LIVE_PRICE, status="degraded", success=False, detail=str(error))
            fallback = load_market_snapshot(db, SNAPSHOT_QUOTES) or load_market_snapshot(db, SNAPSHOT_OVERVIEW)
            if fallback is not None:
                raw_items = fallback.get("items") if isinstance(fallback.get("items"), list) else fallback.get("stocks", [])
                by_sym = {
                    str(it.get("symbol", "")).upper(): {**it, "freshness_status": "UNAVAILABLE"}
                    for it in raw_items
                    if isinstance(it, dict) and it.get("symbol")
                }
                items = [by_sym[s] for s in requested if s in by_sym] if requested else list(by_sym.values())
                missing = [s for s in requested if s not in by_sym] if requested else []
                is_open = market_data_config.is_market_open_now()
                return {
                    "items": items,
                    "missing_symbols": missing,
                    "total_catalog": len(requested) if requested else len(items),
                    "data_source": provider.source,
                    "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
                    "market_is_open": is_open,
                    "last_updated": fallback.get("last_updated"),
                    "checked_at": utc_now_iso(),
                    "freshness_status": "UNAVAILABLE",
                    "data_source_unavailable": True,
                    "cache_status": "DB_FALLBACK",
                }
            raise HTTPException(status_code=503, detail=str(error)) from error

    statement = select(Stock).options(joinedload(Stock.sector)).order_by(Stock.symbol)
    if requested:
        statement = statement.where(Stock.symbol.in_(requested))
    rows = db.scalars(statement).all()
    by_symbol = {row.symbol.upper(): _stock_dict(row) for row in rows}
    ordered = [by_symbol[s] for s in requested if s in by_symbol] if requested else list(by_symbol.values())
    missing = [s for s in requested if s not in by_symbol] if requested else []
    is_open = market_data_config.is_market_open_now()
    last_updated = _latest_updated(rows)
    return {
        "items": ordered,
        "missing_symbols": missing,
        "data_source": provider.source,
        "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
        "market_is_open": is_open,
        "last_updated": last_updated,
        "freshness_status": "DEMO",
        "cache_status": "BYPASS",
    }


@router.get("/stocks")
def list_stocks(
    q: str = "",
    query: str = "",
    sector: str | None = None,
    limit: int = Query(default=1000, ge=1, le=2000),
    db: Session = Depends(get_db),
):
    search_term = (q or query).strip().casefold()
    if _uses_psx_lens():
        try:
            payload = provider.stocks(search_term, sector, limit)
            if not search_term and (not sector or sector == "All Sectors"):
                save_market_snapshot(
                    db,
                    SNAPSHOT_STOCKS,
                    payload,
                    as_of=payload.get("last_updated"),
                    source=provider.source,
                )
            return payload
        except (DataUnavailable, ProviderUnavailable) as error:
            fallback = load_market_snapshot(db, SNAPSHOT_STOCKS) or load_market_snapshot(db, SNAPSHOT_OVERVIEW)
            if fallback is not None:
                raw_items = fallback.get("items") if isinstance(fallback.get("items"), list) else fallback.get("stocks", [])
                filtered = [
                    {**item, "freshness_status": "UNAVAILABLE"}
                    for item in raw_items
                    if isinstance(item, dict)
                    and (not search_term or search_term in str(item.get("symbol", "")).casefold() or search_term in str(item.get("name", "")).casefold())
                    and (not sector or sector == "All Sectors" or sector.casefold() == str(item.get("sector", "")).casefold())
                ]
                return {
                    "items": filtered[:limit],
                    "data_source": provider.source,
                    "last_updated": fallback.get("last_updated"),
                    "freshness_status": "UNAVAILABLE",
                    "data_source_unavailable": True,
                    "cache_status": "DB_FALLBACK",
                }
            raise HTTPException(status_code=503, detail=str(error)) from error

    def load_stocks():
        statement = select(Stock).options(joinedload(Stock.sector)).order_by(Stock.symbol)
        if search_term:
            term = f"%{search_term}%"
            statement = statement.where(Stock.symbol.ilike(term) | Stock.name.ilike(term))
        if sector and sector != "All Sectors":
            statement = statement.join(Stock.sector).where(Sector.name == sector)
        items = db.scalars(statement.limit(limit)).all()
        return {
            "items": [_stock_dict(stock) for stock in items],
            "data_source": provider.source,
            "last_updated": _latest_updated(items),
        }

    return _cached_response(f"quotes:stocks:{search_term}:{sector}:{limit}", "quote", load_stocks)


@router.get("/stocks/{symbol}")
def stock_detail(symbol: str, response: Response, db: Session = Depends(get_db)):
    _no_store(response)
    normalized_symbol = symbol.upper()
    if _uses_psx_lens():
        try:
            return provider.stock_detail(normalized_symbol)
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
        except (DataUnavailable, ProviderUnavailable) as error:
            fallback = _fallback_stock_detail_from_snapshots(db, normalized_symbol)
            if fallback is not None:
                return fallback
            raise HTTPException(status_code=503, detail=str(error)) from error

    def load_detail():
        stock = db.scalar(select(Stock).options(joinedload(Stock.sector)).where(Stock.symbol == normalized_symbol))
        if stock is None:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")
        latest = db.scalar(
            select(HistoricalPrice).where(HistoricalPrice.stock_id == stock.id)
            .order_by(HistoricalPrice.timestamp.desc()).limit(1)
        )
        closes = db.scalars(
            select(HistoricalPrice.close).where(HistoricalPrice.stock_id == stock.id)
            .order_by(HistoricalPrice.timestamp)
        ).all()
        indicators = calculate_indicators(closes)
        return {
            **_stock_dict(stock),
            "open": latest.open if latest else stock.price,
            "high": latest.high if latest else stock.price,
            "low": latest.low if latest else stock.price,
            "previous_close": stock.price / (1 + stock.change_pct / 100) if stock.change_pct else stock.price,
            "rsi": indicators["latest_rsi"],
            "sma20": indicators["latest_sma20"],
            "data_source": provider.source,
        }

    return _cached_response(f"quotes:stock:{normalized_symbol}", "quote", load_detail)


@router.get("/stocks/{symbol}/history")
def stock_history(
    symbol: str,
    response: Response,
    range: str = "1Y",
    db: Session = Depends(get_db),
):
    _no_store(response)
    requested = range.upper()
    normalized_symbol = symbol.upper()
    days = RANGE_DAYS.get(requested)
    if days is None:
        raise HTTPException(
            status_code=422,
            detail="Range must be 5m, 15m, 1H, 4H, 1D, 1W, 1M, 3M, 6M, 1Y, 5Y, or ALL.",
        )
    is_kse100 = normalized_symbol in {"KSE100", "KSE-100"}
    if _uses_psx_lens() and is_kse100 and requested in {"5M", "15M", "1H", "4H"}:
        try:
            return provider.history(normalized_symbol, requested)
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    if _uses_psx_lens() and is_kse100:
        def load_kse100_history():
            from ..services.psx_provider import PSXLensProviderAdapter

            db_fallback_used = get_db_init_error() is not None
            sdc_rows: list = []
            hp_rows: list = []
            if not db_fallback_used:
                try:
                    sdc_rows = db.scalars(
                        select(SectorDailyClose)
                        .where(SectorDailyClose.symbol.in_(["KSE100", "KSE-100"]))
                        .order_by(SectorDailyClose.trade_date.asc(), SectorDailyClose.id.asc())
                    ).all()
                    hp_rows = db.scalars(
                        select(HistoricalPrice)
                        .join(Stock, HistoricalPrice.stock_id == Stock.id)
                        .where(Stock.symbol.in_(["KSE100", "KSE-100"]))
                        .order_by(HistoricalPrice.timestamp.asc(), HistoricalPrice.id.asc())
                    ).all()
                except SQLAlchemyError as db_err:
                    db.rollback()
                    _mark_runtime_db_unavailable(db_err)
                    db_fallback_used = True
                    sdc_rows, hp_rows = [], []

            daily_by_date: dict[str, dict] = {}
            duplicates_removed = 0
            weekend_filtered = 0
            omitted_bars = 0
            reconciled_sessions: list[str] = []

            def _merge_kse_db_row(
                raw_date: Any,
                raw_open: Any,
                raw_high: Any,
                raw_low: Any,
                raw_close: Any,
                raw_volume: Any,
                src: str | None,
                row_id: int | None,
            ) -> None:
                nonlocal weekend_filtered, omitted_bars, duplicates_removed
                dt_str = str(raw_date)[:10]
                try:
                    if is_weekend_date(dt_str):
                        weekend_filtered += 1
                        return
                except ValueError:
                    omitted_bars += 1
                    return
                norm = normalize_ohlc_values(raw_open, raw_high, raw_low, raw_close, raw_volume or 0)
                if norm is None:
                    omitted_bars += 1
                    return
                op, hi, lo, cl, vol, was_norm = norm
                src_prio = source_rank(src)
                rank = (
                    1 if hi > lo else 0,
                    src_prio,
                    1 if vol > 0 else 0,
                    1 if (raw_open is not None and raw_open > 0) else 0,
                    int(row_id or 0),
                )
                existing = daily_by_date.get(dt_str)
                if existing is not None:
                    duplicates_removed += 1
                    if rank <= existing["_rank"]:
                        if existing["volume"] <= 0 and vol > 0:
                            existing["volume"] = vol
                        return
                    if vol <= 0 and existing["volume"] > 0:
                        vol = existing["volume"]
                daily_by_date[dt_str] = {
                    "timestamp": dt_str,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "volume": vol,
                    "_priority": src_prio,
                    "_rank": rank,
                    "_normalized": was_norm,
                }

            if db_fallback_used:
                for dt_str, op, hi, lo, cl, vol in load_readonly_kse100_bars():
                    _merge_kse_db_row(dt_str, op, hi, lo, cl, vol, "sector_eod_baseline", None)

            for sdc in sdc_rows:
                _merge_kse_db_row(
                    sdc.trade_date,
                    sdc.open,
                    sdc.high,
                    sdc.low,
                    sdc.close,
                    sdc.volume,
                    sdc.source,
                    sdc.id,
                )
            for hp in hp_rows:
                _merge_kse_db_row(
                    hp.timestamp.strftime("%Y-%m-%d") if isinstance(hp.timestamp, datetime) else str(hp.timestamp)[:10],
                    hp.open,
                    hp.high,
                    hp.low,
                    hp.close,
                    hp.volume,
                    hp.source,
                    hp.id,
                )

            upstream_error: str | None = None
            upstream_cache_status = "MISS"
            live_quote_ts: str | None = None
            live_quote_freshness: str | None = None
            upstream_last_session = ""

            try:
                upstream = provider.history("KSE100", "1D")
            except ProviderNotFound as error:
                if not daily_by_date:
                    raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
                upstream = None
                upstream_error = str(error)
            except (DataUnavailable, ProviderUnavailable) as error:
                if not daily_by_date:
                    raise DataUnavailable(str(error)) from error
                upstream = None
                upstream_error = str(error)

            if isinstance(upstream, dict):
                upstream_cache_status = str(upstream.get("cache_status") or "MISS")
                live_quote_ts = upstream.get("last_updated")
                live_quote_freshness = upstream.get("freshness_status")
                upstream_last_session = str(upstream.get("last_session") or "")[:10]
                for pt in upstream.get("items") or []:
                    if not isinstance(pt, dict):
                        continue
                    dt_str = str(pt.get("timestamp") or "")[:10]
                    try:
                        if not dt_str or is_weekend_date(dt_str):
                            continue
                    except ValueError:
                        continue
                    norm = normalize_ohlc_values(pt.get("open"), pt.get("high"), pt.get("low"), pt.get("close"), pt.get("volume") or 0)
                    if norm is None:
                        continue
                    op, hi, lo, cl, vol, was_norm = norm
                    existing = daily_by_date.get(dt_str)
                    if existing is None:
                        daily_by_date[dt_str] = {
                            "timestamp": dt_str,
                            "open": op,
                            "high": hi,
                            "low": lo,
                            "close": cl,
                            "volume": vol,
                            "_priority": 5,
                            "_rank": (1 if hi > lo else 0, 5, 1 if vol > 0 else 0, 1, 0),
                            "_normalized": was_norm,
                        }
                        reconciled_sessions.append(dt_str)
                    elif existing["high"] > existing["low"]:
                        if dt_str == upstream_last_session:
                            existing["high"] = round(max(existing["high"], hi, cl), 2)
                            existing["low"] = round(min(existing["low"], lo, cl), 2)
                            existing["close"] = cl
                            existing["volume"] = max(existing["volume"], vol)
                        elif existing["volume"] <= 0 and vol > 0:
                            existing["volume"] = vol
                    else:
                        if hi > lo or dt_str >= upstream_last_session or cl != existing["close"]:
                            daily_by_date[dt_str] = {
                                "timestamp": dt_str,
                                "open": op,
                                "high": hi,
                                "low": lo,
                                "close": cl,
                                "volume": existing["volume"] if vol <= 0 and existing["volume"] > 0 else vol,
                                "_priority": 5,
                                "_rank": (1 if hi > lo else 0, 5, 1 if vol > 0 else 0, 1, 0),
                                "_normalized": was_norm,
                            }

            try:
                q = provider._quote("KSE100") if hasattr(provider, "_quote") else None
            except Exception:
                q = None
            if isinstance(q, tuple):
                q = q[0]
            if isinstance(q, dict):
                q_date = str(q.get("last_traded") or "")[:10]
                q_price = q.get("price")
                if q_date and q_price is not None and float(q_price) > 0:
                    try:
                        valid_q_date = not is_weekend_date(q_date)
                    except ValueError:
                        valid_q_date = False
                    if valid_q_date:
                        q_val = round(float(q_price), 2)
                        q_open = float(q["open"]) if q.get("open") is not None and float(q["open"]) > 0 else q_val
                        q_high = max(float(q["high"]) if q.get("high") is not None and float(q["high"]) > 0 else q_val, q_open, q_val)
                        q_low = min(float(q["low"]) if q.get("low") is not None and float(q["low"]) > 0 else q_val, q_open, q_val)
                        existing = daily_by_date.get(q_date)
                        if existing is None:
                            daily_by_date[q_date] = {
                                "timestamp": q_date,
                                "open": round(q_open, 2),
                                "high": round(q_high, 2),
                                "low": round(q_low, 2),
                                "close": q_val,
                                "volume": 0,
                                "_priority": 6,
                                "_rank": (6, 1 if q_high > q_low else 0, 1, 0),
                                "_normalized": False,
                            }
                            if q_date not in reconciled_sessions:
                                reconciled_sessions.append(q_date)
                        else:
                            existing["high"] = round(max(existing["high"], q_high, q_val), 2)
                            existing["low"] = round(min(existing["low"], q_low, q_val), 2)
                            existing["close"] = q_val
                        live_quote_ts = q.get("updated_at") or q.get("timestamp") or live_quote_ts
                        if q.get("freshness_status") == "LIVE" or q.get("status") == "live":
                            live_quote_freshness = "LIVE"
                        elif live_quote_freshness is None and q.get("freshness_status"):
                            live_quote_freshness = q.get("freshness_status")

            ohlc_normalized = sum(1 for bar in daily_by_date.values() if bar.get("_normalized"))
            daily_items = [
                {
                    "timestamp": daily_by_date[dt_key]["timestamp"],
                    "open": daily_by_date[dt_key]["open"],
                    "high": daily_by_date[dt_key]["high"],
                    "low": daily_by_date[dt_key]["low"],
                    "close": daily_by_date[dt_key]["close"],
                    "volume": daily_by_date[dt_key]["volume"],
                }
                for dt_key in sorted(daily_by_date.keys())
            ]
            last_daily_session = str(daily_items[-1]["timestamp"])[:10] if daily_items else None
            last_daily_volume = int(daily_items[-1]["volume"] or 0) if daily_items else None

            if requested == "1W":
                agg = getattr(provider, "_aggregate_weekly", PSXLensProviderAdapter._aggregate_weekly)
                items_raw = agg(daily_items)
            elif requested == "1M":
                agg = getattr(provider, "_aggregate_monthly", PSXLensProviderAdapter._aggregate_monthly)
                items_raw = agg(daily_items)
            elif requested == "3M":
                agg = getattr(provider, "_aggregate_quarterly", PSXLensProviderAdapter._aggregate_quarterly)
                items_raw = agg(daily_items)
            elif requested == "1Y":
                agg = getattr(provider, "_aggregate_yearly", PSXLensProviderAdapter._aggregate_yearly)
                items_raw = agg(daily_items)
            else:
                items_raw = daily_items

            items = [
                {
                    "timestamp": (
                        _utc_iso(datetime.strptime(str(p["timestamp"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc))
                        if "T" not in str(p["timestamp"])
                        else _utc_iso(datetime.fromisoformat(str(p["timestamp"]).replace("Z", "+00:00")))
                    ),
                    "open": p["open"],
                    "high": p["high"],
                    "low": p["low"],
                    "close": p["close"],
                    "volume": p["volume"],
                }
                for p in items_raw
            ]
            has_intraday_ohlc = any(b["high"] > b["low"] for b in daily_items)
            payload = {
                "symbol": "KSE100",
                "range": requested,
                "items": items,
                "omitted_bars": omitted_bars,
                "no_data": len(items) == 0,
                "message": "No data available for KSE-100" if not items else None,
                "high_low_note": (
                    "Historical KSE-100 index sessions combine verified PSX index closes (2016-present) with PSX / PSX Lens updates; older archives contain closing levels only."
                    if items
                    else "No data available for KSE-100"
                ),
                "data_source": (
                    ("EOD_READONLY_FALLBACK" if upstream_error else f"{provider.source}_READONLY_FALLBACK")
                    if db_fallback_used
                    else (f"{provider.source}_DB_FALLBACK" if upstream_error else provider.source)
                ),
                "last_session": last_daily_session,
                "last_session_volume": last_daily_volume,
                "last_updated": live_quote_ts or (
                    _utc_iso(datetime.strptime(last_daily_session, "%Y-%m-%d").replace(tzinfo=timezone.utc))
                    if last_daily_session
                    else utc_now_iso()
                ),
                "data_quality": {
                    "duplicates_removed": duplicates_removed,
                    "weekend_filtered": weekend_filtered,
                    "ohlc_normalized": ohlc_normalized,
                    "reconciled_sessions": sorted(reconciled_sessions),
                    "adjustment_policy": "unadjusted_exchange",
                    "index_history_mode": "mixed_ohlc_and_close_only" if has_intraday_ohlc else "close_only",
                    **({"read_only_fallback": True} if db_fallback_used else {}),
                },
            }
            if db_fallback_used:
                payload["database_unavailable"] = True
            if upstream_error:
                payload["freshness_status"] = "STALE"
                payload["cache_status"] = "STALE"
                payload["fallback_mode"] = "DB_FALLBACK"
            elif live_quote_freshness:
                payload["freshness_status"] = live_quote_freshness
                if upstream_cache_status == "STALE":
                    payload["cache_status"] = "STALE"
            return payload

        category = "quote" if requested in {"1D", "1W", "1M", "3M", "1Y"} else "historical"
        return _cached_response(f"history:KSE100:{requested}", category, load_kse100_history)

    if requested in {"5M", "15M", "1H", "4H"}:
        if is_kse100:
            return {
                "symbol": "KSE100",
                "range": requested,
                "items": [],
                "no_data": True,
                "message": "No data available for KSE-100",
                "data_source": provider.source,
                "last_updated": utc_now_iso(),
            }
        db_failed = get_db_init_error() is not None
        stock = None
        if not db_failed:
            try:
                stock = db.scalar(select(Stock).where(Stock.symbol == normalized_symbol))
            except SQLAlchemyError as db_err:
                db.rollback()
                _mark_runtime_db_unavailable(db_err)
                db_failed = True
        if db_failed:
            baseline_bars, _, _, _, _ = _load_readonly_equity_daily_bars(normalized_symbol)
            if not baseline_bars and normalized_symbol not in _get_kaggle_symbols():
                if _uses_psx_lens():
                    try:
                        provider.stock_detail(normalized_symbol)
                    except ProviderNotFound as error:
                        raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
                    except (DataUnavailable, ProviderUnavailable):
                        pass
            detail_msg = (
                f"Genuine {requested} intraday bars are temporarily unavailable because database tick storage is offline for {normalized_symbol}."
                if requested in {"1H", "4H"}
                else f"Genuine {requested} historical intraday bars are not provided by PSX Lens or Yahoo Finance (.KA)."
            )
            return {
                "symbol": normalized_symbol,
                "range": requested,
                "items": [],
                "no_data": True,
                "message": f"{detail_msg} Switch to 1D, 1W, or 1M for verified historical OHLCV candles.",
                "high_low_note": "Intraday bars are never fabricated or simulated from daily prices.",
                "data_source": provider.source,
                "database_unavailable": True,
                "last_session": None,
                "last_session_volume": None,
                "last_updated": utc_now_iso(),
                "data_quality": {
                    "adjustment_policy": "unadjusted_exchange",
                    "intraday_source": "unavailable",
                    "read_only_fallback": True,
                },
            }
        if stock is None:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")

        def load_intraday():
            if requested in {"1H", "4H"} and is_intraday_symbol_enabled(stock.symbol):
                live_q: dict[str, Any] | None = None
                if _uses_psx_lens() and market_data_config.is_market_open_now() and hasattr(provider, "_quote"):
                    try:
                        q_res = provider._quote(stock.symbol)
                        q_obj = q_res[0] if isinstance(q_res, tuple) else q_res
                        if isinstance(q_obj, dict):
                            live_q = q_obj
                    except Exception:
                        live_q = None
                candles, intra_meta = build_intraday_candles_with_meta(
                    db,
                    stock.symbol,
                    requested,
                    live_quote=live_q,
                )
            else:
                candles, intra_meta = [], {
                    "intraday_source": "unavailable",
                    "adjustment_policy": "unadjusted_exchange",
                }
            if candles:
                ca_events = intra_meta.get("corporate_actions") or []
                note = (
                    f"Genuine {requested} bars built strictly from collected PSX intraday market snapshots "
                    f"({intra_meta.get('days_covered', 1)} trading day(s); gaps without snapshots are omitted)."
                )
                return {
                    "symbol": stock.symbol,
                    "range": requested,
                    "items": candles,
                    "data_source": f"{provider.source}_TICKS" if _uses_psx_lens() else "INTRADAY_TICKS",
                    "last_session": str(candles[-1]["timestamp"])[:10],
                    "last_session_volume": int(candles[-1].get("volume") or 0),
                    "last_updated": intra_meta.get("latest_tick") or _utc_iso(stock.updated_at),
                    "no_data": False,
                    "high_low_note": note,
                    "data_quality": {
                        "adjustment_policy": "split_and_bonus_adjusted" if ca_events else "unadjusted_exchange",
                        "corporate_actions": ca_events,
                        "intraday_source": intra_meta.get("intraday_source", "collected_ticks"),
                        "session_anchoring": intra_meta.get("session_anchoring"),
                        "tick_count": intra_meta.get("tick_count"),
                        "valid_session_ticks": intra_meta.get("valid_session_ticks"),
                        "dropped_off_session": intra_meta.get("dropped_off_session"),
                        "days_covered": intra_meta.get("days_covered"),
                        "sparse_days": intra_meta.get("sparse_days"),
                        "complete_candles": intra_meta.get("complete_candles"),
                        "single_tick_candles": intra_meta.get("single_tick_candles"),
                        "flat_ohlc_candles": intra_meta.get("flat_ohlc_candles"),
                        "expected_session_buckets": intra_meta.get("expected_session_buckets"),
                        "missing_session_buckets": intra_meta.get("missing_session_buckets"),
                        "coverage_pct": intra_meta.get("coverage_pct"),
                        "partial_coverage": intra_meta.get("partial_coverage"),
                        "earliest_tick": intra_meta.get("earliest_tick"),
                        "latest_tick": intra_meta.get("latest_tick"),
                    },
                }
            detail_msg = (
                f"Genuine {requested} intraday bars are unavailable from PSX Lens / Yahoo (.KA) until intraday snapshots accumulate for {stock.symbol}."
                if requested in {"1H", "4H"}
                else f"Genuine {requested} historical intraday bars are not provided by PSX Lens or Yahoo Finance (.KA)."
            )
            return {
                "symbol": stock.symbol,
                "range": requested,
                "items": [],
                "no_data": True,
                "message": f"{detail_msg} Switch to 1D, 1W, or 1M for verified historical OHLCV candles.",
                "high_low_note": "Intraday bars are never fabricated or simulated from daily prices.",
                "data_source": provider.source,
                "last_session": None,
                "last_session_volume": None,
                "last_updated": _utc_iso(stock.updated_at),
                "data_quality": {
                    "adjustment_policy": "unadjusted_exchange",
                    "intraday_source": "unavailable",
                    "session_anchoring": intra_meta.get("session_anchoring"),
                },
            }

        return _cached_response(f"history:{normalized_symbol}:{requested}", "quote", load_intraday)

    def load_history():
        from ..services.psx_provider import PSXLensProviderAdapter

        db_fallback_used = get_db_init_error() is not None
        stock_symbol = normalized_symbol
        stock_updated_at = utc_now()
        duplicates_removed = 0
        weekend_filtered = 0
        omitted_bars = 0
        reconciled_sessions: list[str] = []
        recent_kse_dates: list[str] = []
        live_quote_ts: str | None = None
        live_quote_freshness: str | None = None
        daily_by_date: dict[str, dict[str, Any]] = {}

        if not db_fallback_used:
            try:
                stock = db.scalar(select(Stock).where(Stock.symbol == normalized_symbol))
                if stock is None:
                    raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")
                stock_id = stock.id
                stock_symbol = stock.symbol
                stock_updated_at = stock.updated_at or utc_now()

                daily_by_date, duplicates_removed, weekend_filtered, omitted_bars = _load_deduped_historical_daily_bars(db, stock_id)

                latest_verified_hp = max(
                    (dt for dt, bar in daily_by_date.items() if bar["_priority"] >= 4),
                    default="",
                )
                sdc_query = select(SectorDailyClose).where(SectorDailyClose.symbol == stock_symbol)
                if latest_verified_hp:
                    sdc_query = sdc_query.where(SectorDailyClose.trade_date > latest_verified_hp)
                sdc_rows = db.scalars(sdc_query.order_by(SectorDailyClose.trade_date.asc())).all()
                for sdc in sdc_rows:
                    dt_str = str(sdc.trade_date)[:10]
                    try:
                        if is_weekend_date(dt_str):
                            continue
                    except ValueError:
                        continue
                    sdc_prio = source_rank(sdc.source)
                    if latest_verified_hp and sdc_prio < 4:
                        continue
                    norm = normalize_ohlc_values(sdc.open, sdc.high, sdc.low, sdc.close, sdc.volume)
                    if norm is None:
                        continue
                    op, hi, lo, cl, vol, was_norm = norm
                    if sdc.source == "PSX_LENS" and vol <= 0 and op == hi == lo == cl:
                        continue
                    existing = daily_by_date.get(dt_str)
                    if existing is None:
                        daily_by_date[dt_str] = {
                            "timestamp": dt_str,
                            "open": op,
                            "high": hi,
                            "low": lo,
                            "close": cl,
                            "volume": vol,
                            "_priority": sdc_prio,
                            "_rank": (sdc_prio, 1, 1 if sdc.open and sdc.open > 0 else 0, 0),
                            "_normalized": was_norm,
                            "_source": sdc.source or "unknown",
                        }
                        reconciled_sessions.append(dt_str)
                    elif existing["_priority"] == 0 and sdc_prio > 0 and sdc.open is not None and sdc.open > 0:
                        daily_by_date[dt_str] = {
                            "timestamp": dt_str,
                            "open": op,
                            "high": hi,
                            "low": lo,
                            "close": cl,
                            "volume": vol,
                            "_priority": sdc_prio,
                            "_rank": (sdc_prio, 1, 1, 0),
                            "_normalized": was_norm,
                            "_source": sdc.source or "unknown",
                        }
                        reconciled_sessions.append(dt_str)

                recent_kse_dates = [
                    str(d)[:10]
                    for d in db.scalars(
                        select(SectorDailyClose.trade_date)
                        .where(SectorDailyClose.symbol == "KSE100")
                        .order_by(SectorDailyClose.trade_date.desc())
                        .limit(20)
                    ).all()
                    if d
                ]
                latest_kse_date = recent_kse_dates[0] if recent_kse_dates else None

                if _uses_psx_lens():
                    # Require Kaggle seed only on ephemeral storage for symbols actually present in Kaggle catalog.
                    if (
                        is_ephemeral_storage()
                        and normalized_symbol in _get_kaggle_symbols()
                        and not any(bar.get("_source") == "kaggle" for bar in daily_by_date.values())
                    ):
                        raise HTTPException(
                            status_code=503,
                            detail=f"Kaggle historical data is temporarily unavailable for {normalized_symbol}. Please retry.",
                        )
                    existing_dates = set(daily_by_date.keys())
                    unverified_dates = {dt for dt, bar in daily_by_date.items() if bar["_priority"] == 0}
                    new_bars, _ = reconcile_symbol_history_gap(
                        db,
                        stock,
                        existing_dates,
                        unverified_dates=unverified_dates,
                        latest_kse_date=latest_kse_date,
                        recent_kse_dates=recent_kse_dates,
                    )
                    for nb in new_bars:
                        dt_str = nb["timestamp"][:10]
                        prio = nb.get("_priority", 5)
                        daily_by_date[dt_str] = {
                            "timestamp": dt_str,
                            "open": nb["open"],
                            "high": nb["high"],
                            "low": nb["low"],
                            "close": nb["close"],
                            "volume": nb["volume"],
                            "_priority": prio,
                            "_rank": (prio, 1, 1, 0),
                            "_normalized": False,
                            "_source": nb.get("_source", "unknown"),
                        }
                        if dt_str not in reconciled_sessions:
                            reconciled_sessions.append(dt_str)
            except SQLAlchemyError as db_err:
                db.rollback()
                _mark_runtime_db_unavailable(db_err)
                db_fallback_used = True

        if db_fallback_used:
            (
                daily_by_date,
                weekend_filtered,
                omitted_bars,
                live_quote_ts,
                live_quote_freshness,
            ) = _load_readonly_equity_daily_bars(normalized_symbol)
            duplicates_removed = 0
            reconciled_sessions = []
            recent_kse_dates = [b[0] for b in load_readonly_kse100_bars()[-20:][::-1]]
            if not daily_by_date:
                raise DataUnavailable(f"Historical data for {normalized_symbol} is temporarily unavailable while the database is offline.")

        ohlc_normalized = sum(1 for bar in daily_by_date.values() if bar.get("_normalized"))
        daily_items = [
            {
                "timestamp": daily_by_date[dt_key]["timestamp"],
                "open": daily_by_date[dt_key]["open"],
                "high": daily_by_date[dt_key]["high"],
                "low": daily_by_date[dt_key]["low"],
                "close": daily_by_date[dt_key]["close"],
                "volume": daily_by_date[dt_key]["volume"],
            }
            for dt_key in sorted(daily_by_date.keys())
        ]
        daily_items, typo_omitted = filter_isolated_typo_outliers(daily_items)
        omitted_bars += typo_omitted

        # Append or update live quote for current trading session if valid
        try:
            q = provider._quote(stock_symbol) if hasattr(provider, "_quote") else None
        except Exception:
            q = None
        if isinstance(q, tuple):
            q = q[0]
        q_date = ""
        if isinstance(q, dict):
            q_date = (q.get("last_traded") or "")[:10]
            q_price = q.get("price")
            q_open = q.get("open")
            q_high = q.get("high")
            q_low = q.get("low")
            q_vol = q.get("volume")
            if q_date and q_price is not None and q_price > 0 and requested in {"1D", "1W", "1M", "3M", "1Y"}:
                last_ts = str(daily_items[-1]["timestamp"])[:10] if daily_items else ""
                safe_open = float(q_open) if q_open is not None and q_open > 0 else float(q_price)
                safe_high = max(float(q_high) if q_high is not None and q_high > 0 else float(q_price), safe_open, float(q_price))
                safe_low = min(float(q_low) if q_low is not None and q_low > 0 else float(q_price), safe_open, float(q_price))
                safe_vol = int(q_vol) if q_vol is not None and q_vol >= 0 else 0
                if not db_fallback_used and last_ts < q_date and (q_open is None or q_vol is None):
                    try:
                        pkt_tz = timezone(timedelta(hours=5))
                        q_day_start_utc = datetime.strptime(q_date, "%Y-%m-%d").replace(tzinfo=pkt_tz).astimezone(timezone.utc).replace(tzinfo=None)
                        q_day_end_utc = q_day_start_utc + timedelta(days=1)
                        day_ticks = db.scalars(
                            select(IntradayTick)
                            .where(
                                IntradayTick.symbol == stock_symbol,
                                IntradayTick.recorded_at >= q_day_start_utc,
                                IntradayTick.recorded_at < q_day_end_utc,
                                IntradayTick.price > 0,
                            )
                            .order_by(IntradayTick.recorded_at.asc(), IntradayTick.id.asc())
                        ).all()
                        if day_ticks:
                            t_prices = [float(t.price) for t in day_ticks if t.price and t.price > 0]
                            if t_prices:
                                if q_open is None:
                                    safe_open = t_prices[0]
                                safe_high = max(safe_high, safe_open, max(t_prices))
                                safe_low = min(safe_low, safe_open, min(t_prices))
                            max_t_vol = max(int(t.volume or 0) for t in day_ticks)
                            if max_t_vol > safe_vol:
                                safe_vol = max_t_vol
                    except Exception:
                        pass
                is_ghost_halted = bool(
                    daily_items
                    and last_ts < q_date
                    and safe_vol == 0
                    and (q_open is None or round(safe_high, 2) == round(safe_low, 2) == round(float(q_price), 2))
                )
                if not is_ghost_halted:
                    if not daily_items or last_ts < q_date:
                        daily_items.append({
                            "timestamp": q_date,
                            "open": round(safe_open, 2),
                            "high": round(safe_high, 2),
                            "low": round(safe_low, 2),
                            "close": round(float(q_price), 2),
                            "volume": safe_vol,
                        })
                    elif last_ts == q_date:
                        current = daily_items[-1]
                        if q_open is not None and q_open > 0 and (current.get("open") or 0) <= 0:
                            current["open"] = round(float(q_open), 2)
                        current["high"] = round(max(float(current["high"]), safe_high, float(current["open"])), 2)
                        current["low"] = round(min(float(current["low"]), safe_low, float(current["open"])), 2)
                        current["close"] = round(float(q_price), 2)
                        current["volume"] = max(int(current.get("volume") or 0), safe_vol)
                    live_quote_ts = q.get("updated_at") or q.get("timestamp")
                    live_quote_freshness = q.get("freshness_status") or ("LIVE" if q.get("status") == "live" else None)

        last_daily_session = str(daily_items[-1]["timestamp"])[:10] if daily_items else None
        last_daily_volume = int(daily_items[-1]["volume"] or 0) if daily_items else None
        daily_items, applied_actions = adjust_bars_for_corporate_actions(stock_symbol, daily_items)
        present_dates = {str(b["timestamp"])[:10] for b in daily_items}
        missing_recent = (
            sorted(d for d in recent_kse_dates if d not in present_dates and d != q_date)
            if len(daily_items) >= 5 and recent_kse_dates
            else []
        )

        if requested == "1W":
            agg = getattr(provider, "_aggregate_weekly", PSXLensProviderAdapter._aggregate_weekly)
            items_raw = agg(daily_items)
        elif requested == "1M":
            agg = getattr(provider, "_aggregate_monthly", PSXLensProviderAdapter._aggregate_monthly)
            items_raw = agg(daily_items)
        elif requested == "3M":
            agg = getattr(provider, "_aggregate_quarterly", PSXLensProviderAdapter._aggregate_quarterly)
            items_raw = agg(daily_items)
        elif requested == "1Y":
            agg = getattr(provider, "_aggregate_yearly", PSXLensProviderAdapter._aggregate_yearly)
            items_raw = agg(daily_items)
        else:
            items_raw = daily_items

        items = [
            {
                "timestamp": (
                    _utc_iso(datetime.strptime(str(p["timestamp"])[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc))
                    if "T" not in str(p["timestamp"])
                    else _utc_iso(datetime.fromisoformat(str(p["timestamp"]).replace("Z", "+00:00")))
                ),
                "open": p["open"],
                "high": p["high"],
                "low": p["low"],
                "close": p["close"],
                "volume": p["volume"],
            }
            for p in items_raw
        ]
        # Determine primary data source from actual bar sources
        from collections import Counter

        source_counts: Counter[str] = Counter()
        for bar in daily_by_date.values():
            source_counts[bar.get("_source", "unknown")] += 1

        if source_counts:
            primary_source = max(
                source_counts.keys(),
                key=lambda s: (source_counts[s], source_rank(s)),
            )
        else:
            primary_source = provider.source

        payload = {
            "symbol": stock_symbol,
            "range": requested,
            "items": items,
            "omitted_bars": omitted_bars,
            "data_source": primary_source,
            "last_session": last_daily_session,
            "last_session_volume": last_daily_volume,
            "last_updated": live_quote_ts or _utc_iso(stock_updated_at),
            "data_quality": {
                "duplicates_removed": duplicates_removed,
                "weekend_filtered": weekend_filtered,
                "ohlc_normalized": ohlc_normalized,
                "reconciled_sessions": sorted(reconciled_sessions),
                "missing_recent_sessions": missing_recent,
                "adjustment_policy": "corporate_action_adjusted",
                **({"corporate_actions_applied": applied_actions} if applied_actions else {}),
                **({"read_only_fallback": True} if db_fallback_used else {}),
            },
        }
        if db_fallback_used:
            payload["database_unavailable"] = True
        if live_quote_freshness:
            payload["freshness_status"] = live_quote_freshness
        return payload

    category = "quote" if requested in {"1D", "1W", "1M", "3M", "1Y"} else "historical"
    return _cached_response(f"history:{normalized_symbol}:{requested}", category, load_history)


@router.get("/stocks/{symbol}/indicators")
def stock_indicators(symbol: str, db: Session = Depends(get_db)):
    normalized_symbol = symbol.upper()

    def load_indicators():
        db_fallback_used = get_db_init_error() is not None
        by_date: dict[str, dict[str, Any]] = {}
        stock_symbol = normalized_symbol
        updated_iso = utc_now_iso()

        if not db_fallback_used:
            try:
                stock = db.scalar(select(Stock).where(Stock.symbol == normalized_symbol))
                if stock is None:
                    raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")
                stock_symbol = stock.symbol
                updated_iso = _utc_iso(stock.updated_at)
                by_date, _, _, _ = _load_deduped_historical_daily_bars(db, stock.id)
            except SQLAlchemyError as db_err:
                db.rollback()
                _mark_runtime_db_unavailable(db_err)
                db_fallback_used = True

        if db_fallback_used:
            by_date, _, _, live_ts, _ = _load_readonly_equity_daily_bars(normalized_symbol)
            if live_ts:
                updated_iso = live_ts
            if not by_date:
                raise DataUnavailable(f"Indicator history for {normalized_symbol} is temporarily unavailable while the database is offline.")

        ordered = [by_date[d] for d in sorted(by_date)]
        ordered, _ = filter_isolated_typo_outliers(ordered)
        ordered, _ = adjust_bars_for_corporate_actions(stock_symbol, ordered)
        closes = [b["close"] for b in ordered]
        payload = {
            "symbol": stock_symbol,
            **calculate_indicators(closes),
            "data_source": provider.source,
            "last_updated": updated_iso,
        }
        if db_fallback_used:
            payload["database_unavailable"] = True
        return payload

    return _cached_response(f"indicators:{normalized_symbol}", "historical", load_indicators)


@router.get("/stocks/{symbol}/dividends")
def stock_dividends(symbol: str, db: Session = Depends(get_db)):
    normalized_symbol = symbol.upper()
    if _uses_psx_lens():
        try:
            return provider.dividends(normalized_symbol)
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.") from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    def load_dividends():
        stock = db.scalar(select(Stock).where(Stock.symbol == normalized_symbol))
        if stock is None:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized_symbol} was not found.")
        records = db.scalars(
            select(DividendRecord).where(DividendRecord.stock_id == stock.id)
            .order_by(DividendRecord.ex_date.desc())
        ).all()
        return {
            "symbol": stock.symbol,
            "items": [{"ex_date": row.ex_date.date().isoformat(), "amount": row.amount, "currency": row.currency, "source": "DEMO"} for row in records],
            "data_source": provider.source,
            "last_updated": _utc_iso(stock.updated_at),
        }

    return _cached_response(f"dividends:{normalized_symbol}", "dividend", load_dividends)


def _sectors(db: Session, period: str) -> dict:
    lookback = SECTOR_LOOKBACKS[period]
    sectors = db.scalars(select(Sector).options(joinedload(Sector.stocks))).unique().all()
    result = []
    for sector in sectors:
        if not sector.stocks:
            continue
        performances: dict[int, float] = {}
        for stock in sector.stocks:
            closes = db.scalars(
                select(HistoricalPrice.close).where(HistoricalPrice.stock_id == stock.id)
                .order_by(HistoricalPrice.timestamp.desc()).limit(lookback + 1)
            ).all()
            performances[stock.id] = round((closes[0] / closes[-1] - 1) * 100, 2) if len(closes) > 1 else stock.change_pct
        members = sorted(sector.stocks, key=lambda item: performances[item.id], reverse=True)
        result.append({
            "name": sector.name,
            "change_pct": round(sum(performances[stock.id] for stock in members) / len(members), 2),
            "stock_count": len(members),
            "top_stocks": [{**_stock_dict(stock), "period_change_pct": performances[stock.id]} for stock in members[:3]],
            "worst_stocks": [{**_stock_dict(stock), "period_change_pct": performances[stock.id]} for stock in members[-3:]],
        })
    return {"items": sorted(result, key=lambda sector: sector["change_pct"], reverse=True), "period": period}


@router.get("/sectors")
def sectors(period: str = "1D", db: Session = Depends(get_db)):
    requested = period.upper()
    if requested not in SECTOR_LOOKBACKS:
        raise HTTPException(status_code=422, detail="Period must be 1D, 1W, 1M, 3M, 6M, or 1Y.")
    if _uses_psx_lens():
        try:
            return provider.sectors(requested)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    def load_sectors():
        stocks = db.scalars(select(Stock)).all()
        return {
            **_sectors(db, requested),
            "data_source": provider.source,
            "last_updated": _latest_updated(stocks),
        }

    return _cached_response(f"sectors:{requested}", "sector", load_sectors)


@router.get("/sector-returns")
def sector_returns(response: Response, db: Session = Depends(get_db)):
    _no_store(response)
    active_provider = provider if _uses_psx_lens() else None
    db_overlay = load_market_snapshot(db, SNAPSHOT_SECTOR_RETURNS_LIVE)
    return get_sector_returns_payload(provider=active_provider, db_overlay=db_overlay, db=db)


@router.get("/screener")
def screen(
    sector: str = "All Sectors",
    timeframe: str = "daily",
    page: int = 1,
    page_size: int = 50,
    min_price: float | None = None,
    max_price: float | None = None,
    min_change: float | None = None,
    max_change: float | None = None,
    min_volume: int | None = None,
    min_market_cap: float | None = None,
    min_dividend: float | None = None,
    min_dividend_yield: float | None = None,
    min_rsi: float | None = None,
    rsi_period: str = "daily",
    min_rsi_daily: float | None = None,
    max_rsi_daily: float | None = None,
    min_rsi_weekly: float | None = None,
    max_rsi_weekly: float | None = None,
    min_rsi_monthly: float | None = None,
    max_rsi_monthly: float | None = None,
    symbol: str | None = None,
    sort_by: str = "change_pct",
    order: str = "desc",
    db: Session = Depends(get_db),
):
    period_map = {"daily": 1, "weekly": 5, "monthly": 21}
    sortable = {"price", "change_pct", "volume", "market_cap", "symbol", "rsi", "rsi_daily", "rsi_weekly", "rsi_monthly"}
    timeframe_norm = timeframe.lower()
    if timeframe_norm not in period_map:
        raise HTTPException(status_code=422, detail="Timeframe must be daily, weekly, or monthly.")
    if rsi_period not in period_map:
        raise HTTPException(status_code=422, detail="RSI period must be daily, weekly, or monthly.")
    if sort_by not in sortable or order not in {"asc", "desc"}:
        raise HTTPException(status_code=422, detail="Unsupported sorting option.")
    filters = {
        "sector": sector,
        "timeframe": timeframe_norm,
        "page": max(1, page),
        "page_size": max(1, min(200, page_size)),
        "min_price": min_price,
        "max_price": max_price,
        "min_change": min_change,
        "max_change": max_change,
        "min_volume": min_volume,
        "min_market_cap": min_market_cap,
        "min_dividend": min_dividend,
        "min_dividend_yield": min_dividend_yield,
        "min_rsi": min_rsi,
        "rsi_period": rsi_period if min_rsi is None else timeframe_norm,
        "min_rsi_daily": min_rsi_daily,
        "max_rsi_daily": max_rsi_daily,
        "min_rsi_weekly": min_rsi_weekly,
        "max_rsi_weekly": max_rsi_weekly,
        "min_rsi_monthly": min_rsi_monthly,
        "max_rsi_monthly": max_rsi_monthly,
        "symbol": symbol,
        "sort_by": sort_by,
        "order": order,
    }
    if _uses_psx_lens():
        try:
            saved_tf_raw = load_market_snapshot(db, SNAPSHOT_SCREENER_RAW)
            if saved_tf_raw is not None:
                hydrate_tf_cache_from_snapshot(saved_tf_raw)
            payload = (
                provider.screen(filters, db=db)
                if "db" in getattr(provider.screen, "__code__", type("", (), {"co_varnames": ()})).co_varnames
                else provider.screen(filters)
            )
            raw_snap = export_raw_tf_snapshot()
            saved_raw_count = len((saved_tf_raw or {}).get("raw") or {})
            new_raw_count = len((raw_snap or {}).get("raw") or {})
            if raw_snap is not None and (
                saved_tf_raw is None
                or saved_tf_raw.get("version") != raw_snap.get("version")
                or saved_tf_raw.get("session_date") != raw_snap.get("session_date")
                or new_raw_count > saved_raw_count
            ):
                save_market_snapshot(
                    db,
                    SNAPSHOT_SCREENER_RAW,
                    raw_snap,
                    as_of=raw_snap.get("session_date"),
                    source=provider.source,
                )
            return payload
        except (DataUnavailable, ProviderUnavailable) as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    def _period_closes_weekly(rows: list) -> list[float]:
        weekly_map: dict[tuple[int, int], float] = {}
        order_keys: list[tuple[int, int]] = []
        for row in rows:
            iso = row.timestamp.isocalendar()
            key = (iso.year, iso.week)
            if key not in weekly_map:
                order_keys.append(key)
            weekly_map[key] = row.close
        return [weekly_map[k] for k in order_keys]

    def _period_closes_monthly(rows: list) -> list[float]:
        monthly_map: dict[tuple[int, int], float] = {}
        order_keys: list[tuple[int, int]] = []
        for row in rows:
            key = (row.timestamp.year, row.timestamp.month)
            if key not in monthly_map:
                order_keys.append(key)
            monthly_map[key] = row.close
        return [monthly_map[k] for k in order_keys]

    def load_screen():
        stocks = db.scalars(select(Stock).options(joinedload(Stock.sector))).all()
        all_sectors = sorted({stock.sector.name for stock in stocks if stock.sector and stock.sector.name})
        result = []
        for stock in stocks:
            sec_name = stock.sector.name if stock.sector else "Unknown"
            if sector not in {"All Sectors", "Any Sector"} and not matches_sector_filter(sec_name, sector):
                continue
            if symbol and symbol.upper() not in stock.symbol and symbol.upper() not in stock.name.upper():
                continue
            history_rows = db.scalars(
                select(HistoricalPrice).where(HistoricalPrice.stock_id == stock.id)
                .order_by(HistoricalPrice.timestamp)
            ).all()
            closes = [row.close for row in history_rows if row.close and row.close > 0]
            volumes = [row.volume for row in history_rows if row.close and row.close > 0]
            adjusted_rows = [
                {
                    "timestamp": row.timestamp,
                    "close": float(row.close),
                    "volume": int(row.volume or 0),
                }
                for row in history_rows
                if row.close and row.close > 0
            ]
            # Adjust historical closes backwards on unadjusted splits (<= -35% drop >= Rs. 5 or >= +120% reverse split >= Rs. 1)
            for idx_r in range(1, len(adjusted_rows)):
                prev_c = adjusted_rows[idx_r - 1]["close"]
                cur_c = adjusted_rows[idx_r]["close"]
                chg_r = (cur_c - prev_c) / prev_c if prev_c > 0 else 0.0
                if (prev_c >= 5.0 and chg_r <= -0.35) or (prev_c >= 1.0 and chg_r >= 1.20):
                    factor = cur_c / prev_c
                    for j_r in range(idx_r):
                        adjusted_rows[j_r]["close"] = round(adjusted_rows[j_r]["close"] * factor, 4)

            if stock.price and stock.price > 0 and adjusted_rows:
                last_dt = adjusted_rows[-1]["timestamp"].date()
                stock_dt = (stock.updated_at.date() if stock.updated_at else last_dt)
                if stock_dt == last_dt:
                    adjusted_rows[-1]["close"] = float(stock.price)
                elif stock.updated_at and stock_dt > last_dt:
                    adjusted_rows.append({"timestamp": stock.updated_at, "close": float(stock.price), "volume": int(stock.volume or 0)})

            closes = [r["close"] for r in adjusted_rows]
            volumes = [r["volume"] for r in adjusted_rows]

            class _CloseRow:
                __slots__ = ("timestamp", "close")

                def __init__(self, ts, cl):
                    self.timestamp = ts
                    self.close = cl

            adj_objs = [_CloseRow(r["timestamp"], r["close"]) for r in adjusted_rows]
            daily = _rsi(closes)
            weekly = _rsi(_period_closes_weekly(adj_objs))
            monthly = _rsi(_period_closes_monthly(adj_objs))

            daily_price = round(stock.price, 2)
            weekly_price = round(sum(closes[-5:]) / len(closes[-5:]), 2) if closes else daily_price
            monthly_price = round(sum(closes[-21:]) / len(closes[-21:]), 2) if closes else daily_price

            weekly_ref = closes[-6] if len(closes) >= 6 else (closes[0] if closes else daily_price)
            monthly_ref = closes[-22] if len(closes) >= 22 else (closes[0] if closes else daily_price)
            weekly_chg_pct = round(((daily_price - weekly_ref) / weekly_ref) * 100, 2) if weekly_ref > 0 else stock.change_pct
            monthly_chg_pct = round(((daily_price - monthly_ref) / monthly_ref) * 100, 2) if monthly_ref > 0 else stock.change_pct

            weekly_vol = sum(volumes[-5:]) if volumes else stock.volume
            monthly_vol = sum(volumes[-21:]) if volumes else stock.volume

            if timeframe_norm == "weekly":
                active_price, active_chg_pct, active_vol, active_rsi = weekly_price, weekly_chg_pct, weekly_vol, weekly
            elif timeframe_norm == "monthly":
                active_price, active_chg_pct, active_vol, active_rsi = monthly_price, monthly_chg_pct, monthly_vol, monthly
            else:
                active_price, active_chg_pct, active_vol, active_rsi = daily_price, stock.change_pct, stock.volume, daily

            if min_price is not None and active_price < min_price or max_price is not None and active_price > max_price:
                continue
            if min_change is not None and active_chg_pct < min_change or max_change is not None and active_chg_pct > max_change:
                continue
            if min_volume is not None and active_vol < min_volume or min_market_cap is not None and stock.market_cap < min_market_cap:
                continue

            div_record = db.scalar(
                select(DividendRecord).where(DividendRecord.stock_id == stock.id)
                .order_by(DividendRecord.ex_date.desc()).limit(1)
            )
            latest_dividend = div_record.amount if div_record else None
            last_dividend_date = div_record.ex_date.strftime("%Y-%m-%d") if div_record and div_record.ex_date else None
            if min_dividend is not None and (latest_dividend is None or latest_dividend < min_dividend):
                continue
            if min_dividend_yield is not None and stock.dividend_yield < min_dividend_yield:
                continue

            # Multi-timeframe RSI conditions
            if min_rsi_daily is not None and (daily is None or daily < min_rsi_daily):
                continue
            if max_rsi_daily is not None and (daily is None or daily > max_rsi_daily):
                continue
            if min_rsi_weekly is not None and (weekly is None or weekly < min_rsi_weekly):
                continue
            if max_rsi_weekly is not None and (weekly is None or weekly > max_rsi_weekly):
                continue
            if min_rsi_monthly is not None and (monthly is None or monthly < min_rsi_monthly):
                continue
            if max_rsi_monthly is not None and (monthly is None or monthly > max_rsi_monthly):
                continue

            if min_rsi is not None:
                if active_rsi is None or active_rsi < min_rsi:
                    continue

            result.append({
                **_stock_dict(stock),
                "gics_sector": gics_sector_for(sec_name),
                "price": active_price,
                "spot_price": daily_price,
                "daily_price": daily_price,
                "weekly_price": weekly_price,
                "monthly_price": monthly_price,
                "change_pct": active_chg_pct,
                "volume": active_vol,
                "rsi": active_rsi,
                "timeframe": timeframe_norm,
                "rsi_daily": daily,
                "rsi_weekly": weekly,
                "rsi_monthly": monthly,
                "latest_dividend": latest_dividend,
                "last_dividend_amount": latest_dividend,
                "last_dividend_date": last_dividend_date,
                "next_dividend_amount": None,
                "next_dividend_date": None,
                "last_earning_date": None,
                "next_earning_date": None,
            })
        available = [item for item in result if item.get(sort_by) is not None]
        unavailable = [item for item in result if item.get(sort_by) is None]
        available.sort(key=lambda stock: stock[sort_by], reverse=order == "desc")
        result = available + unavailable
        return {
            "items": result,
            "total": len(result),
            "timeframe": timeframe_norm,
            "sectors": all_sectors,
            "gics_sectors": sorted({gics_sector_for(sec) for sec in all_sectors}),
            "data_source": provider.source,
            "last_updated": _latest_updated(stocks),
        }

    return _cached_response(
        f"screener:{json.dumps(filters, sort_keys=True, separators=(',', ':'))}",
        "quote",
        load_screen,
    )


@router.get("/screener/settings")
def get_screener_settings(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    record = get_or_create_screener_setting(db, user.id)
    parsed = safe_json_loads(record.settings_json, {})
    migrated = migrate_fill_missing(parsed, {"settingsVersion": CURRENT_SETTINGS_VERSION})
    if migrated != parsed:
        record.settings_json = json.dumps(migrated)
        record.updated_at = utc_now()
        db.commit()
    return {
        "settings": migrated,
        "settings_version": CURRENT_SETTINGS_VERSION,
        "updated_at": _utc_iso(record.updated_at) if record.updated_at else None,
    }


@router.put("/screener/settings")
def save_screener_settings(
    settings: dict,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    record = get_or_create_screener_setting(db, user.id)
    existing = safe_json_loads(record.settings_json, {})
    incoming = settings if isinstance(settings, dict) else {}
    merged = {**existing, **incoming}
    merged["settingsVersion"] = CURRENT_SETTINGS_VERSION
    record.settings_json = json.dumps(merged)
    record.updated_at = utc_now()

    _commit_with_log(db, "save screener settings", user.id)
    return {
        "message": "Screener settings saved.",
        "settings": merged,
        "settings_version": CURRENT_SETTINGS_VERSION,
        "updated_at": _utc_iso(record.updated_at),
    }


DEFAULT_WATCHLIST_SEEDS = [
    ("OGDC", "Oil & Gas Development Company Limited", "Oil & Gas Exploration Companies"),
    ("PPL", "Pakistan Petroleum Limited", "Oil & Gas Exploration Companies"),
    ("POL", "Pakistan Oilfields Limited", "Oil & Gas Exploration Companies"),
    ("HBL", "Habib Bank Limited", "Commercial Banks"),
    ("MCB", "MCB Bank Limited", "Commercial Banks"),
    ("UBL", "United Bank Limited", "Commercial Banks"),
    ("MEBL", "Meezan Bank Limited", "Commercial Banks"),
    ("HUBC", "The Hub Power Company Limited", "Power Generation & Distribution"),
    ("PSO", "Pakistan State Oil Company Limited", "Oil & Gas Marketing Companies"),
    ("LUCK", "Lucky Cement Limited", "Cement"),
    ("FCCL", "Fauji Cement Company Limited", "Cement"),
    ("FFC", "Fauji Fertilizer Company Limited", "Fertilizer"),
    ("EFERT", "Engro Fertilizers Limited", "Fertilizer"),
    ("SYS", "Systems Limited", "Technology & Communication"),
    ("TRG", "TRG Pakistan Limited", "Technology & Communication"),
    ("TPLT", "TPL Trakker Limited", "Technology & Communication"),
    ("TPL", "TPL Corp Limited", "Technology & Communication"),
]


def _seed_guest_watchlist_psxlens(db: Session, user_id: int) -> None:
    """Seed initial guest watchlist once when a fresh PSX Lens DB is created; never re-seeds user edits."""
    pref = get_or_create_preference(db, user_id)
    if pref.watchlist_seeded:
        return
    existing_count = db.scalar(
        select(func.count(WatchlistStock.id)).where(WatchlistStock.user_id == user_id)
    )
    if existing_count and existing_count > 0:
        pref.watchlist_seeded = True
        db.commit()
        return
    sectors_cache: dict[str, Sector] = {}
    for sym, name, sector_name in DEFAULT_WATCHLIST_SEEDS:
        sec = sectors_cache.get(sector_name) or db.scalar(select(Sector).where(Sector.name == sector_name))
        if sec is None:
            sec = Sector(name=sector_name)
            db.add(sec)
            db.flush()
        sectors_cache[sector_name] = sec
        st = db.scalar(select(Stock).where(Stock.symbol == sym))
        if st is None:
            st = Stock(
                symbol=sym,
                name=name,
                sector=sec,
                price=0.0,
                change_pct=0.0,
                volume=0,
                market_cap=0,
                dividend_yield=0.0,
                updated_at=utc_now(),
            )
            db.add(st)
            db.flush()
        db.add(WatchlistStock(user_id=user_id, stock_id=st.id))
    pref.watchlist_seeded = True
    db.commit()


@router.get("/watchlist")
def get_watchlist(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    entries = db.scalars(
        select(WatchlistStock)
        .options(joinedload(WatchlistStock.stock).joinedload(Stock.sector))
        .where(WatchlistStock.user_id == user.id)
        .order_by(WatchlistStock.is_favorite.desc(), WatchlistStock.added_at)
    ).all()
    if _uses_psx_lens():
        if not entries:
            return {
                "items": [],
                "unavailable_symbols": [],
                "data_source": provider.source,
                "account": user.email,
                "last_updated": None,
                "freshness_status": "DELAYED",
                "cache_status": "HIT",
            }
        entry_symbols = [entry.stock.symbol.upper() for entry in entries]
        try:
            quotes_resp = provider.batch_quotes(entry_symbols)
        except (DataUnavailable, ProviderUnavailable) as error:
            record_job_status(db, JOB_LIVE_PRICE, status="degraded", success=False, detail=str(error))
            fallback = load_market_snapshot(db, SNAPSHOT_QUOTES) or load_market_snapshot(db, SNAPSHOT_OVERVIEW)
            raw_items = (
                fallback.get("items")
                if isinstance(fallback, dict) and isinstance(fallback.get("items"), list)
                else (fallback.get("stocks", []) if isinstance(fallback, dict) else [])
            )
            by_fb = {
                str(it.get("symbol", "")).upper(): it
                for it in raw_items
                if isinstance(it, dict) and it.get("symbol")
            }
            if not by_fb and not any(entry.stock.price for entry in entries):
                raise HTTPException(status_code=503, detail=str(error)) from error
            items = []
            for entry in entries:
                symbol = entry.stock.symbol.upper()
                base_row = _stock_dict(entry.stock)
                fb_row = by_fb.get(symbol)
                merged = {**base_row, **(fb_row or {})}
                items.append({
                    **merged,
                    "name": entry.stock.name or symbol,
                    "sector": entry.stock.sector.name if entry.stock.sector else "Unknown",
                    "freshness_status": "UNAVAILABLE",
                    "data_source_unavailable": True,
                    "is_favorite": bool(entry.is_favorite),
                })
            return {
                "items": items,
                "unavailable_symbols": [e.stock.symbol.upper() for e in entries],
                "data_source": provider.source,
                "account": user.email,
                "last_updated": (fallback or {}).get("last_updated"),
                "freshness_status": "UNAVAILABLE",
                "data_source_unavailable": True,
                "cache_status": "DB_FALLBACK",
            }

        by_symbol = {item["symbol"].upper(): item for item in quotes_resp.get("items", [])}
        items = []
        unavailable_symbols = []
        for entry in entries:
            symbol = entry.stock.symbol.upper()
            base_row = _stock_dict(entry.stock)
            quote_row = by_symbol.get(symbol)
            if quote_row is not None:
                merged = {
                    **base_row,
                    **quote_row,
                    "name": entry.stock.name or symbol,
                    "sector": entry.stock.sector.name if entry.stock.sector else "Unknown",
                    "is_favorite": bool(entry.is_favorite),
                }
                items.append(merged)
            else:
                # Never silently delete/hide a user's saved watchlist stock if live quote is missing
                unavailable_symbols.append(symbol)
                items.append({
                    **base_row,
                    "freshness_status": "UNAVAILABLE",
                    "is_favorite": bool(entry.is_favorite),
                })
        return {
            "items": items,
            "unavailable_symbols": unavailable_symbols,
            "data_source": provider.source,
            "account": user.email,
            "last_updated": quotes_resp.get("last_updated"),
            "freshness_status": quotes_resp.get("freshness_status"),
            "cache_status": quotes_resp.get("cache_status"),
        }

    stocks = [entry.stock for entry in entries]
    last_updated = _latest_updated(stocks)
    freshness_status = "DEMO" if last_updated is None else "STALE"
    if last_updated is not None:
        updated_at = datetime.fromisoformat(last_updated)
        age = (datetime.now(timezone.utc) - updated_at).total_seconds()
        freshness_status = "STALE" if age > market_data_config.freshness_cache_ttl else "FRESH"
    return {
        "items": [{**_stock_dict(entry.stock), "is_favorite": bool(entry.is_favorite)} for entry in entries],
        "data_source": provider.source,
        "account": user.email,
        "last_updated": last_updated,
        "freshness_status": freshness_status,
        "cache_status": "BYPASS",
    }


@router.post("/watchlist", status_code=201)
def add_watchlist(
    payload: WatchlistInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    normalized = payload.symbol.strip().upper()
    if _uses_psx_lens():
        try:
            stock_data = provider.stock_detail(normalized)
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {normalized} was not found.") from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        stock = _persist_provider_stock(db, stock_data)
        existing = db.scalar(
            select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == stock.id)
        )
        if existing:
            raise HTTPException(status_code=409, detail=f"{stock.symbol} is already in your watchlist.")
        db.add(WatchlistStock(user_id=user.id, stock_id=stock.id))
        _commit_with_log(db, f"add watchlist {stock.symbol}", user.id)
        return {
            "message": f"{stock.symbol} added to watchlist.",
            "symbol": stock.symbol,
            "stock": {**stock_data, "is_favorite": False},
        }

    stock = db.scalar(select(Stock).where(Stock.symbol == normalized))
    if stock is None:
        raise HTTPException(status_code=404, detail=f"Stock symbol {normalized} was not found.")
    existing = db.scalar(
        select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == stock.id)
    )
    if existing:
        raise HTTPException(status_code=409, detail=f"{stock.symbol} is already in your watchlist.")
    db.add(WatchlistStock(user_id=user.id, stock_id=stock.id))
    _commit_with_log(db, f"add watchlist {stock.symbol}", user.id)
    return {
        "message": f"{stock.symbol} added to watchlist.",
        "symbol": stock.symbol,
        "stock": {**_stock_dict(stock), "is_favorite": False},
    }


class WatchlistFavoriteInput(BaseModel):
    is_favorite: bool | None = None


@router.patch("/watchlist/{symbol}/favorite")
def set_watchlist_favorite(
    symbol: str,
    payload: WatchlistFavoriteInput | None = Body(default=None),
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    normalized = symbol.upper()
    stock = db.scalar(select(Stock).where(Stock.symbol == normalized))
    if stock is None:
        raise HTTPException(status_code=404, detail=f"Stock symbol {normalized} was not found.")
    entry = db.scalar(
        select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == stock.id)
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{stock.symbol} is not in your watchlist.")
    next_value = payload.is_favorite if (payload is not None and payload.is_favorite is not None) else not bool(entry.is_favorite)
    entry.is_favorite = bool(next_value)

    pref = get_or_create_preference(db, user.id)
    fav_stocks = set(normalize_symbol_list(safe_json_loads(pref.favorite_stocks_json, [])))
    if entry.is_favorite:
        fav_stocks.add(normalized)
    else:
        fav_stocks.discard(normalized)
    pref.favorite_stocks_json = json.dumps(sorted(fav_stocks))
    pref.updated_at = utc_now()

    _commit_with_log(db, f"toggle watchlist favorite {stock.symbol}", user.id)
    return {
        "symbol": stock.symbol,
        "is_favorite": bool(entry.is_favorite),
        "favorite_stocks": sorted(fav_stocks),
        "message": f"{stock.symbol} {'added to' if entry.is_favorite else 'removed from'} favourites.",
    }


@router.delete("/watchlist/{symbol}")
def remove_watchlist(
    symbol: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    stock = db.scalar(select(Stock).where(Stock.symbol == symbol.upper()))
    if stock is None:
        raise HTTPException(status_code=404, detail=f"Stock symbol {symbol.upper()} was not found.")
    entry = db.scalar(
        select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == stock.id)
    )
    if entry is None:
        raise HTTPException(status_code=404, detail=f"{stock.symbol} is not in your watchlist.")
    db.delete(entry)
    _commit_with_log(db, f"remove watchlist {stock.symbol}", user.id)
    return {"message": f"{stock.symbol} removed from watchlist."}


@router.get("/portfolio")
def get_portfolio(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    holdings = db.scalars(
        select(PortfolioHolding)
        .options(joinedload(PortfolioHolding.stock).joinedload(Stock.sector))
        .where(PortfolioHolding.user_id == user.id)
        .order_by(PortfolioHolding.id)
    ).all()
    if _uses_psx_lens():
        try:
            items = []
            for holding in holdings:
                stock = provider.stock_detail(holding.stock.symbol)
                items.append({
                    **stock,
                    "shares": holding.shares,
                    "average_cost": holding.average_cost,
                    "invested": round(holding.shares * holding.average_cost, 2),
                    "current_value": round(holding.shares * stock["price"], 2),
                })
        except (DataUnavailable, ProviderNotFound) as error:
            raise HTTPException(status_code=503, detail="A current portfolio quote is unavailable.") from error
        invested = sum(item["invested"] for item in items)
        current_value = sum(item["current_value"] for item in items)
        updated_times = [item["updated_at"] for item in items if item.get("updated_at")]
        return {
            "items": items,
            "invested": invested,
            "current_value": current_value,
            "return_pct": round((current_value / invested - 1) * 100, 2) if invested else 0,
            "data_source": provider.source,
            "last_updated": max(updated_times) if updated_times else None,
            "freshness_status": (
                "DATA UNAVAILABLE" if not items
                else "STALE" if any(item["freshness_status"] == "STALE" for item in items)
                else "DELAYED"
            ),
        }

    items = [{
        **_stock_dict(holding.stock),
        "shares": holding.shares,
        "average_cost": holding.average_cost,
        "invested": round(holding.shares * holding.average_cost, 2),
        "current_value": round(holding.shares * holding.stock.price, 2),
    } for holding in holdings]
    invested = sum(item["invested"] for item in items)
    current_value = sum(item["current_value"] for item in items)
    return {
        "items": items,
        "invested": invested,
        "current_value": current_value,
        "return_pct": round((current_value / invested - 1) * 100, 2) if invested else 0,
        "data_source": provider.source,
    }


@router.post("/portfolio", status_code=201)
def add_holding(
    payload: HoldingInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    if _uses_psx_lens():
        try:
            stock_data = provider.stock_detail(payload.symbol.upper())
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {payload.symbol.upper()} was not found.") from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error
        stock = _persist_provider_stock(db, stock_data)
        holding = db.scalar(
            select(PortfolioHolding).where(PortfolioHolding.user_id == user.id, PortfolioHolding.stock_id == stock.id)
        )
        if holding:
            shares = holding.shares + payload.shares
            holding.average_cost = (
                holding.shares * holding.average_cost + payload.shares * payload.average_cost
            ) / shares
            holding.shares = shares
        else:
            db.add(PortfolioHolding(
                user_id=user.id,
                stock_id=stock.id,
                shares=payload.shares,
                average_cost=payload.average_cost,
            ))
        _commit_with_log(db, f"save portfolio holding {stock.symbol}", user.id)
        return {"message": f"{stock.symbol} holding saved."}

    stock = db.scalar(select(Stock).where(Stock.symbol == payload.symbol.upper()))
    if stock is None:
        raise HTTPException(status_code=404, detail=f"Stock symbol {payload.symbol.upper()} was not found.")
    holding = db.scalar(
        select(PortfolioHolding).where(PortfolioHolding.user_id == user.id, PortfolioHolding.stock_id == stock.id)
    )
    if holding:
        shares = holding.shares + payload.shares
        holding.average_cost = (holding.shares * holding.average_cost + payload.shares * payload.average_cost) / shares
        holding.shares = shares
    else:
        db.add(PortfolioHolding(
            user_id=user.id,
            stock_id=stock.id,
            shares=payload.shares,
            average_cost=payload.average_cost,
        ))
    _commit_with_log(db, f"save portfolio holding {stock.symbol}", user.id)
    return {"message": f"{stock.symbol} holding saved."}


@router.delete("/portfolio/{symbol}")
def remove_holding(
    symbol: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    stock = db.scalar(select(Stock).where(Stock.symbol == symbol.upper()))
    holding = db.scalar(
        select(PortfolioHolding).where(PortfolioHolding.user_id == user.id, PortfolioHolding.stock_id == stock.id)
    ) if stock else None
    if holding is None:
        raise HTTPException(status_code=404, detail=f"{symbol.upper()} is not in your portfolio.")
    db.delete(holding)
    _commit_with_log(db, f"remove portfolio holding {symbol.upper()}", user.id)
    return {"message": f"{symbol.upper()} removed from portfolio."}


def _user_db_favorite_stocks(db: Session, user_id: int) -> list[str]:
    rows = db.scalars(
        select(WatchlistStock)
        .options(joinedload(WatchlistStock.stock))
        .where(WatchlistStock.user_id == user_id, WatchlistStock.is_favorite.is_(True))
    ).all()
    return [row.stock.symbol.upper() for row in rows if row.stock is not None]


@router.get("/preferences")
def get_preferences(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    db_favs = _user_db_favorite_stocks(db, user.id)
    payload = build_migrated_preference_payload(pref, db_favs)
    payload["storage_backend"] = storage_backend_label()
    payload["storage_persistent"] = not is_ephemeral_storage()
    payload["account"] = user.email
    return payload


@router.put("/preferences")
def save_preferences(
    payload: PreferenceInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)

    if payload.currency is not None:
        pref.currency = payload.currency
    if payload.email_alerts is not None:
        pref.email_alerts = payload.email_alerts

    if payload.chart_settings is not None:
        existing_chart = safe_json_loads(pref.chart_settings, {})
        incoming_chart = safe_json_loads(payload.chart_settings, {})
        if isinstance(existing_chart, dict) and isinstance(incoming_chart, dict) and incoming_chart:
            sanitized_chart = {
                k: v for k, v in incoming_chart.items() if k not in {"favoriteSectors", "lastSector"}
            }
            merged_chart = {**existing_chart, **sanitized_chart}
            existing_ver = existing_chart.get("settingsVersion")
            incoming_ver = sanitized_chart.get("settingsVersion")
            merged_chart["settingsVersion"] = max(
                CURRENT_SETTINGS_VERSION,
                int(existing_ver) if isinstance(existing_ver, (int, float)) else CURRENT_SETTINGS_VERSION,
                int(incoming_ver) if isinstance(incoming_ver, (int, float)) else CURRENT_SETTINGS_VERSION,
            )
            pref.chart_settings = json.dumps(merged_chart)
        else:
            pref.chart_settings = payload.chart_settings

    if payload.favorite_sectors is not None:
        clean_secs = normalize_string_list(payload.favorite_sectors)
        pref.favorite_sectors_json = json.dumps(clean_secs)
        existing_chart = safe_json_loads(pref.chart_settings, {})
        if isinstance(existing_chart, dict) and "favoriteSectors" in existing_chart:
            existing_chart.pop("favoriteSectors", None)
            pref.chart_settings = json.dumps(existing_chart)

    if payload.favorite_stocks is not None:
        clean_syms = normalize_symbol_list(payload.favorite_stocks)
        pref.favorite_stocks_json = json.dumps(clean_syms)
        fav_set = set(clean_syms)
        wl_rows = db.scalars(
            select(WatchlistStock).options(joinedload(WatchlistStock.stock)).where(WatchlistStock.user_id == user.id)
        ).all()
        for wl in wl_rows:
            if wl.stock:
                wl.is_favorite = wl.stock.symbol.upper() in fav_set

    if payload.sector_returns_settings is not None:
        existing_sr = migrate_fill_missing(safe_json_loads(pref.sector_returns_json, {}), DEFAULT_SECTOR_RETURNS_SETTINGS)
        merged_sr = {**existing_sr, **payload.sector_returns_settings, "settingsVersion": CURRENT_SETTINGS_VERSION}
        pref.sector_returns_json = json.dumps(merged_sr)

    if payload.app_settings is not None:
        existing_app = migrate_fill_missing(safe_json_loads(pref.app_settings_json, {}), DEFAULT_APP_SETTINGS)
        merged_app = {**existing_app, **payload.app_settings, "settingsVersion": CURRENT_SETTINGS_VERSION}
        pref.app_settings_json = json.dumps(merged_app)

    if payload.screener_results is not None:
        pref.screener_results_json = json.dumps(payload.screener_results)

    pref.settings_version = CURRENT_SETTINGS_VERSION
    pref.updated_at = utc_now()
    _commit_with_log(db, "save preferences", user.id)
    db_favs = _user_db_favorite_stocks(db, user.id)
    out = build_migrated_preference_payload(pref, db_favs)
    out["message"] = "Preferences saved."
    out["storage_backend"] = storage_backend_label()
    out["storage_persistent"] = not is_ephemeral_storage()
    return out


@router.get("/favorites")
def get_favorites(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    db_favs = _user_db_favorite_stocks(db, user.id)
    payload = build_migrated_preference_payload(pref, db_favs)
    return {
        "favorite_sectors": payload["favorite_sectors"],
        "favorite_stocks": payload["favorite_stocks"],
        "updated_at": payload["updated_at"],
    }


@router.put("/favorites/sectors")
def toggle_favorite_sector(
    payload: FavoriteSectorInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    sector_name = payload.sector.strip()
    existing_chart = safe_json_loads(pref.chart_settings, {})
    current = normalize_string_list(
        safe_json_loads(pref.favorite_sectors_json, []) or existing_chart.get("favoriteSectors", [])
    )
    currently_fav = sector_name in current
    next_fav = payload.is_favorite if payload.is_favorite is not None else not currently_fav
    if next_fav and sector_name not in current:
        current.append(sector_name)
    elif not next_fav:
        current = [s for s in current if s != sector_name]
    pref.favorite_sectors_json = json.dumps(current)
    if isinstance(existing_chart, dict) and "favoriteSectors" in existing_chart:
        existing_chart.pop("favoriteSectors", None)
        pref.chart_settings = json.dumps(existing_chart)
    pref.updated_at = utc_now()
    _commit_with_log(db, f"toggle favorite sector {sector_name}", user.id)
    return {
        "sector": sector_name,
        "is_favorite": sector_name in current,
        "favorite_sectors": current,
        "message": f"{sector_name} {'starred' if sector_name in current else 'unstarred'}.",
    }


@router.put("/favorites/stocks")
def toggle_favorite_stock(
    payload: FavoriteStockInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    symbol = payload.symbol.strip().upper()
    current = normalize_symbol_list(
        list(set(safe_json_loads(pref.favorite_stocks_json, [])) | set(_user_db_favorite_stocks(db, user.id)))
    )
    currently_fav = symbol in current
    next_fav = payload.is_favorite if payload.is_favorite is not None else not currently_fav
    if next_fav and symbol not in current:
        current.append(symbol)
    elif not next_fav:
        current = [s for s in current if s != symbol]
    pref.favorite_stocks_json = json.dumps(sorted(current))
    pref.updated_at = utc_now()

    stock = db.scalar(select(Stock).where(Stock.symbol == symbol))
    if stock is not None:
        wl_entry = db.scalar(
            select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == stock.id)
        )
        if wl_entry is not None:
            wl_entry.is_favorite = next_fav

    _commit_with_log(db, f"toggle favorite stock {symbol}", user.id)
    return {
        "symbol": symbol,
        "is_favorite": next_fav,
        "favorite_stocks": sorted(current),
        "message": f"{symbol} {'starred' if next_fav else 'removed from favourites'}.",
    }


@router.get("/sector-returns/settings")
def get_sector_returns_settings(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    scr = get_or_create_screener_setting(db, user.id)
    sr_data = migrate_fill_missing(safe_json_loads(pref.sector_returns_json, {}), DEFAULT_SECTOR_RETURNS_SETTINGS)
    scr_data = safe_json_loads(scr.settings_json, {})
    if "sectorReturnsKingsOnly" in scr_data and "updatedAt" not in sr_data:
        val = scr_data["sectorReturnsKingsOnly"]
        sr_data["kingsOnly"] = val if isinstance(val, bool) else str(val).lower() != "false"
    if scr_data.get("sectorReturnsTopN") in {"3", "5", "all"} and "updatedAt" not in sr_data:
        sr_data["topN"] = scr_data["sectorReturnsTopN"]
    return {"settings": sr_data, "settings_version": CURRENT_SETTINGS_VERSION}


@router.put("/sector-returns/settings")
def save_sector_returns_settings(
    payload: SectorReturnsSettingsInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    sr_data = migrate_fill_missing(safe_json_loads(pref.sector_returns_json, {}), DEFAULT_SECTOR_RETURNS_SETTINGS)
    if payload.kingsOnly is not None:
        sr_data["kingsOnly"] = bool(payload.kingsOnly)
    if payload.topN is not None:
        sr_data["topN"] = payload.topN
    sr_data["updatedAt"] = payload.updatedAt or int(datetime.now(timezone.utc).timestamp() * 1000)
    sr_data["settingsVersion"] = CURRENT_SETTINGS_VERSION
    pref.sector_returns_json = json.dumps(sr_data)
    pref.updated_at = utc_now()
    _commit_with_log(db, "save sector returns settings", user.id)
    return {"settings": sr_data, "message": "Sector returns settings saved."}


def _group_dict(group: WatchlistGroup) -> dict:
    return {
        "id": group.id,
        "name": group.name,
        "sort_order": group.sort_order,
        "symbols": [item.symbol.upper() for item in sorted(group.items, key=lambda it: it.added_at)],
        "created_at": _utc_iso(group.created_at),
    }


@router.get("/watchlist/groups")
def get_watchlist_groups(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    groups = db.scalars(
        select(WatchlistGroup)
        .options(joinedload(WatchlistGroup.items))
        .where(WatchlistGroup.user_id == user.id)
        .order_by(WatchlistGroup.sort_order, WatchlistGroup.id)
    ).unique().all()
    return {"items": [_group_dict(g) for g in groups]}


@router.post("/watchlist/groups", status_code=201)
def create_watchlist_group(
    payload: WatchlistGroupCreate,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=422, detail="Group name is required.")
    existing = db.scalar(
        select(WatchlistGroup).where(WatchlistGroup.user_id == user.id, WatchlistGroup.name == name)
    )
    if existing is not None:
        raise HTTPException(status_code=409, detail=f"Group '{name}' already exists.")
    max_order = db.scalar(select(func.max(WatchlistGroup.sort_order)).where(WatchlistGroup.user_id == user.id)) or 0
    group = WatchlistGroup(user_id=user.id, name=name, sort_order=max_order + 1)
    db.add(group)
    db.flush()
    for sym in normalize_symbol_list(payload.symbols):
        db.add(WatchlistGroupItem(group_id=group.id, symbol=sym))
    _commit_with_log(db, f"create watchlist group {name}", user.id)
    db.refresh(group)
    return {"item": _group_dict(group), "message": f"Watchlist group '{name}' created."}


@router.patch("/watchlist/groups/{group_id}")
def update_watchlist_group(
    group_id: int,
    payload: WatchlistGroupUpdate,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    group = db.scalar(
        select(WatchlistGroup)
        .options(joinedload(WatchlistGroup.items))
        .where(WatchlistGroup.id == group_id, WatchlistGroup.user_id == user.id)
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Watchlist group not found.")
    if payload.name is not None and payload.name.strip():
        next_name = payload.name.strip()
        if next_name != group.name:
            conflict = db.scalar(
                select(WatchlistGroup).where(
                    WatchlistGroup.user_id == user.id,
                    WatchlistGroup.name == next_name,
                    WatchlistGroup.id != group.id,
                )
            )
            if conflict is not None:
                raise HTTPException(status_code=409, detail=f"Group '{next_name}' already exists.")
        group.name = next_name
    if payload.symbols is not None:
        wanted = normalize_symbol_list(payload.symbols)
        existing_by_sym = {it.symbol.upper(): it for it in group.items}
        for sym, it in list(existing_by_sym.items()):
            if sym not in wanted:
                db.delete(it)
        for sym in wanted:
            if sym not in existing_by_sym:
                db.add(WatchlistGroupItem(group_id=group.id, symbol=sym))
    _commit_with_log(db, f"update watchlist group {group_id}", user.id)
    db.refresh(group)
    return {"item": _group_dict(group), "message": "Watchlist group updated."}


@router.delete("/watchlist/groups/{group_id}")
def delete_watchlist_group(
    group_id: int,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    group = db.scalar(select(WatchlistGroup).where(WatchlistGroup.id == group_id, WatchlistGroup.user_id == user.id))
    if group is None:
        raise HTTPException(status_code=404, detail="Watchlist group not found.")
    name = group.name
    db.delete(group)
    _commit_with_log(db, f"delete watchlist group {group_id}", user.id)
    return {"message": f"Watchlist group '{name}' deleted."}


@router.post("/watchlist/groups/{group_id}/stocks", status_code=201)
def add_stock_to_watchlist_group(
    group_id: int,
    payload: WatchlistInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    group = db.scalar(
        select(WatchlistGroup)
        .options(joinedload(WatchlistGroup.items))
        .where(WatchlistGroup.id == group_id, WatchlistGroup.user_id == user.id)
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Watchlist group not found.")
    symbol = payload.symbol.strip().upper()
    if not any(it.symbol.upper() == symbol for it in group.items):
        db.add(WatchlistGroupItem(group_id=group.id, symbol=symbol))
        _commit_with_log(db, f"add {symbol} to watchlist group {group_id}", user.id)
        db.refresh(group)
    return {"item": _group_dict(group), "message": f"{symbol} added to {group.name}."}


@router.delete("/watchlist/groups/{group_id}/stocks/{symbol}")
def remove_stock_from_watchlist_group(
    group_id: int,
    symbol: str,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    group = db.scalar(
        select(WatchlistGroup)
        .options(joinedload(WatchlistGroup.items))
        .where(WatchlistGroup.id == group_id, WatchlistGroup.user_id == user.id)
    )
    if group is None:
        raise HTTPException(status_code=404, detail="Watchlist group not found.")
    normalized = symbol.strip().upper()
    item = next((it for it in group.items if it.symbol.upper() == normalized), None)
    if item is not None:
        db.delete(item)
        _commit_with_log(db, f"remove {normalized} from watchlist group {group_id}", user.id)
        db.refresh(group)
    return {"item": _group_dict(group), "message": f"{normalized} removed from {group.name}."}


def _alert_dict(alert: PriceAlert) -> dict:
    return {
        "id": alert.id,
        "symbol": alert.symbol.upper(),
        "condition": alert.condition,
        "target_price": alert.target_price,
        "note": alert.note,
        "is_active": bool(alert.is_active),
        "created_at": _utc_iso(alert.created_at),
    }


@router.get("/alerts")
def get_price_alerts(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    rows = db.scalars(
        select(PriceAlert).where(PriceAlert.user_id == user.id).order_by(PriceAlert.created_at.desc(), PriceAlert.id.desc())
    ).all()
    return {"items": [_alert_dict(a) for a in rows]}


@router.post("/alerts", status_code=201)
def create_price_alert(
    payload: PriceAlertCreate,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    alert = PriceAlert(
        user_id=user.id,
        symbol=payload.symbol.strip().upper(),
        condition=payload.condition,
        target_price=float(payload.target_price),
        note=payload.note.strip() if payload.note else None,
        is_active=True,
    )
    db.add(alert)
    _commit_with_log(db, f"create alert {alert.symbol}", user.id)
    db.refresh(alert)
    return {"item": _alert_dict(alert), "message": f"Price alert saved for {alert.symbol}."}


@router.patch("/alerts/{alert_id}")
def update_price_alert(
    alert_id: int,
    payload: PriceAlertUpdate,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    alert = db.scalar(select(PriceAlert).where(PriceAlert.id == alert_id, PriceAlert.user_id == user.id))
    if alert is None:
        raise HTTPException(status_code=404, detail="Price alert not found.")
    if payload.condition is not None:
        alert.condition = payload.condition
    if payload.target_price is not None:
        alert.target_price = float(payload.target_price)
    if payload.note is not None:
        alert.note = payload.note.strip() or None
    if payload.is_active is not None:
        alert.is_active = bool(payload.is_active)
    _commit_with_log(db, f"update alert {alert_id}", user.id)
    db.refresh(alert)
    return {"item": _alert_dict(alert), "message": "Price alert updated."}


@router.delete("/alerts/{alert_id}")
def delete_price_alert(
    alert_id: int,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    alert = db.scalar(select(PriceAlert).where(PriceAlert.id == alert_id, PriceAlert.user_id == user.id))
    if alert is None:
        raise HTTPException(status_code=404, detail="Price alert not found.")
    db.delete(alert)
    _commit_with_log(db, f"delete alert {alert_id}", user.id)
    return {"message": "Price alert deleted."}


class ChartDrawingDocumentInput(BaseModel):
    drawings: list[dict[str, Any]] = Field(max_length=500)
    hidden: bool = False


@router.get("/chart/drawings/{symbol}")
def get_chart_drawings(
    symbol: str,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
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
    return {"symbol": normalized, **document, "updated_at": _utc_iso(row.updated_at)}


@router.put("/chart/drawings/{symbol}")
def save_chart_drawings(
    symbol: str,
    payload: ChartDrawingDocumentInput,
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
    db.commit()
    db.refresh(row)
    return {
        "symbol": normalized,
        "drawings": payload.drawings,
        "hidden": payload.hidden,
        "updated_at": _utc_iso(row.updated_at),
    }


@router.get("/user/export")
def export_user_data(
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    scr = get_or_create_screener_setting(db, user.id)
    wl_rows = db.scalars(
        select(WatchlistStock)
        .options(joinedload(WatchlistStock.stock))
        .where(WatchlistStock.user_id == user.id)
        .order_by(WatchlistStock.added_at)
    ).all()
    groups = db.scalars(
        select(WatchlistGroup)
        .options(joinedload(WatchlistGroup.items))
        .where(WatchlistGroup.user_id == user.id)
        .order_by(WatchlistGroup.sort_order, WatchlistGroup.id)
    ).unique().all()
    alerts = db.scalars(
        select(PriceAlert).where(PriceAlert.user_id == user.id).order_by(PriceAlert.id)
    ).all()
    holdings = db.scalars(
        select(PortfolioHolding).options(joinedload(PortfolioHolding.stock)).where(PortfolioHolding.user_id == user.id)
    ).all()
    notes = db.scalars(
        select(StockNote).where(StockNote.user_id == user.id).order_by(StockNote.symbol)
    ).all()
    drawings = db.scalars(
        select(ChartDrawingDocument)
        .where(ChartDrawingDocument.user_id == user.id)
        .order_by(ChartDrawingDocument.symbol)
    ).all()
    db_favs = [w.stock.symbol.upper() for w in wl_rows if w.stock and w.is_favorite]
    pref_payload = build_migrated_preference_payload(pref, db_favs)
    return {
        "settings_version": CURRENT_SETTINGS_VERSION,
        "exported_at": _utc_iso(utc_now()),
        "account": user.email,
        "preferences": {
            "currency": pref_payload["currency"],
            "email_alerts": pref_payload["email_alerts"],
        },
        "chart_settings": safe_json_loads(pref_payload["chart_settings"], {}),
        "screener_settings": safe_json_loads(scr.settings_json, {}),
        "sector_returns_settings": pref_payload["sector_returns_settings"],
        "app_settings": pref_payload["app_settings"],
        "favorite_sectors": pref_payload["favorite_sectors"],
        "favorite_stocks": pref_payload["favorite_stocks"],
        "watchlist": [
            {"symbol": w.stock.symbol.upper(), "is_favorite": bool(w.is_favorite)}
            for w in wl_rows if w.stock
        ],
        "watchlist_groups": [_group_dict(g) for g in groups],
        "price_alerts": [_alert_dict(a) for a in alerts],
        "portfolio": [
            {"symbol": h.stock.symbol.upper(), "shares": h.shares, "average_cost": h.average_cost}
            for h in holdings if h.stock
        ],
        "stock_notes": [
            {"symbol": note.symbol.upper(), "text": note.text, "updated_at": _utc_iso(note.updated_at)}
            for note in notes
        ],
        "chart_drawings": [
            {"symbol": drawing.symbol.upper(), **json.loads(drawing.document_json)}
            for drawing in drawings
        ],
    }


@router.post("/user/import")
def import_user_data(
    payload: UserImportPayload,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    pref = get_or_create_preference(db, user.id)
    scr = get_or_create_screener_setting(db, user.id)

    if isinstance(payload.preferences, dict):
        if payload.preferences.get("currency") in {"PKR", "USD"}:
            pref.currency = payload.preferences["currency"]
        if isinstance(payload.preferences.get("email_alerts"), bool):
            pref.email_alerts = payload.preferences["email_alerts"]

    if payload.chart_settings is not None:
        existing_chart = safe_json_loads(pref.chart_settings, {})
        incoming_chart = (
            payload.chart_settings
            if isinstance(payload.chart_settings, dict)
            else safe_json_loads(payload.chart_settings, {})
        )
        if isinstance(incoming_chart, dict):
            pref.chart_settings = json.dumps({**existing_chart, **incoming_chart, "settingsVersion": CURRENT_SETTINGS_VERSION})

    if isinstance(payload.screener_settings, dict):
        existing_scr = safe_json_loads(scr.settings_json, {})
        scr.settings_json = json.dumps({**existing_scr, **payload.screener_settings, "settingsVersion": CURRENT_SETTINGS_VERSION})
        scr.updated_at = utc_now()

    if isinstance(payload.sector_returns_settings, dict):
        existing_sr = migrate_fill_missing(safe_json_loads(pref.sector_returns_json, {}), DEFAULT_SECTOR_RETURNS_SETTINGS)
        pref.sector_returns_json = json.dumps({**existing_sr, **payload.sector_returns_settings, "settingsVersion": CURRENT_SETTINGS_VERSION})

    if isinstance(payload.app_settings, dict):
        existing_app = migrate_fill_missing(safe_json_loads(pref.app_settings_json, {}), DEFAULT_APP_SETTINGS)
        pref.app_settings_json = json.dumps({**existing_app, **payload.app_settings, "settingsVersion": CURRENT_SETTINGS_VERSION})

    if payload.favorite_sectors is not None:
        merged_sectors = normalize_string_list([
            *safe_json_loads(pref.favorite_sectors_json, []),
            *payload.favorite_sectors,
        ])
        pref.favorite_sectors_json = json.dumps(merged_sectors)
        chart_dict = safe_json_loads(pref.chart_settings, {})
        chart_dict["favoriteSectors"] = merged_sectors
        pref.chart_settings = json.dumps(chart_dict)

    fav_stock_set = set(normalize_symbol_list(safe_json_loads(pref.favorite_stocks_json, [])))
    if payload.favorite_stocks is not None:
        fav_stock_set.update(normalize_symbol_list(payload.favorite_stocks))

    if payload.watchlist is not None:
        pref.watchlist_seeded = True
        seen_watchlist_symbols: set[str] = set()
        for entry in payload.watchlist:
            if isinstance(entry, str):
                sym, is_fav = entry.strip().upper(), False
            elif isinstance(entry, dict) and isinstance(entry.get("symbol"), str):
                sym = entry["symbol"].strip().upper()
                is_fav = bool(entry.get("is_favorite"))
            else:
                continue
            if not sym:
                continue
            if is_fav:
                fav_stock_set.add(sym)
            if sym in seen_watchlist_symbols:
                continue
            seen_watchlist_symbols.add(sym)
            st = db.scalar(select(Stock).where(Stock.symbol == sym))
            if st is None and _uses_psx_lens():
                try:
                    st = _persist_provider_stock(db, provider.stock_detail(sym))
                except ProviderNotFound as error:
                    raise HTTPException(status_code=422, detail=f"Stock {sym} is not available in the market data source; backup was not imported.") from error
                except (DataUnavailable, ProviderUnavailable) as error:
                    raise HTTPException(status_code=503, detail=f"Could not validate stock {sym}; backup was not imported.") from error
            if st is None:
                raise HTTPException(status_code=422, detail=f"Stock {sym} is not in this database; backup was not imported.")
            wl = db.scalar(select(WatchlistStock).where(WatchlistStock.user_id == user.id, WatchlistStock.stock_id == st.id))
            if wl is None:
                db.add(WatchlistStock(user_id=user.id, stock_id=st.id, is_favorite=(sym in fav_stock_set)))
            elif sym in fav_stock_set:
                wl.is_favorite = True

    pref.favorite_stocks_json = json.dumps(sorted(fav_stock_set))

    if payload.watchlist_groups is not None:
        for grp in payload.watchlist_groups:
            if not isinstance(grp, dict) or not isinstance(grp.get("name"), str):
                continue
            name = grp["name"].strip()
            if not name:
                continue
            existing_grp = db.scalar(
                select(WatchlistGroup).options(joinedload(WatchlistGroup.items)).where(WatchlistGroup.user_id == user.id, WatchlistGroup.name == name)
            )
            if existing_grp is None:
                existing_grp = WatchlistGroup(user_id=user.id, name=name)
                db.add(existing_grp)
                db.flush()
            existing_syms = {it.symbol.upper() for it in existing_grp.items}
            for sym in normalize_symbol_list(grp.get("symbols")):
                if sym not in existing_syms:
                    db.add(WatchlistGroupItem(group_id=existing_grp.id, symbol=sym))

    if payload.price_alerts is not None:
        existing_alerts = {
            (a.symbol.upper(), a.condition, a.target_price)
            for a in db.scalars(select(PriceAlert).where(PriceAlert.user_id == user.id)).all()
        }
        for al in payload.price_alerts:
            if not isinstance(al, dict) or not isinstance(al.get("symbol"), str):
                continue
            sym = al["symbol"].strip().upper()
            cond = al.get("condition") if al.get("condition") in {"above", "below"} else "above"
            try:
                price_val = float(al.get("target_price"))
            except (TypeError, ValueError):
                continue
            if not sym or not math.isfinite(price_val) or price_val <= 0 or (sym, cond, price_val) in existing_alerts:
                continue
            db.add(PriceAlert(
                user_id=user.id,
                symbol=sym,
                condition=cond,
                target_price=price_val,
                note=al.get("note") if isinstance(al.get("note"), str) else None,
                is_active=bool(al.get("is_active", True)),
            ))
            existing_alerts.add((sym, cond, price_val))

    if payload.portfolio is not None:
        seen_portfolio_symbols: set[str] = set()
        for holding in payload.portfolio:
            if not isinstance(holding, dict) or not isinstance(holding.get("symbol"), str):
                raise HTTPException(status_code=422, detail="A portfolio holding is invalid.")
            symbol = holding["symbol"].strip().upper()
            try:
                shares = float(holding.get("shares"))
                average_cost = float(holding.get("average_cost"))
            except (TypeError, ValueError) as error:
                raise HTTPException(status_code=422, detail=f"Portfolio holding {symbol} has invalid quantities.") from error
            if not symbol or not math.isfinite(shares) or not math.isfinite(average_cost) or shares <= 0 or average_cost <= 0:
                raise HTTPException(status_code=422, detail=f"Portfolio holding {symbol} has invalid quantities.")
            if symbol in seen_portfolio_symbols:
                continue
            seen_portfolio_symbols.add(symbol)
            stock = db.scalar(select(Stock).where(Stock.symbol == symbol))
            if stock is None and _uses_psx_lens():
                try:
                    stock = _persist_provider_stock(db, provider.stock_detail(symbol))
                except ProviderNotFound as error:
                    raise HTTPException(status_code=422, detail=f"Portfolio stock {symbol} is not in this market data source; no stock data was created.") from error
                except (DataUnavailable, ProviderUnavailable) as error:
                    raise HTTPException(status_code=503, detail=f"Could not validate portfolio stock {symbol}; backup was not imported.") from error
            if stock is None:
                raise HTTPException(status_code=422, detail=f"Portfolio stock {symbol} is not in this database; no stock data was created.")
            existing_holding = db.scalar(
                select(PortfolioHolding).where(
                    PortfolioHolding.user_id == user.id,
                    PortfolioHolding.stock_id == stock.id,
                )
            )
            if existing_holding is None:
                db.add(PortfolioHolding(
                    user_id=user.id,
                    stock_id=stock.id,
                    shares=shares,
                    average_cost=average_cost,
                ))

    if payload.stock_notes is not None:
        seen_note_symbols: set[str] = set()
        for note_data in payload.stock_notes:
            if not isinstance(note_data, dict) or not isinstance(note_data.get("symbol"), str):
                raise HTTPException(status_code=422, detail="A stock note is invalid.")
            symbol = note_data["symbol"].strip().upper()
            note_text = note_data.get("text")
            if not symbol or not isinstance(note_text, str) or len(note_text) > 500_000:
                raise HTTPException(status_code=422, detail=f"Stock note {symbol or '(unknown)'} is invalid.")
            if symbol in seen_note_symbols:
                continue
            seen_note_symbols.add(symbol)
            note = db.scalar(select(StockNote).where(StockNote.user_id == user.id, StockNote.symbol == symbol))
            if note is None:
                db.add(StockNote(user_id=user.id, symbol=symbol, text=note_text))

    if payload.chart_drawings is not None:
        seen_drawing_symbols: set[str] = set()
        for drawing_data in payload.chart_drawings:
            if not isinstance(drawing_data, dict) or not isinstance(drawing_data.get("symbol"), str):
                raise HTTPException(status_code=422, detail="A chart drawing document is invalid.")
            symbol = drawing_data["symbol"].strip().upper()
            drawings_list = drawing_data.get("drawings")
            hidden = drawing_data.get("hidden", False)
            if not symbol or not isinstance(drawings_list, list) or len(drawings_list) > 500 or not isinstance(hidden, bool):
                raise HTTPException(status_code=422, detail=f"Chart drawings for {symbol or '(unknown)'} are invalid.")
            if symbol in seen_drawing_symbols:
                continue
            seen_drawing_symbols.add(symbol)
            if not all(isinstance(drawing, dict) for drawing in drawings_list):
                raise HTTPException(status_code=422, detail=f"Chart drawings for {symbol} contain an invalid drawing.")
            try:
                document_json = json.dumps(
                    {"drawings": drawings_list, "hidden": hidden},
                    separators=(",", ":"),
                    allow_nan=False,
                )
            except (TypeError, ValueError) as error:
                raise HTTPException(status_code=422, detail=f"Chart drawings for {symbol} contain invalid values.") from error
            if len(document_json) > 2_000_000:
                raise HTTPException(status_code=413, detail=f"Chart drawings for {symbol} exceed the 2 MB limit.")
            document = db.scalar(
                select(ChartDrawingDocument).where(
                    ChartDrawingDocument.user_id == user.id,
                    ChartDrawingDocument.symbol == symbol,
                )
            )
            if document is None:
                db.add(ChartDrawingDocument(user_id=user.id, symbol=symbol, document_json=document_json))
            else:
                existing_document = json.loads(document.document_json)
                existing_items = existing_document.get("drawings", [])
                if not isinstance(existing_items, list):
                    raise HTTPException(status_code=500, detail=f"Saved chart drawings for {symbol} are invalid.")
                known_ids = {
                    item.get("id")
                    for item in existing_items
                    if isinstance(item, dict) and isinstance(item.get("id"), str)
                }
                combined = list(existing_items)
                for item in drawings_list:
                    if isinstance(item, dict) and isinstance(item.get("id"), str):
                        if item["id"] in known_ids:
                            continue
                        known_ids.add(item["id"])
                    combined.append(item)
                merged_json = json.dumps(
                    {
                        "drawings": combined,
                        "hidden": bool(existing_document.get("hidden", False)) or hidden,
                    },
                    separators=(",", ":"),
                    allow_nan=False,
                )
                if len(merged_json) > 2_000_000:
                    raise HTTPException(status_code=413, detail=f"Combined chart drawings for {symbol} exceed the 2 MB limit.")
                document.document_json = merged_json
                document.updated_at = utc_now()

    pref.settings_version = CURRENT_SETTINGS_VERSION
    pref.updated_at = utc_now()
    db.commit()
    return {"message": "User backup imported and merged successfully."}


@router.get("/news")
def news(symbol: str | None = None):
    if _uses_psx_lens():
        try:
            return provider.news(symbol.upper() if symbol else None)
        except ProviderNotFound as error:
            raise HTTPException(status_code=404, detail=f"Stock symbol {symbol.upper()} was not found.") from error
        except DataUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from error

    published = datetime.now(timezone.utc).isoformat()
    return {
        "items": [
            {"id": 1, "headline": "PSX market overview — demo headline", "summary": "Example market news content for the demonstration dashboard.", "published_at": published, "source": "DEMO"},
            {"id": 2, "headline": "Banking sector watch — demo headline", "summary": "Sample sector update. Connect a licensed news provider for current reporting.", "published_at": published, "source": "DEMO"},
            {"id": 3, "headline": "Energy market briefing — demo headline", "summary": "Illustrative news content only; this is not a current market report.", "published_at": published, "source": "DEMO"},
        ],
        "data_source": provider.source,
    }


class StockNoteInput(BaseModel):
    text: str = Field(default="", max_length=100_000)


@router.get("/stock-notes/{symbol}")
def get_stock_note(
    symbol: str,
    response: Response,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    _no_store(response)
    user = _get_user(db, credentials)
    normalized = symbol.strip().upper()
    row = db.scalar(
        select(StockNote).where(StockNote.user_id == user.id, StockNote.symbol == normalized)
    )
    if row is None:
        return {"symbol": normalized, "text": "", "updated_at": None}
    return {
        "symbol": normalized,
        "text": row.text or "",
        "updated_at": _utc_iso(row.updated_at),
    }


@router.put("/stock-notes/{symbol}")
def save_stock_note(
    symbol: str,
    payload: StockNoteInput,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
):
    user = _get_user(db, credentials)
    normalized = symbol.strip().upper()
    row = db.scalar(
        select(StockNote).where(StockNote.user_id == user.id, StockNote.symbol == normalized)
    )
    if row is None:
        row = StockNote(user_id=user.id, symbol=normalized, text=payload.text)
        db.add(row)
    else:
        row.text = payload.text
        row.updated_at = utc_now()
    _commit_with_log(db, f"save stock note {normalized}", user.id)
    db.refresh(row)
    return {
        "symbol": normalized,
        "text": row.text or "",
        "updated_at": _utc_iso(row.updated_at),
        "message": "Note saved.",
    }


def _require_cron_auth(
    path_label: str,
    authorization: str | None,
    x_cron_secret: str | None,
    secret: str | None,
) -> None:
    configured_secret = (os.getenv("CRON_SECRET") or "").strip()
    is_hosted = bool(os.getenv("VERCEL") or os.getenv("RENDER") or os.getenv("RAILWAY_ENVIRONMENT"))
    if is_hosted and not configured_secret:
        logger.error("Rejected %s request: CRON_SECRET is not configured in hosted environment.", path_label)
        raise HTTPException(status_code=401, detail="CRON_SECRET is not configured.")
    if configured_secret:
        auth_val = (authorization or "").strip()
        bearer_token = auth_val[7:].strip() if auth_val.lower().startswith("bearer ") else auth_val
        token = bearer_token or (x_cron_secret or "").strip() or (secret or "").strip()
        if not token or not secrets.compare_digest(token, configured_secret):
            logger.warning("Rejected unauthorized %s request.", path_label)
            raise HTTPException(status_code=401, detail="Invalid cron authorization.")


@router.api_route("/cron/intraday", methods=["GET", "POST"])
def cron_intraday_collect(
    response: Response,
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None),
    secret: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Scheduled intraday collector hook: captures live PSX quote+volume snapshots during market hours."""
    _no_store(response)
    _require_cron_auth("/api/cron/intraday", authorization, x_cron_secret, secret)
    if not market_data_config.is_market_open_now():
        record_job_status(
            db,
            JOB_INTRADAY_COLLECT,
            status="skipped",
            success=False,
            detail="Skipped: PSX market closed",
        )
        return {"status": "skipped", "reason": "market_closed", "ticks_inserted": 0}
    if not _uses_psx_lens():
        record_job_status(
            db,
            JOB_INTRADAY_COLLECT,
            status="skipped",
            success=False,
            detail="Skipped: non-live data provider configured",
        )
        return {"status": "skipped", "reason": "non_live_provider", "ticks_inserted": 0}
    payload = provider.batch_quotes(None)
    live_items = [
        item for item in payload.get("items", [])
        if isinstance(item, dict) and item.get("freshness_status") == "LIVE"
    ]
    source_dt = _parse_iso_utc(payload.get("last_updated"))
    inserted = (
        record_ticks_from_quotes(db, live_items, recorded_at=source_dt, min_interval_seconds=45)
        if live_items
        else 0
    )
    record_job_status(
        db,
        JOB_INTRADAY_COLLECT,
        status="ok",
        success=True,
        as_of=payload.get("last_updated"),
        detail=f"Scheduled collect: live_quotes={len(live_items)}, inserted={inserted}",
    )
    return {
        "status": "ok",
        "live_quotes": len(live_items),
        "ticks_inserted": inserted,
        "last_updated": payload.get("last_updated"),
    }


@router.api_route("/cron/daily", methods=["GET", "POST"])
def cron_daily_update(
    response: Response,
    authorization: str | None = Header(default=None),
    x_cron_secret: str | None = Header(default=None),
    secret: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    """Scheduled daily cloud job: DB keep-alive, idempotent EOD catch-up to DB, and sector returns refresh."""
    _no_store(response)
    _require_cron_auth("/api/cron/daily", authorization, x_cron_secret, secret)

    db.execute(select(1))
    keepalive_ts = utc_now_iso()
    record_job_status(
        db,
        JOB_DB_KEEPALIVE,
        status="ok",
        success=True,
        as_of=keepalive_ts[:10],
        detail="Scheduled DB keep-alive query completed",
    )

    if not _uses_psx_lens():
        sr_payload = get_sector_returns_payload(provider=None, db=db, force_refresh=True)
        h_last = get_db_history_last_date(db) or sr_payload.get("as_of")
        record_job_status(
            db,
            JOB_DAILY_UPDATE,
            status="ok",
            success=True,
            as_of=h_last,
            detail="Demo daily update completed",
        )
        return {
            "status": "ok",
            "data_source": provider.source,
            "database_keepalive_at": keepalive_ts,
            "daily_update_at": utc_now_iso(),
            "as_of": sr_payload.get("as_of"),
            "history_last_date": h_last,
            "sector_returns_as_of": sr_payload.get("as_of"),
            "stocks_updated": 0,
            "kse100_updated": False,
            "rows_inserted": 0,
            "errors": [],
        }

    cron_started = time.monotonic()
    errors: list[str] = []
    stocks_updated = 0
    latest_as_of: str | None = None
    catchup_res: dict[str, Any] = {
        "stocks_updated": 0,
        "kse100_updated": False,
        "rows_inserted": 0,
        "rows_updated": 0,
        "seeded_rows": 0,
        "history_last_date": None,
        "split_events": [],
        "errors": [],
    }

    try:
        overview_payload = provider.market_overview()
        latest_as_of = overview_payload.get("last_updated")
        save_market_snapshot(
            db,
            SNAPSHOT_OVERVIEW,
            overview_payload,
            as_of=latest_as_of,
            source=provider.source,
            record_price_job=True,
        )
    except Exception as err:
        logger.error("Cron overview snapshot failed: %s", err)
        errors.append(f"overview: {err}")

    try:
        quotes_payload = provider.batch_quotes(None)
        stocks_updated = len(quotes_payload.get("items") or [])
        latest_as_of = latest_as_of or quotes_payload.get("last_updated")
        save_market_snapshot(
            db,
            SNAPSHOT_QUOTES,
            quotes_payload,
            as_of=quotes_payload.get("last_updated"),
            source=provider.source,
            record_price_job=True,
        )
    except Exception as err:
        logger.error("Cron batch quotes snapshot failed: %s", err)
        errors.append(f"quotes: {err}")

    try:
        catalog_payload = provider.stocks("", None, 1000)
        save_market_snapshot(
            db,
            SNAPSHOT_STOCKS,
            catalog_payload,
            as_of=catalog_payload.get("last_updated"),
            source=provider.source,
        )
    except Exception as err:
        logger.error("Cron stocks catalog snapshot failed: %s", err)
        errors.append(f"stocks: {err}")

    overlay_doc: dict[str, Any] | None = load_market_snapshot(db, SNAPSHOT_SECTOR_RETURNS_LIVE)
    bundle: dict[str, Any] | None = None
    try:
        bundle = provider._market_bundle()
        if isinstance(bundle, dict):
            live_q, live_k = _extract_bundle_overlay(bundle)
            if live_q or live_k:
                overlay_doc = {
                    "quotes": live_q,
                    "kse100": live_k,
                    "as_of": (bundle.get("last_updated") or latest_as_of or keepalive_ts)[:10],
                }
                save_market_snapshot(
                    db,
                    SNAPSHOT_SECTOR_RETURNS_LIVE,
                    overlay_doc,
                    as_of=overlay_doc["as_of"],
                    source=provider.source,
                )
    except Exception as err:
        logger.error("Cron bundle overlay snapshot failed: %s", err)
        errors.append(f"bundle: {err}")

    try:
        catchup_res = run_eod_catchup(
            db,
            include_seed_if_empty=True,
            time_budget_seconds=7.0,
            sync_legacy_stocks=True,
        )
        if catchup_res.get("errors"):
            errors.extend(catchup_res["errors"])
            logger.error("Daily EOD catch-up reported errors: %s", "; ".join(catchup_res["errors"])[:450])
    except Exception as err:
        logger.exception("Daily EOD catch-up failed unexpectedly: %s", type(err).__name__)
        errors.append(f"eod_catchup: {type(err).__name__}: {err}")

    if isinstance(bundle, dict) and isinstance(bundle.get("stocks"), list):
        try:
            db_recent = None
            try:
                from ..models import SectorDailyClose
                from datetime import timedelta as _td

                cutoff_dt = (utc_now().date() - _td(days=45)).strftime("%Y-%m-%d")
                recent_rows = db.execute(
                    select(
                        SectorDailyClose.symbol,
                        SectorDailyClose.trade_date,
                        SectorDailyClose.close,
                        SectorDailyClose.volume,
                    )
                    .where(SectorDailyClose.symbol != "KSE100", SectorDailyClose.trade_date >= cutoff_dt)
                    .order_by(SectorDailyClose.symbol, SectorDailyClose.trade_date)
                ).all()
                tmp_recent: dict[str, list[tuple[str, float, int]]] = {}
                for sym_r, dt_r, cl_r, vol_r in recent_rows:
                    if cl_r and float(cl_r) > 0:
                        tmp_recent.setdefault(str(sym_r).upper(), []).append((str(dt_r)[:10], float(cl_r), int(vol_r or 0)))
                if tmp_recent:
                    db_recent = tmp_recent
            except Exception:
                db_recent = None
            remaining_budget = 23.0 - (time.monotonic() - cron_started)
            if remaining_budget >= 4.0:
                get_timeframe_metrics_map(
                    bundle["stocks"],
                    blocking=True,
                    db_recent=db_recent,
                    max_fetch_seconds=min(6.0, remaining_budget - 2.0),
                )
            else:
                get_timeframe_metrics_map(bundle["stocks"], blocking=False, db_recent=db_recent)
            raw_snap = export_raw_tf_snapshot()
            saved_tf_raw = load_market_snapshot(db, SNAPSHOT_SCREENER_RAW)
            saved_count = len((saved_tf_raw or {}).get("raw") or {})
            new_count = len((raw_snap or {}).get("raw") or {})
            if raw_snap is not None and (
                saved_tf_raw is None
                or saved_tf_raw.get("version") != raw_snap.get("version")
                or saved_tf_raw.get("session_date") != raw_snap.get("session_date")
                or new_count >= saved_count
            ):
                save_market_snapshot(
                    db,
                    SNAPSHOT_SCREENER_RAW,
                    raw_snap,
                    as_of=raw_snap.get("session_date"),
                    source=provider.source,
                )
        except Exception as err:
            logger.error("Cron screener TF snapshot failed: %s", err)
            errors.append(f"screener_tf: {err}")

    sr_payload = get_sector_returns_payload(
        provider=provider,
        db_overlay=overlay_doc,
        db=db,
        force_refresh=True,
    )
    sr_as_of = sr_payload.get("as_of")
    history_last = catchup_res.get("history_last_date") or get_db_history_last_date(db) or sr_as_of
    eod_stocks_updated = max(stocks_updated, int(catchup_res.get("stocks_updated") or 0))
    job_ok = len(errors) == 0 or (int(catchup_res.get("rows_inserted") or 0) > 0 or eod_stocks_updated > 0)
    record_job_status(
        db,
        JOB_DAILY_UPDATE,
        status="ok" if not errors else ("degraded" if job_ok else "error"),
        success=(len(errors) == 0),
        as_of=history_last or sr_as_of or (latest_as_of[:10] if isinstance(latest_as_of, str) else None),
        detail=(
            f"Daily EOD catch-up completed (inserted={catchup_res.get('rows_inserted', 0)}, "
            f"updated={catchup_res.get('rows_updated', 0)}, history_last_date={history_last})"
        )
        if not errors
        else "; ".join(errors)[:450],
    )
    return {
        "status": "ok" if not errors else ("degraded" if job_ok else "error"),
        "data_source": provider.source,
        "database_keepalive_at": keepalive_ts,
        "daily_update_at": utc_now_iso(),
        "as_of": sr_as_of,
        "history_last_date": history_last,
        "sector_returns_as_of": sr_as_of,
        "stocks_updated": eod_stocks_updated,
        "eod_stocks_updated": catchup_res.get("stocks_updated", 0),
        "kse100_updated": catchup_res.get("kse100_updated", False),
        "rows_inserted": catchup_res.get("rows_inserted", 0),
        "rows_updated": catchup_res.get("rows_updated", 0),
        "seeded_rows": catchup_res.get("seeded_rows", 0),
        "split_events": catchup_res.get("split_events", []),
        "errors": errors,
    }


def initialize_database(db: Session):
    ensure_schema_columns(db)
    if db.scalar(select(Stock.id).limit(1)) is not None:
        guest_user = db.get(User, DEMO_USER_ID)
        if guest_user is not None and guest_user.email != DEMO_USER_EMAIL:
            guest_user.email = DEMO_USER_EMAIL
            db.commit()
        return
    if _uses_psx_lens():
        if db.get(User, DEMO_USER_ID) is None:
            local_user = User(email=DEMO_USER_EMAIL, password_hash=hash_password(secrets.token_urlsafe(32)))
            db.add(local_user)
            db.flush()
            get_or_create_preference(db, local_user.id)
            get_or_create_screener_setting(db, local_user.id)
            db.commit()
            _seed_guest_watchlist_psxlens(db, local_user.id)
        return
    sectors_by_name: dict[str, Sector] = {}
    for definition in provider.stocks:
        sector_name = definition[2]
        if sector_name not in sectors_by_name:
            sectors_by_name[sector_name] = Sector(name=sector_name)
            db.add(sectors_by_name[sector_name])
    db.flush()

    demo_user = User(email=DEMO_USER_EMAIL, password_hash=hash_password(secrets.token_urlsafe(32)))
    db.add(demo_user)
    db.flush()
    db.add(UserPreference(user_id=demo_user.id))
    db.add(ScreenerSetting(user_id=demo_user.id))
    default_watchlist = {"OGDC", "PPL", "POL", "HBL", "UBL", "MCB", "LUCK", "FCCL", "FFC", "EFERT", "SYS", "TRG", "PSO", "HUBC"}
    current_time = utc_now()
    for definition in provider.stocks:
        symbol, name, sector_name, price, change_pct, volume, market_cap, dividend_yield = definition
        stock = Stock(
            symbol=symbol,
            name=name,
            sector=sectors_by_name[sector_name],
            price=price,
            change_pct=change_pct,
            volume=volume,
            market_cap=market_cap,
            dividend_yield=dividend_yield,
            updated_at=current_time,
        )
        db.add(stock)
        db.flush()
        history = provider.history(symbol)
        db.add_all([
            HistoricalPrice(
                stock_id=stock.id,
                timestamp=point["timestamp"],
                open=point["open"],
                high=point["high"],
                low=point["low"],
                close=point["close"],
                volume=point["volume"],
            )
            for point in history
        ])
        if dividend_yield > 0:
            db.add(DividendRecord(
                stock_id=stock.id,
                ex_date=current_time.replace(year=current_time.year - 1),
                amount=round(price * dividend_yield / 100 / 4, 2),
            ))
        if symbol in default_watchlist:
            db.add(WatchlistStock(user_id=demo_user.id, stock_id=stock.id))
    db.commit()
