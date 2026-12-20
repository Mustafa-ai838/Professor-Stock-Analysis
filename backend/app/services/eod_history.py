"""Shared EOD market history backfill, daily catch-up, and PostgreSQL/SQLite persistence."""

from __future__ import annotations

import gzip
import json
import logging
import math
import os
import re
import shutil
import sqlite3
import statistics
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from ..models import HistoricalPrice, Sector, SectorDailyClose, Stock
from .config import market_data_config
from .sector_returns_config import SECTOR_RETURN_CONFIG

logger = logging.getLogger(__name__)

KSE100_SYMBOL = "KSE100"
SPLIT_DROP_THRESHOLD = -0.38
PG_INT32_MAX = 2_147_483_647
DATA_FILE = Path(__file__).resolve().parents[1] / "data" / "sector_history_eod.json"

try:
    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    _PKT = timezone(timedelta(hours=5))

PSX_LENS_BASE = os.getenv("PSXLENS_API_BASE_URL", "https://api.psxlens.com").rstrip("/")
PSXDATA_API_BASE = "https://psxdata-api.fastapicloud.dev"

_EOD_JSON_CACHE: tuple[float, dict[str, Any]] | None = None
_RO_KAGGLE_LOCK = threading.Lock()


def load_local_env_files(repo_root: Path | None = None) -> None:
    """Load non-empty values from .env.local/.env files without overriding explicit env vars."""
    root = repo_root or Path(__file__).resolve().parents[3]
    backend_dir = Path(__file__).resolve().parents[2]
    candidates = [
        root / ".env.local",
        backend_dir / ".env.local",
        backend_dir / ".env",
        root / ".env",
    ]
    for env_path in candidates:
        if not env_path.is_file():
            continue
        try:
            for raw_line in env_path.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                if line.startswith("export "):
                    line = line[7:].strip()
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
                    value = value[1:-1].strip()
                if key and value and not (os.getenv(key) or "").strip():
                    os.environ[key] = value
        except Exception:
            continue


def tracked_sector_stock_map() -> dict[str, str]:
    """Return configured sector symbols mapped to primary site sector names."""
    mapping: dict[str, str] = {}
    for entry in SECTOR_RETURN_CONFIG:
        site_sector = entry["site_sectors"][0]
        for sym in entry["stocks"]:
            mapping[str(sym).strip().upper()] = site_sector
    return mapping


def _load_eod_json() -> dict[str, Any]:
    global _EOD_JSON_CACHE
    if not DATA_FILE.is_file():
        return {"stocks": {}, "kse100": {"bars": []}}
    mtime = DATA_FILE.stat().st_mtime
    if _EOD_JSON_CACHE is not None and _EOD_JSON_CACHE[0] == mtime:
        return _EOD_JSON_CACHE[1]
    parsed = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    _EOD_JSON_CACHE = (mtime, parsed)
    return parsed


def is_weekend_date(date_str: str) -> bool:
    return datetime.strptime(date_str[:10], "%Y-%m-%d").date().weekday() >= 5


def get_with_retry(
    client: httpx.Client,
    url: str,
    params: dict[str, Any] | None = None,
    attempts: int = 3,
) -> httpx.Response:
    for attempt in range(attempts):
        try:
            return client.get(url, params=params)
        except httpx.HTTPError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.8 + attempt)
    raise RuntimeError(f"Failed to fetch {url}")


def fetch_yahoo_daily(
    client: httpx.Client,
    symbol: str,
    range_str: str = "12y",
) -> tuple[list[tuple[str, float, float, float, float, int]], list[dict[str, Any]]]:
    """Fetch split-aware daily OHLCV bars from Yahoo Finance (.KA) for deep multi-year backfill."""
    resp = get_with_retry(
        client,
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.KA",
        params={"range": range_str, "interval": "1d", "events": "split"},
    )
    if resp.status_code != 200:
        return [], []
    result_list = resp.json().get("chart", {}).get("result") or []
    if not result_list or not result_list[0].get("timestamp"):
        return [], []
    r0 = result_list[0]
    ts_list = r0["timestamp"]
    q0 = r0["indicators"]["quote"][0]
    opens = q0.get("open", [])
    highs = q0.get("high", [])
    lows = q0.get("low", [])
    closes = q0.get("close", [])
    vols = q0.get("volume", [])

    by_date: dict[str, tuple[str, float, float, float, float, int]] = {}
    for idx, ts in enumerate(ts_list):
        cl = closes[idx] if idx < len(closes) else None
        if cl is None or cl <= 0:
            continue
        dt_str = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        op = opens[idx] if idx < len(opens) and opens[idx] is not None else cl
        hi = highs[idx] if idx < len(highs) and highs[idx] is not None else max(op, cl)
        lo = lows[idx] if idx < len(lows) and lows[idx] is not None else min(op, cl)
        vo = int(vols[idx]) if idx < len(vols) and vols[idx] is not None and vols[idx] >= 0 else 0
        # Skip Yahoo .KA zero-volume flat forward-fill placeholders on holidays / untraded sessions
        if vo == 0 and round(float(hi), 2) == round(float(lo), 2) == round(float(cl), 2):
            continue
        by_date[dt_str] = (dt_str, round(float(op), 4), round(float(hi), 4), round(float(lo), 4), round(float(cl), 4), vo)

    splits_meta: list[dict[str, Any]] = []
    for sp in (r0.get("events", {}).get("splits") or {}).values():
        num = float(sp.get("numerator") or 1)
        den = float(sp.get("denominator") or 1)
        if den > 0 and num / den >= 1.6:
            sp_dt = datetime.fromtimestamp(int(sp["date"]), tz=timezone.utc).strftime("%Y-%m-%d")
            splits_meta.append(
                {
                    "date": sp_dt,
                    "ratio": sp.get("splitRatio") or f"{int(num)}:{int(den)}",
                    "factor": round(num / den, 2),
                }
            )
    splits_meta.sort(key=lambda x: x["date"])
    return [by_date[d] for d in sorted(by_date)], splits_meta


def fetch_psxlens_daily(
    client: httpx.Client,
    symbol: str,
    limit: int = 5000,
) -> list[tuple[str, float, float, float, float, int]]:
    """Fetch verified EOD daily OHLCV bars for a PSX stock from PSX Lens."""
    resp = get_with_retry(client, f"{PSX_LENS_BASE}/v1/prices/{symbol}", params={"limit": limit})
    if resp.status_code != 200:
        return []
    rows = resp.json().get("data", []) or []
    by_date: dict[str, tuple[str, float, float, float, float, int]] = {}
    for row in rows:
        dt_str = str(row.get("date") or "")[:10]
        cl = row.get("close")
        if len(dt_str) != 10 or cl is None or float(cl) <= 0:
            continue
        cl_f = float(cl)
        op = float(row["open"]) if row.get("open") is not None else cl_f
        hi = float(row["high"]) if row.get("high") is not None else max(op, cl_f)
        lo = float(row["low"]) if row.get("low") is not None else min(op, cl_f)
        vo = max(0, int(row["volume"])) if row.get("volume") is not None else 0
        by_date[dt_str] = (dt_str, round(op, 4), round(hi, 4), round(lo, 4), round(cl_f, 4), vo)
    return [by_date[d] for d in sorted(by_date)]


def fetch_psxdata_daily(
    client: httpx.Client,
    symbol: str,
    start_date: str,
    end_date: str,
) -> list[tuple[str, float, float, float, float, int]]:
    """Fetch daily OHLCV bars (works for KSE100 and PSX equities) from psxdata-api."""
    resp = get_with_retry(
        client,
        f"{PSXDATA_API_BASE}/stocks/{symbol}/historical",
        params={"start": start_date, "end": end_date},
    )
    if resp.status_code != 200:
        return []
    rows = resp.json().get("data", []) or []
    by_date: dict[str, tuple[str, float, float, float, float, int]] = {}
    for row in rows:
        dt_str = str(row.get("date") or "")[:10]
        cl = row.get("close")
        if len(dt_str) != 10 or cl is None or float(cl) <= 0:
            continue
        cl_f = float(cl)
        op = float(row["open"]) if row.get("open") is not None else cl_f
        hi = float(row["high"]) if row.get("high") is not None else max(op, cl_f)
        lo = float(row["low"]) if row.get("low") is not None else min(op, cl_f)
        vo = max(0, int(row["volume"])) if row.get("volume") is not None else 0
        by_date[dt_str] = (dt_str, round(op, 4), round(hi, 4), round(lo, 4), round(cl_f, 4), vo)
    return [by_date[d] for d in sorted(by_date)]


def fetch_psxlens_quotes_snapshot(
    client: httpx.Client,
    max_closed_date: str | None = None,
) -> dict[str, tuple[str, float, float, float, float, int]]:
    """Fetch bulk EOD quote snapshot from PSX Lens /v1/quotes in one request."""
    resp = get_with_retry(client, f"{PSX_LENS_BASE}/v1/quotes")
    if resp.status_code != 200:
        return {}
    rows = resp.json().get("data", []) or []
    out: dict[str, tuple[str, float, float, float, float, int]] = {}
    for row in rows:
        sym = str(row.get("symbol") or "").strip().upper()
        dt_str = str(row.get("last_traded") or "")[:10]
        cl = row.get("price")
        if not sym or len(dt_str) != 10 or cl is None or float(cl) <= 0:
            continue
        if is_weekend_date(dt_str):
            continue
        if max_closed_date and dt_str > max_closed_date:
            continue
        cl_f = float(cl)
        raw_open = row.get("open")
        op = float(raw_open) if raw_open is not None else cl_f
        hi = float(row["high"]) if row.get("high") is not None else max(op, cl_f)
        lo = float(row["low"]) if row.get("low") is not None else min(op, cl_f)
        raw_vol = row.get("volume")
        vo = max(0, int(raw_vol)) if raw_vol is not None else 0
        # Reject halted/suspended carryover snapshot ghosts (no volume and no valid intraday range)
        if vo <= 0 and (raw_open is None or round(hi, 2) == round(lo, 2)):
            continue
        out[sym] = (dt_str, round(op, 4), round(hi, 4), round(lo, 4), round(cl_f, 4), vo)
    return out


def fetch_psxlens_market_status(client: httpx.Client) -> dict[str, Any] | None:
    """Query PSX Lens market summary/status to detect market open/closed and holidays."""
    try:
        resp = get_with_retry(client, f"{PSX_LENS_BASE}/v1/market/summary", attempts=2)
        if resp.status_code != 200:
            return None
        payload = resp.json()
        st = payload.get("status") if isinstance(payload.get("status"), dict) else {}
        return {
            "session_date": str(payload.get("session_date") or "")[:10] or None,
            "is_open": bool(st.get("is_open")) if "is_open" in st else None,
            "is_trading_day": bool(st.get("is_trading_day")) if "is_trading_day" in st else None,
            "last_trading_day": str(st.get("last_trading_day") or "")[:10] or None,
            "holiday_name": st.get("holiday_name"),
            "now": st.get("now"),
        }
    except Exception:
        return None


def compute_max_closed_session_date(
    status_info: dict[str, Any] | None = None,
    now_pkt: datetime | None = None,
) -> tuple[str, bool, str | None]:
    """Return (max_closed_date_yyyy_mm_dd, market_is_open, holiday_or_status_note)."""
    current = now_pkt.astimezone(_PKT) if now_pkt else datetime.now(_PKT)
    today_date = current.date()
    today_str = today_date.strftime("%Y-%m-%d")

    is_open = market_data_config.is_market_open_now(current.astimezone(timezone.utc))
    holiday_name = status_info.get("holiday_name") if status_info else None
    is_trading_day = status_info.get("is_trading_day") if status_info else None
    upstream_open = status_info.get("is_open") if status_info else None
    last_trading_day = status_info.get("last_trading_day") if status_info else None

    if upstream_open is not None and status_info and status_info.get("now") and str(status_info["now"])[:10] == today_str:
        # Respect live PSX schedule during trading hours; after 15:30 PKT consider market closed unless upstream explicitly open
        if upstream_open and market_data_config.is_market_open_now(current.astimezone(timezone.utc)):
            is_open = True
        elif not market_data_config.is_market_open_now(current.astimezone(timezone.utc)):
            is_open = False

    if today_date.weekday() >= 5:
        delta = today_date.weekday() - 4
        return (today_date - timedelta(days=delta)).strftime("%Y-%m-%d"), False, "weekend"

    if holiday_name or is_trading_day is False:
        if last_trading_day and last_trading_day < today_str and not is_weekend_date(last_trading_day):
            return last_trading_day, False, f"holiday: {holiday_name or 'closed'}"
        return (today_date - timedelta(days=1)).strftime("%Y-%m-%d"), False, f"holiday: {holiday_name or 'closed'}"

    if is_open:
        prev_day = today_date - timedelta(days=1)
        while prev_day.weekday() >= 5:
            prev_day -= timedelta(days=1)
        return prev_day.strftime("%Y-%m-%d"), True, "market_open_excluding_unfinished_today"

    # Market closed on a trading day: treat day as finalized only after closing time (15:30 Mon-Thu, 16:30 Fri)
    open_hh, open_mm = (int(x) for x in market_data_config.market_open_time.split(":"))
    close_hh, close_mm = (int(x) for x in market_data_config.closing_time_for_weekday(today_date.weekday()).split(":"))
    cur_hm = (current.hour, current.minute)
    if cur_hm < (open_hh, open_mm):
        prev_day = today_date - timedelta(days=1)
        while prev_day.weekday() >= 5:
            prev_day -= timedelta(days=1)
        return prev_day.strftime("%Y-%m-%d"), False, "before_market_open"
    if cur_hm <= (close_hh, close_mm):
        prev_day = today_date - timedelta(days=1)
        while prev_day.weekday() >= 5:
            prev_day -= timedelta(days=1)
        return prev_day.strftime("%Y-%m-%d"), False, "midday_break"

    return today_str, False, "after_market_close"


def fetch_kse100_history(
    client: httpx.Client,
    *,
    start_date: str = "2016-12-01",
    end_date: str | None = None,
    include_wikipedia: bool = True,
    max_closed_date: str | None = None,
) -> dict[str, Any]:
    """Fetch KSE-100 daily closes (psxdata-api + PSX Lens) plus pre-2017 annual Wikipedia closes."""
    effective_end = max_closed_date or end_date or datetime.now(_PKT).strftime("%Y-%m-%d")
    daily_ohlcv: dict[str, tuple[str, float, float, float, float, int]] = {}
    annual_points: dict[str, float] = {}

    if include_wikipedia:
        try:
            rw = client.get("https://en.wikipedia.org/wiki/KSE_100_Index")
            if rw.status_code == 200:
                for m in re.finditer(r"<tr[^>]*>(.*?)</tr>", rw.text, re.S):
                    cells = [
                        re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", td)).strip()
                        for td in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", m.group(1), re.S)
                    ]
                    if len(cells) >= 2 and re.fullmatch(r"20\d{2}", cells[0]):
                        yr = cells[0]
                        val_str = cells[1].replace(",", "").strip()
                        if re.fullmatch(r"[\d.]+", val_str):
                            annual_points[f"{yr}-12-31"] = round(float(val_str), 2)
        except Exception:
            pass

    # 1. Full daily KSE-100 OHLCV from psxdata-api (2016-12-05 .. present)
    try:
        pd_bars = fetch_psxdata_daily(client, KSE100_SYMBOL, start_date, effective_end)
        for dt_str, op, hi, lo, cl, vo in pd_bars:
            if not is_weekend_date(dt_str) and dt_str <= effective_end and cl > 0:
                daily_ohlcv[dt_str] = (dt_str, op, hi, lo, cl, vo)
    except Exception:
        pass

    # 2. Authoritative recent daily settlement closes from PSX Lens /v1/indices/KSE100
    try:
        rk = get_with_retry(client, f"{PSX_LENS_BASE}/v1/indices/KSE100")
        if rk.status_code == 200:
            j = rk.json()
            for pt in j.get("history", []) or []:
                dt_str = str(pt.get("date") or "")[:10]
                val = pt.get("value")
                if len(dt_str) == 10 and val is not None and float(val) > 0:
                    if not is_weekend_date(dt_str) and dt_str <= effective_end:
                        val_f = round(float(val), 2)
                        existing = daily_ohlcv.get(dt_str)
                        if existing is not None:
                            daily_ohlcv[dt_str] = (dt_str, existing[1], existing[2], existing[3], val_f, existing[5])
                        else:
                            daily_ohlcv[dt_str] = (dt_str, val_f, val_f, val_f, val_f, 0)
            as_of_dt = str(j.get("as_of") or "")[:10]
            as_of_val = j.get("value")
            if (
                len(as_of_dt) == 10
                and as_of_val is not None
                and float(as_of_val) > 0
                and not is_weekend_date(as_of_dt)
                and as_of_dt <= effective_end
            ):
                val_f = round(float(as_of_val), 2)
                existing = daily_ohlcv.get(as_of_dt)
                if existing is not None:
                    daily_ohlcv[as_of_dt] = (as_of_dt, existing[1], existing[2], existing[3], val_f, existing[5])
                else:
                    daily_ohlcv[as_of_dt] = (as_of_dt, val_f, val_f, val_f, val_f, 0)
    except Exception:
        pass

    # Preserve pre-daily Wikipedia annual points strictly older than first daily KSE-100 bar
    daily_first = min(daily_ohlcv) if daily_ohlcv else None
    merged_close_series: dict[str, float] = {}
    merged_ohlcv: dict[str, tuple[str, float, float, float, float, int]] = {}
    for dt_str, val in annual_points.items():
        if daily_first is None or dt_str < daily_first:
            merged_close_series[dt_str] = val
            merged_ohlcv[dt_str] = (dt_str, val, val, val, val, 0)
    for dt_str, bar in daily_ohlcv.items():
        merged_close_series[dt_str] = round(float(bar[4]), 2)
        merged_ohlcv[dt_str] = bar

    return {
        "series": [(d, merged_close_series[d]) for d in sorted(merged_close_series)],
        "ohlcv": [merged_ohlcv[d] for d in sorted(merged_ohlcv)],
        "daily_first": daily_first,
        "daily_last": max(daily_ohlcv) if daily_ohlcv else None,
        "annual_only_years": sorted(d[:4] for d in annual_points if daily_first is None or d < daily_first),
    }


def _fetch_post_close_psx_summary(client: httpx.Client, target_date: str) -> tuple[dict[str, tuple[str, float, float, float, float, int]], float | None]:
    """After market close, read official psx.com.pk/market-summary/ only if session_date matches target_date."""
    try:
        from .psx_provider import PSXLensProviderAdapter

        resp = client.get(
            "https://www.psx.com.pk/market-summary/",
            headers={
                "User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)",
                "Cache-Control": "no-cache, no-store",
                "Pragma": "no-cache",
            },
            timeout=10,
        )
        if resp.status_code != 200:
            return {}, None
        now_pkt_iso = datetime.now(_PKT).replace(microsecond=0).isoformat()
        parsed = PSXLensProviderAdapter._parse_psx_summary_html(resp.text, target_date, now_pkt_iso)
        sess = str(parsed.get("session_date") or "")[:10]
        if sess != target_date:
            return {}, None
        quotes = parsed.get("quotes") or {}
        out: dict[str, tuple[str, float, float, float, float, int]] = {}
        for sym, row in quotes.items():
            price = row.get("price")
            if price is None or float(price) <= 0:
                continue
            cl_f = float(price)
            op = float(row["open"]) if row.get("open") is not None else cl_f
            hi = float(row["high"]) if row.get("high") is not None else max(op, cl_f)
            lo = float(row["low"]) if row.get("low") is not None else min(op, cl_f)
            vo = max(0, int(row["volume"])) if row.get("volume") is not None else 0
            out[sym.upper()] = (target_date, round(op, 4), round(hi, 4), round(lo, 4), round(cl_f, 4), vo)
        kval = (parsed.get("indices") or {}).get("KSE100", {}).get("value")
        return out, (round(float(kval), 2) if kval is not None and float(kval) > 0 else None)
    except Exception:
        return {}, None


def detect_split_drops_against_db(
    db: Session,
    bars_by_symbol: dict[str, list[tuple[str, float, float, float, float, int]]],
) -> list[dict[str, Any]]:
    """Detect >= 38% one-day price drops in new bars vs prior DB close or previous bar."""
    if not bars_by_symbol:
        return []
    syms = sorted(bars_by_symbol.keys())
    min_dates_by_sym: dict[str, str] = {sym: bars[0][0] for sym, bars in bars_by_symbol.items() if bars}
    earliest_all = min(min_dates_by_sym.values()) if min_dates_by_sym else ""
    prior_close_map: dict[str, tuple[str, float]] = {}
    if earliest_all:
        prev_rows = db.execute(
            select(SectorDailyClose.symbol, SectorDailyClose.trade_date, SectorDailyClose.close)
            .where(SectorDailyClose.symbol.in_(syms), SectorDailyClose.trade_date < earliest_all)
            .order_by(SectorDailyClose.symbol, SectorDailyClose.trade_date)
        ).all()
        for sym, dt_str, cl in prev_rows:
            prior_close_map[sym] = (dt_str, float(cl))

    events: list[dict[str, Any]] = []
    for sym, bars in bars_by_symbol.items():
        if sym == KSE100_SYMBOL or not bars:
            continue
        prev = prior_close_map.get(sym)
        if prev is None:
            prev_row = db.execute(
                select(SectorDailyClose.trade_date, SectorDailyClose.close)
                .where(SectorDailyClose.symbol == sym, SectorDailyClose.trade_date < bars[0][0])
                .order_by(SectorDailyClose.trade_date.desc())
                .limit(1)
            ).first()
            if prev_row:
                prev = (prev_row[0], float(prev_row[1]))

        prev_cl = prev[1] if prev else None
        for dt_str, _, _, _, cl_f, _ in bars:
            if prev_cl and prev_cl > 0 and cl_f > 0:
                chg = (cl_f - prev_cl) / prev_cl
                if chg <= SPLIT_DROP_THRESHOLD:
                    events.append(
                        {
                            "symbol": sym,
                            "date": dt_str,
                            "prev_close": round(prev_cl, 2),
                            "close": round(cl_f, 2),
                            "drop_pct": round(chg * 100.0, 1),
                            "factor": round(prev_cl / cl_f, 2),
                        }
                    )
            prev_cl = cl_f
    return events


def _insert_ignore_chunk(db: Session, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    sub_size = 1000 if dialect == "postgresql" else 100
    for start in range(0, len(rows), sub_size):
        sub = rows[start : start + sub_size]
        if dialect == "postgresql":
            stmt = pg_insert(SectorDailyClose).values(sub).on_conflict_do_nothing(
                index_elements=["symbol", "trade_date"]
            )
        else:
            stmt = sqlite_insert(SectorDailyClose).values(sub).on_conflict_do_nothing(
                index_elements=["symbol", "trade_date"]
            )
        db.execute(stmt)


def upsert_daily_closes(
    db: Session,
    bars_by_symbol: dict[str, list[tuple[str, float, float, float, float, int]]],
    *,
    source: str = "PSX_LENS",
    update_existing: bool = True,
) -> dict[str, Any]:
    """Idempotently append or refresh EOD rows in SectorDailyClose without duplicating any date."""
    if not bars_by_symbol:
        return {"inserted": 0, "updated": 0, "unchanged": 0, "split_events": []}

    split_events = detect_split_drops_against_db(db, bars_by_symbol)
    symbols = list(bars_by_symbol.keys())
    all_dates = sorted({b[0] for bars in bars_by_symbol.values() for b in bars})
    existing_map: dict[tuple[str, str], SectorDailyClose] = {}
    if update_existing and all_dates and symbols:
        # Query in manageable date sets to stay friendly to SQLite bind-parameter limits
        existing_rows = db.scalars(
            select(SectorDailyClose).where(
                SectorDailyClose.symbol.in_(symbols),
                SectorDailyClose.trade_date >= all_dates[0],
                SectorDailyClose.trade_date <= all_dates[-1],
            )
        ).all()
        existing_map = {(r.symbol, r.trade_date): r for r in existing_rows}

    to_insert: list[dict[str, Any]] = []
    updated = 0
    unchanged = 0
    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)

    for sym, bars in bars_by_symbol.items():
        for dt_str, op, hi, lo, cl, vo in bars:
            if cl <= 0 or len(dt_str) != 10 or is_weekend_date(dt_str):
                continue
            existing = existing_map.get((sym, dt_str))
            if existing is not None:
                close_changed = abs(float(existing.close) - float(cl)) > 1e-3
                vol_improved = vo > 0 and int(existing.volume or 0) != int(vo)
                if close_changed or vol_improved:
                    existing.open = op
                    existing.high = hi
                    existing.low = lo
                    existing.close = float(cl)
                    if vo > 0 or existing.volume is None:
                        existing.volume = int(vo)
                    existing.source = source
                    existing.updated_at = now_dt
                    updated += 1
                else:
                    unchanged += 1
                continue

            to_insert.append(
                {
                    "symbol": sym,
                    "trade_date": dt_str,
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": float(cl),
                    "volume": max(0, int(vo)),
                    "source": source,
                    "updated_at": now_dt,
                }
            )

    inserted = 0
    for i in range(0, len(to_insert), 1000):
        chunk = to_insert[i : i + 1000]
        _insert_ignore_chunk(db, chunk)
        inserted += len(chunk)

    if to_insert or updated:
        db.commit()

    return {
        "inserted": inserted,
        "updated": updated,
        "unchanged": unchanged,
        "split_events": split_events,
    }


SOURCE_PRIORITY = {
    "PSX_LENS": 5,
    "psxdata": 4,
    "backfill": 3,
    "kaggle": 2,
}


def source_rank(source: str | None) -> int:
    """Return canonical precedence rank so verified exchange sources outrank legacy untagged rows."""
    if not source:
        return 0
    return SOURCE_PRIORITY.get(source, 1)


def normalize_ohlc_values(
    open_v: float | None,
    high_v: float | None,
    low_v: float | None,
    close_v: float | None,
    vol_v: int | float | None,
) -> tuple[float, float, float, float, int, bool] | None:
    """Validate and repair exchange odd-lot OHLC anomalies while rejecting zero/negative/non-finite closes."""
    if close_v is None:
        return None
    cl_raw = float(close_v)
    if not math.isfinite(cl_raw) or cl_raw <= 0:
        return None
    if vol_v is not None and (not math.isfinite(float(vol_v)) or float(vol_v) < 0):
        return None
    cl = round(cl_raw, 2)
    normalized = False
    op_raw = float(open_v) if open_v is not None else None
    if op_raw is None or not math.isfinite(op_raw) or op_raw <= 0:
        op = cl
        normalized = True
    else:
        op = round(op_raw, 2)
    hi_in = float(high_v) if high_v is not None else None
    lo_in = float(low_v) if low_v is not None else None
    hi_valid = hi_in is not None and math.isfinite(hi_in) and hi_in > 0
    lo_valid = lo_in is not None and math.isfinite(lo_in) and lo_in > 0
    raw_hi = round(hi_in, 2) if hi_valid else max(op, cl)
    raw_lo = round(lo_in, 2) if lo_valid else min(op, cl)
    hi = round(max(raw_hi, op, cl), 2)
    lo = round(min(raw_lo, op, cl), 2)
    if not hi_valid or hi != raw_hi or not lo_valid or lo != raw_lo:
        normalized = True
    vol = max(0, int(vol_v or 0))
    return op, hi, lo, cl, vol, normalized


def sync_legacy_historical_prices(
    db: Session,
    bars_by_symbol: dict[str, list[tuple[str, float, float, float, float, int]]],
    sector_map: dict[str, str],
) -> int:
    """Keep legacy stocks + historical_prices tables synced cleanly without duplicate dates."""
    if not bars_by_symbol:
        return 0

    existing_sectors = {s.name: s for s in db.scalars(select(Sector)).all()}
    existing_stocks = {s.symbol: s for s in db.scalars(select(Stock)).all()}
    inserted_total = 0

    for sym, bars in bars_by_symbol.items():
        if sym == KSE100_SYMBOL or not bars:
            continue
        valid_bars: list[tuple[str, float, float, float, float, int]] = []
        for dt_str, op, hi, lo, cl, vo in bars:
            dt_key = str(dt_str)[:10]
            if is_weekend_date(dt_key):
                continue
            norm = normalize_ohlc_values(op, hi, lo, cl, vo)
            if norm is None:
                continue
            valid_bars.append((dt_key, norm[0], norm[1], norm[2], norm[3], norm[4]))
        if not valid_bars:
            continue
        valid_bars.sort(key=lambda item: item[0])

        stock = existing_stocks.get(sym)
        last_close = float(valid_bars[-1][4])
        prev_close = float(valid_bars[-2][4]) if len(valid_bars) >= 2 else last_close
        chg_pct = round(((last_close - prev_close) / prev_close) * 100.0, 2) if prev_close > 0 else 0.0
        if stock is None:
            sec_name = sector_map.get(sym)
            if not sec_name:
                continue
            sector = existing_sectors.get(sec_name)
            if sector is None:
                sector = Sector(name=sec_name)
                db.add(sector)
                db.flush()
                existing_sectors[sec_name] = sector
            stock = Stock(
                symbol=sym,
                name=sym,
                sector_id=sector.id,
                price=round(last_close, 2),
                change_pct=chg_pct,
                volume=min(PG_INT32_MAX, max(0, int(valid_bars[-1][5] or 0))),
                market_cap=0.0,
                dividend_yield=0.0,
            )
            db.add(stock)
            db.flush()
            existing_stocks[sym] = stock
        else:
            stock.price = round(last_close, 2)
            stock.change_pct = chg_pct
            if valid_bars[-1][5] > 0:
                stock.volume = min(PG_INT32_MAX, int(valid_bars[-1][5]))

        min_dt = datetime.strptime(valid_bars[0][0], "%Y-%m-%d")
        rows_since_min = db.scalars(
            select(HistoricalPrice).where(
                HistoricalPrice.stock_id == stock.id,
                HistoricalPrice.timestamp >= min_dt,
            )
        ).all()
        existing_hp: dict[str, HistoricalPrice] = {}
        for row in rows_since_min:
            dt_key = row.timestamp.strftime("%Y-%m-%d")
            prev = existing_hp.get(dt_key)
            if prev is None:
                existing_hp[dt_key] = row
                continue
            if (source_rank(row.source), row.id or 0) >= (source_rank(prev.source), prev.id or 0):
                db.delete(prev)
                existing_hp[dt_key] = row
            else:
                db.delete(row)

        to_add: list[HistoricalPrice] = []
        for dt_str, op, hi, lo, cl, vo in valid_bars:
            row = existing_hp.get(dt_str)
            if row is not None:
                if abs(row.close - cl) > 0.01 or abs(row.open - op) > 0.01 or abs(row.high - hi) > 0.01 or abs(row.low - lo) > 0.01 or (row.source is None):
                    row.open, row.high, row.low, row.close, row.volume = op, hi, lo, cl, min(PG_INT32_MAX, max(0, int(vo)))
                    row.source = row.source or "PSX_LENS"
                continue
            to_add.append(
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime.strptime(dt_str, "%Y-%m-%d"),
                    open=op,
                    high=hi,
                    low=lo,
                    close=cl,
                    volume=min(PG_INT32_MAX, max(0, int(vo))),
                    source="PSX_LENS",
                )
            )
        if to_add:
            db.add_all(to_add)
            inserted_total += len(to_add)

    db.commit()
    return inserted_total


_GAP_CHECK_LAST_MONO: dict[tuple[str, str, str], float] = {}
_GAP_CHECK_COOLDOWN_SECONDS = 900.0


def reconcile_symbol_history_gap(
    db: Session,
    stock: Stock,
    existing_dates: set[str],
    *,
    unverified_dates: set[str] | None = None,
    latest_kse_date: str | None = None,
    recent_kse_dates: list[str] | None = None,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Check PSX Lens / psxdata when a stock lags expected closed sessions or has recent holes."""
    try:
        stock_symbol = stock.symbol
        now_pkt = datetime.now(_PKT)
        target_fallback, _, _ = compute_max_closed_session_date(None, now_pkt=now_pkt)
    except Exception:
        return [], latest_kse_date
    target_date = max(target_fallback, latest_kse_date or "")
    latest_sym_date = max(existing_dates, default="")
    recent_missing = [d for d in (recent_kse_dates or []) if d not in existing_dates]
    if latest_sym_date >= target_date and not recent_missing:
        return [], target_date

    cooldown_key = (stock_symbol, latest_sym_date, target_date)
    now_mono = time.monotonic()
    last_checked = _GAP_CHECK_LAST_MONO.get(cooldown_key)
    if client is None and last_checked is not None and (now_mono - last_checked) < _GAP_CHECK_COOLDOWN_SECONDS:
        return [], target_date
    _GAP_CHECK_LAST_MONO[cooldown_key] = now_mono

    owns_client = client is None
    if client is None:
        client = httpx.Client(
            timeout=5.0,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)"},
        )
    try:
        status_info = fetch_psxlens_market_status(client)
        max_closed_date, _, _ = compute_max_closed_session_date(status_info, now_pkt=now_pkt)
        unclosed_missing = [d for d in recent_missing if d <= max_closed_date]
        if latest_sym_date >= max_closed_date and not unclosed_missing:
            return [], max_closed_date

        bars = fetch_psxlens_daily(client, stock_symbol, limit=45)
        max_fetched = max((b[0] for b in bars if b[0] <= max_closed_date), default="")
        if not bars or max_fetched < max_closed_date:
            start_fb = max(
                latest_sym_date,
                (datetime.strptime(max_closed_date, "%Y-%m-%d") - timedelta(days=45)).strftime("%Y-%m-%d"),
            ) if latest_sym_date else (datetime.strptime(max_closed_date, "%Y-%m-%d") - timedelta(days=45)).strftime("%Y-%m-%d")
            alt = fetch_psxdata_daily(client, stock_symbol, start_fb, max_closed_date)
            merged_raw: dict[str, tuple[str, float, float, float, float, int]] = {b[0]: b for b in alt}
            for b in bars:
                merged_raw[b[0]] = b
            bars = [merged_raw[k] for k in sorted(merged_raw.keys())]

        reconciled_tuples: list[tuple[str, float, float, float, float, int]] = []
        reconciled_dicts: list[dict[str, Any]] = []
        unverified = unverified_dates or set()
        for dt_str, op, hi, lo, cl, vo in bars:
            if dt_str > max_closed_date or is_weekend_date(dt_str):
                continue
            if dt_str in existing_dates and dt_str not in unverified:
                continue
            norm = normalize_ohlc_values(op, hi, lo, cl, vo)
            if norm is None:
                continue
            n_op, n_hi, n_lo, n_cl, n_vo, _ = norm
            reconciled_tuples.append((dt_str, n_op, n_hi, n_lo, n_cl, n_vo))
            reconciled_dicts.append({
                "timestamp": dt_str,
                "open": n_op,
                "high": n_hi,
                "low": n_lo,
                "close": n_cl,
                "volume": n_vo,
                "_priority": SOURCE_PRIORITY["PSX_LENS"],
                "_source": "PSX_LENS",
            })

        if reconciled_tuples:
            try:
                sync_legacy_historical_prices(db, {stock_symbol: reconciled_tuples}, tracked_sector_stock_map())
            except Exception:
                db.rollback()
        return reconciled_dicts, max_closed_date
    except Exception:
        return [], target_date
    finally:
        if owns_client:
            client.close()


def seed_eod_json_into_db(
    db: Session,
    *,
    eod_doc: dict[str, Any] | None = None,
    max_seconds: float | None = None,
    seed_full_history: bool = False,
) -> dict[str, Any]:
    """Idempotently populate SectorDailyClose (KSE100 + recent tail) from sector_history_eod.json."""
    start_mono = time.monotonic()
    doc = eod_doc if eod_doc is not None else _load_eod_json()
    stock_entries = doc.get("stocks") or {}
    kse_bars = (doc.get("kse100") or {}).get("bars") or []
    if not stock_entries and not kse_bars:
        return {"seeded_rows": 0, "complete": True}

    json_last_date = str(doc.get("last_date") or "")[:10]
    recent_cutoff = ""
    if not seed_full_history and json_last_date:
        try:
            recent_cutoff = (datetime.strptime(json_last_date, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d")
        except ValueError:
            recent_cutoff = ""

    kse_count = int(
        db.scalar(select(func.count(SectorDailyClose.id)).where(SectorDailyClose.symbol == KSE100_SYMBOL)) or 0
    )
    kse_ok = not kse_bars or kse_count >= max(1, len(kse_bars) - 10)
    if seed_full_history:
        existing_count = int(db.scalar(select(func.count(SectorDailyClose.id))) or 0)
        earliest_db = db.scalar(select(func.min(SectorDailyClose.trade_date)))
        if existing_count > 600_000 and earliest_db and earliest_db <= "2017-01-05" and kse_ok:
            return {"seeded_rows": 0, "complete": True}
    else:
        max_stock_date = db.scalar(
            select(func.max(SectorDailyClose.trade_date)).where(SectorDailyClose.symbol != KSE100_SYMBOL)
        )
        recent_stmt = select(func.count(SectorDailyClose.id)).where(SectorDailyClose.symbol != KSE100_SYMBOL)
        if recent_cutoff:
            recent_stmt = recent_stmt.where(SectorDailyClose.trade_date >= recent_cutoff)
        recent_stock_count = int(db.scalar(recent_stmt) or 0)
        recent_json_bars = sum(
            1
            for info in stock_entries.values()
            for b in (info.get("bars") or [])
            if not recent_cutoff or str(b[0])[:10] >= recent_cutoff
        )
        min_recent_expected = max(1, int(recent_json_bars * 0.85)) if recent_json_bars else 0
        if kse_ok and (
            not recent_json_bars
            or (max_stock_date and json_last_date and str(max_stock_date)[:10] >= json_last_date and recent_stock_count >= min_recent_expected)
        ):
            return {"seeded_rows": 0, "complete": True}

    now_dt = datetime.now(timezone.utc).replace(tzinfo=None)
    seeded_rows = 0

    # Always ensure KSE-100 baseline bars exist first (small dataset: ~2,500 rows)
    if kse_bars and kse_count < len(kse_bars):
        existing_k_dates = set(
            db.scalars(select(SectorDailyClose.trade_date).where(SectorDailyClose.symbol == KSE100_SYMBOL)).all()
        )
        k_rows = []
        for pt in kse_bars:
            dt_str = str(pt[0])[:10]
            val = float(pt[1])
            if dt_str in existing_k_dates or val <= 0:
                continue
            k_rows.append(
                {
                    "symbol": KSE100_SYMBOL,
                    "trade_date": dt_str,
                    "open": val,
                    "high": val,
                    "low": val,
                    "close": val,
                    "volume": 0,
                    "source": "sector_eod_baseline",
                    "updated_at": now_dt,
                }
            )
        for i in range(0, len(k_rows), 1000):
            chunk = k_rows[i : i + 1000]
            _insert_ignore_chunk(db, chunk)
            seeded_rows += len(chunk)
        if k_rows:
            db.commit()

    # Fast check: seed only recent baseline tail (60d) unless seed_full_history=True
    cnt_stmt = select(SectorDailyClose.symbol, func.count(SectorDailyClose.id)).where(
        SectorDailyClose.symbol != KSE100_SYMBOL
    )
    if recent_cutoff:
        cnt_stmt = cnt_stmt.where(SectorDailyClose.trade_date >= recent_cutoff)
    stock_counts_by_sym: dict[str, int] = {
        sym: int(cnt)
        for sym, cnt in db.execute(cnt_stmt.group_by(SectorDailyClose.symbol)).all()
    }

    batch: list[dict[str, Any]] = []
    timed_out = False
    pending_symbols: list[tuple[str, list[Any]]] = []
    for sym, info in stock_entries.items():
        bars = info.get("bars") or []
        if recent_cutoff:
            bars = [b for b in bars if str(b[0])[:10] >= recent_cutoff]
        if bars and stock_counts_by_sym.get(sym, 0) < max(1, len(bars) - 2):
            pending_symbols.append((sym, bars))

    for sym, bars in pending_symbols:
        existing_dates = set()
        if stock_counts_by_sym.get(sym, 0) > 0:
            ex_stmt = select(SectorDailyClose.trade_date).where(SectorDailyClose.symbol == sym)
            if recent_cutoff:
                ex_stmt = ex_stmt.where(SectorDailyClose.trade_date >= recent_cutoff)
            existing_dates = set(db.scalars(ex_stmt).all())
        for dt_raw, cl_raw in reversed(bars):
            dt_str = str(dt_raw)[:10]
            cl_f = float(cl_raw)
            if dt_str in existing_dates or cl_f <= 0:
                continue
            batch.append(
                {
                    "symbol": sym,
                    "trade_date": dt_str,
                    "open": cl_f,
                    "high": cl_f,
                    "low": cl_f,
                    "close": cl_f,
                    "volume": 0,
                    "source": "sector_eod_baseline",
                    "updated_at": now_dt,
                }
            )
            if len(batch) >= 2000:
                _insert_ignore_chunk(db, batch)
                db.commit()
                seeded_rows += len(batch)
                batch.clear()
                if max_seconds is not None and (time.monotonic() - start_mono) >= max_seconds:
                    timed_out = True
                    break
        if timed_out:
            break

    if batch:
        _insert_ignore_chunk(db, batch)
        db.commit()
        seeded_rows += len(batch)

    return {"seeded_rows": seeded_rows, "complete": not timed_out}


def get_db_history_last_date(db: Session) -> str | None:
    """Return latest stored trade_date in SectorDailyClose, falling back cleanly."""
    try:
        latest_sdc = db.scalar(select(func.max(SectorDailyClose.trade_date)))
        if latest_sdc:
            return str(latest_sdc)[:10]
    except Exception:
        pass
    try:
        latest_hp = db.scalar(select(func.max(HistoricalPrice.timestamp)))
        if latest_hp is not None:
            return latest_hp.strftime("%Y-%m-%d")
    except Exception:
        pass
    eod = _load_eod_json()
    return str(eod.get("last_date") or "")[:10] or None


def get_db_history_bars(
    db: Session,
    *,
    after_stock_date: str | None = None,
    include_all_stocks: bool = False,
) -> tuple[dict[str, list[tuple[str, float]]], list[tuple[str, float]]]:
    """Load KSE-100 daily series and DB-stored sector stock closes efficiently."""
    stock_series: dict[str, list[tuple[str, float]]] = {}
    kse_series: list[tuple[str, float]] = []

    try:
        kse_rows = db.execute(
            select(SectorDailyClose.trade_date, SectorDailyClose.close)
            .where(SectorDailyClose.symbol == KSE100_SYMBOL)
            .order_by(SectorDailyClose.trade_date)
        ).all()
        kse_series = [(str(dt)[:10], float(cl)) for dt, cl in kse_rows if cl and float(cl) > 0]

        stmt = (
            select(SectorDailyClose.symbol, SectorDailyClose.trade_date, SectorDailyClose.close)
            .where(SectorDailyClose.symbol != KSE100_SYMBOL)
            .order_by(SectorDailyClose.symbol, SectorDailyClose.trade_date)
        )
        if not include_all_stocks and after_stock_date:
            stmt = stmt.where(SectorDailyClose.trade_date > after_stock_date)
        for sym, dt_str, cl in db.execute(stmt).all():
            if cl and float(cl) > 0:
                stock_series.setdefault(sym, []).append((str(dt_str)[:10], float(cl)))
    except Exception:
        return {}, []

    return stock_series, kse_series


def run_eod_catchup(
    db: Session,
    *,
    include_seed_if_empty: bool = True,
    time_budget_seconds: float | None = None,
    sync_legacy_stocks: bool = True,
    client: httpx.Client | None = None,
    now_pkt: datetime | None = None,
) -> dict[str, Any]:
    """Idempotently catch up missing EOD trading days for all tracked stocks + KSE-100."""
    started_mono = time.monotonic()
    sector_map = tracked_sector_stock_map()
    db_stock_symbols: set[str] = set()
    try:
        db_stock_symbols = {
            s for s in db.scalars(select(Stock.symbol)).all()
            if s and s != KSE100_SYMBOL
        }
    except Exception:
        db_stock_symbols = set()
    all_symbols = sorted(set(sector_map.keys()) | db_stock_symbols)
    errors: list[str] = []

    seed_info = {"seeded_rows": 0, "complete": True}
    if include_seed_if_empty:
        seed_budget = (time_budget_seconds * 0.4) if time_budget_seconds else None
        try:
            seed_info = seed_eod_json_into_db(db, max_seconds=seed_budget)
        except Exception as err:
            db.rollback()
            errors.append(f"seed: {err}")

    history_before = get_db_history_last_date(db)
    stock_last_dates: dict[str, str] = {}
    try:
        stock_last_dates = {
            sym: str(dt)[:10]
            for sym, dt in db.execute(
                select(SectorDailyClose.symbol, func.max(SectorDailyClose.trade_date))
                .group_by(SectorDailyClose.symbol)
            ).all()
            if dt
        }
    except Exception as err:
        errors.append(f"db_scan: {err}")

    stock_baseline_last = max(
        (dt for sym, dt in stock_last_dates.items() if sym != KSE100_SYMBOL),
        default=history_before,
    )
    kse_baseline_last = stock_last_dates.get(KSE100_SYMBOL)

    owns_client = client is None
    if client is None:
        client = httpx.Client(
            timeout=20,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)"},
        )

    fetched_bars: dict[str, list[tuple[str, float, float, float, float, int]]] = {}
    try:
        status_info = fetch_psxlens_market_status(client)
        max_closed_date, market_is_open, schedule_note = compute_max_closed_session_date(
            status_info,
            now_pkt=now_pkt,
        )

        # Fetch KSE-100 daily closes to detect exact trading dates (skips weekends & holidays automatically)
        kse_rows_count = int(
            db.scalar(select(func.count(SectorDailyClose.id)).where(SectorDailyClose.symbol == KSE100_SYMBOL)) or 0
        )
        kse_start = "2016-12-01" if kse_rows_count < 200 else (
            (datetime.strptime(kse_baseline_last, "%Y-%m-%d") - timedelta(days=10)).strftime("%Y-%m-%d")
            if kse_baseline_last
            else "2026-11-01"
        )
        kse_info = fetch_kse100_history(
            client,
            start_date=kse_start,
            include_wikipedia=(kse_rows_count < 200),
            max_closed_date=max_closed_date,
        )
        kse_bars_new = [
            b
            for b in kse_info["ohlcv"]
            if b[0] <= max_closed_date and not is_weekend_date(b[0]) and (not kse_baseline_last or b[0] >= kse_start)
        ]

        # Post-close snapshot on official psx.com.pk summary whenever market closed today and any symbols lag max_closed_date
        post_close_summary: dict[str, tuple[str, float, float, float, float, int]] = {}
        post_close_kse: float | None = None
        any_stale_today = any((stock_last_dates.get(s) or "") < max_closed_date for s in all_symbols)
        if not market_is_open and schedule_note == "after_market_close" and (any_stale_today or (kse_bars_new[-1][0] if kse_bars_new else None) != max_closed_date):
            post_close_summary, post_close_kse = _fetch_post_close_psx_summary(client, max_closed_date)
            if post_close_kse is not None and not any(b[0] == max_closed_date for b in kse_bars_new):
                kse_bars_new.append((max_closed_date, post_close_kse, post_close_kse, post_close_kse, post_close_kse, 0))
            elif post_close_kse is not None:
                kse_bars_new = [
                    (max_closed_date, post_close_kse, post_close_kse, post_close_kse, post_close_kse, b[5]) if b[0] == max_closed_date else b
                    for b in kse_bars_new
                ]

        if kse_bars_new:
            fetched_bars[KSE100_SYMBOL] = kse_bars_new

        valid_trading_dates = [b[0] for b in kse_bars_new if b[0] <= max_closed_date]
        latest_trading_dt = max(valid_trading_dates) if valid_trading_dates else max_closed_date

        # Check which symbols are missing dates up to latest_trading_dt
        stale_symbols = [
            sym
            for sym in all_symbols
            if (stock_last_dates.get(sym) or "") < latest_trading_dt
        ]

        quotes_snap: dict[str, tuple[str, float, float, float, float, int]] = {}
        if stale_symbols:
            try:
                quotes_snap = fetch_psxlens_quotes_snapshot(client, max_closed_date=max_closed_date)
            except Exception as err:
                errors.append(f"quotes_snapshot: {err}")

        # Determine active session gap cleanly per symbol (ignore halted/old stocks when choosing batch snapshot vs multi-day catchup)
        recent_stale_dates = [
            stock_last_dates[s]
            for s in stale_symbols
            if stock_last_dates.get(s) and stock_last_dates[s] >= "2026-01-01"
        ]
        typical_last = statistics.median_low(recent_stale_dates) if recent_stale_dates else (history_before or "2026-11-01")
        missing_sessions_count = sum(1 for d in valid_trading_dates if d > typical_last)

        covered_stale = sum(
            1
            for sym in stale_symbols
            if (
                (post_close_summary.get(sym) if latest_trading_dt == max_closed_date and not market_is_open else None)
                or quotes_snap.get(sym)
                or ("",)
            )[0] >= latest_trading_dt
        )
        snap_covers_all_dates = (
            missing_sessions_count <= 1
            and stale_symbols
            and covered_stale >= max(1, int(len(stale_symbols) * 0.7))
        )

        still_stale: list[str] = []
        if quotes_snap or post_close_summary:
            today_sdc_vol = {
                str(sym_r).upper(): int(vol_r or 0)
                for sym_r, vol_r in db.execute(
                    select(SectorDailyClose.symbol, SectorDailyClose.volume).where(
                        SectorDailyClose.trade_date == max_closed_date
                    )
                ).all()
            }
            for sym in all_symbols:
                if sym in stale_symbols:
                    continue
                sbar = post_close_summary.get(sym) if not market_is_open else None
                if sbar is None or sbar[0] != max_closed_date:
                    sbar = quotes_snap.get(sym)
                if sbar is not None and sbar[0] == max_closed_date and sym in today_sdc_vol:
                    if sbar[5] > today_sdc_vol[sym]:
                        fetched_bars[sym] = [sbar]

        latest_dt_obj = None
        try:
            latest_dt_obj = datetime.strptime(latest_trading_dt, "%Y-%m-%d").date()
        except ValueError:
            latest_dt_obj = None

        if stale_symbols:
            for sym in stale_symbols:
                bar = post_close_summary.get(sym) if latest_trading_dt == max_closed_date and not market_is_open else None
                snap_bar = quotes_snap.get(sym)
                if bar is None or bar[0] < latest_trading_dt:
                    if snap_bar is not None and snap_bar[0] >= latest_trading_dt:
                        bar = snap_bar
                if snap_covers_all_dates and bar is not None and bar[0] >= latest_trading_dt:
                    fetched_bars[sym] = [bar]
                else:
                    cur_last = stock_last_dates.get(sym) or ""
                    # Skip symbols already confirmed inactive in /v1/quotes or long-dormant (>45d) with no quote activity
                    if cur_last and snap_bar is not None and snap_bar[0] <= cur_last:
                        continue
                    if cur_last and latest_dt_obj is not None and sym not in quotes_snap and sym not in post_close_summary:
                        try:
                            gap_d = (latest_dt_obj - datetime.strptime(cur_last, "%Y-%m-%d").date()).days
                            if gap_d > 45:
                                continue
                        except ValueError:
                            pass
                    still_stale.append(sym)
        if still_stale:
            def fetch_sym_catchup(sym: str) -> tuple[str, list[tuple[str, float, float, float, float, int]], str | None]:
                if time_budget_seconds and (time.monotonic() - started_mono) > max(1.0, time_budget_seconds - 2.0):
                    return sym, [], "time_budget_paused"
                cur_last = stock_last_dates.get(sym) or ""
                if cur_last:
                    gap_days = max(1, (datetime.strptime(latest_trading_dt, "%Y-%m-%d") - datetime.strptime(cur_last, "%Y-%m-%d")).days)
                else:
                    gap_days = 30
                limit_n = min(max(gap_days + 10, 20), 120)
                try:
                    bars = fetch_psxlens_daily(client, sym, limit=limit_n)
                    filtered = [
                        b for b in bars
                        if b[0] <= max_closed_date and not is_weekend_date(b[0]) and (not cur_last or b[0] > cur_last)
                    ]
                    if (
                        not filtered
                        and cur_last < max_closed_date
                        and (not time_budget_seconds or (time.monotonic() - started_mono) <= max(1.0, time_budget_seconds - 3.5))
                    ):
                        start_fallback = max(cur_last, (datetime.strptime(max_closed_date, "%Y-%m-%d") - timedelta(days=90)).strftime("%Y-%m-%d")) if cur_last else (datetime.strptime(max_closed_date, "%Y-%m-%d") - timedelta(days=30)).strftime("%Y-%m-%d")
                        alt = fetch_psxdata_daily(client, sym, start_fallback, max_closed_date)
                        filtered = [
                            b for b in alt
                            if b[0] <= max_closed_date and not is_weekend_date(b[0]) and (not cur_last or b[0] > cur_last)
                        ]
                    extra_q = post_close_summary.get(sym) if not market_is_open else None
                    if extra_q and extra_q[0] > cur_last and not any(b[0] == extra_q[0] for b in filtered):
                        filtered.append(extra_q)
                    if not filtered and sym in quotes_snap:
                        qb = quotes_snap[sym]
                        if qb[0] > cur_last and (qb[5] > 0 or round(qb[2], 2) > round(qb[3], 2)):
                            filtered.append(qb)
                    return sym, sorted(filtered, key=lambda x: x[0]), None
                except Exception as exc:
                    return sym, [], f"{sym}: {type(exc).__name__}"

            workers = 4 if os.getenv("VERCEL") else 6
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for sym, sym_bars, sym_err in pool.map(fetch_sym_catchup, still_stale):
                    if sym_bars:
                        fetched_bars[sym] = sym_bars
                    elif sym_err and sym_err != "time_budget_paused":
                        errors.append(sym_err)
    finally:
        if owns_client:
            client.close()

    upsert_res = upsert_daily_closes(db, fetched_bars, source="PSX_LENS", update_existing=True)

    legacy_inserted = 0
    if sync_legacy_stocks:
        try:
            stock_only_bars: dict[str, list[tuple[str, float, float, float, float, int]]] = {
                s: list(b) for s, b in fetched_bars.items() if s != KSE100_SYMBOL
            }
            # Also backfill any Stock whose HistoricalPrice lags its SectorDailyClose
            lag_rows = db.execute(
                select(Stock.symbol, func.max(HistoricalPrice.timestamp))
                .outerjoin(HistoricalPrice, HistoricalPrice.stock_id == Stock.id)
                .where(Stock.symbol != KSE100_SYMBOL)
                .group_by(Stock.id, Stock.symbol)
            ).all()
            hp_last_by_sym = {
                sym: (dt.strftime("%Y-%m-%d") if hasattr(dt, "strftime") else (str(dt)[:10] if dt else ""))
                for sym, dt in lag_rows
            }
            behind_syms = [
                sym for sym, sdc_last in stock_last_dates.items()
                if sym != KSE100_SYMBOL and sdc_last and hp_last_by_sym.get(sym, "") < sdc_last
            ]
            if behind_syms:
                for sdc in db.scalars(
                    select(SectorDailyClose)
                    .where(
                        SectorDailyClose.symbol.in_(behind_syms),
                        SectorDailyClose.source.in_(["PSX_LENS", "psxdata"]),
                    )
                    .order_by(SectorDailyClose.symbol.asc(), SectorDailyClose.trade_date.asc())
                ).all():
                    hp_last = hp_last_by_sym.get(sdc.symbol, "")
                    if (hp_last and sdc.trade_date <= hp_last) or source_rank(sdc.source) < 4:
                        continue
                    norm = normalize_ohlc_values(sdc.open, sdc.high, sdc.low, sdc.close, sdc.volume)
                    if norm is None:
                        continue
                    if sdc.source == "PSX_LENS" and norm[4] <= 0 and norm[0] == norm[1] == norm[2] == norm[3]:
                        continue
                    bucket = stock_only_bars.setdefault(sdc.symbol, [])
                    if not any(item[0] == sdc.trade_date for item in bucket):
                        bucket.append((sdc.trade_date, norm[0], norm[1], norm[2], norm[3], norm[4]))
            if stock_only_bars:
                legacy_inserted = sync_legacy_historical_prices(db, stock_only_bars, sector_map)
        except Exception as err:
            db.rollback()
            errors.append(f"legacy_sync: {err}")

    history_after = get_db_history_last_date(db)

    from . import sector_returns as sr_module

    sr_module.invalidate_sector_returns_cache()

    stocks_updated_count = sum(1 for sym in fetched_bars if sym != KSE100_SYMBOL)
    return {
        "status": "ok" if not errors else ("degraded" if (stocks_updated_count > 0 or upsert_res["inserted"] > 0) else "error"),
        "stocks_updated": stocks_updated_count,
        "kse100_updated": KSE100_SYMBOL in fetched_bars,
        "rows_inserted": upsert_res["inserted"],
        "rows_updated": upsert_res["updated"],
        "rows_unchanged": upsert_res["unchanged"],
        "seeded_rows": seed_info["seeded_rows"],
        "seed_complete": seed_info["complete"],
        "legacy_rows_inserted": legacy_inserted,
        "history_last_date_before": history_before,
        "history_last_date": history_after,
        "max_closed_session_date": max_closed_date,
        "market_is_open": market_is_open,
        "schedule_note": schedule_note,
        "split_events": upsert_res["split_events"],
        "errors": errors,
        "duration_seconds": round(time.monotonic() - started_mono, 2),
    }


def run_full_backfill(
    db: Session | None = None,
    *,
    write_json: bool = True,
) -> dict[str, Any]:
    """Full 12-year backfill for all 254 sector stocks + KSE-100 across DB and EOD JSON."""
    sym_to_sector = tracked_sector_stock_map()
    all_syms = list(sym_to_sector.keys())
    stocks_payload: dict[str, dict[str, Any]] = {}
    bars_for_db: dict[str, list[tuple[str, float, float, float, float, int]]] = {}
    missing: list[str] = []
    root_dir = Path(__file__).resolve().parents[3]
    backend_dir = Path(__file__).resolve().parents[2]

    with httpx.Client(
        timeout=30,
        follow_redirects=True,
        headers={"User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)"},
    ) as client:
        status_info = fetch_psxlens_market_status(client)
        max_closed_date, _, _ = compute_max_closed_session_date(status_info)

        for i in range(0, len(all_syms), 8):
            batch = all_syms[i : i + 8]

            def load_symbol(sym: str) -> tuple[str, list[tuple[str, float, float, float, float, int]], str, list[dict[str, Any]]]:
                y_bars, y_splits = fetch_yahoo_daily(client, sym)
                pl_bars = fetch_psxlens_daily(client, sym, limit=5000)

                if pl_bars and y_bars:
                    pl_first = pl_bars[0][0]
                    pl_map = {b[0]: b[4] for b in pl_bars}
                    overlaps = [pl_map[b[0]] / b[4] for b in y_bars if b[0] in pl_map and b[4] > 0][:10]
                    ratio = statistics.median(overlaps) if overlaps else 1.0
                    pre_bars = [
                        (dt, round(op * ratio, 4), round(hi * ratio, 4), round(lo * ratio, 4), round(cl * ratio, 4), vo)
                        for dt, op, hi, lo, cl, vo in y_bars
                        if dt < pl_first
                    ]
                    bars = pre_bars + pl_bars
                    src = "yahoo_ka+psx_lens" if pre_bars else "psx_lens"
                elif pl_bars:
                    bars = pl_bars
                    src = "psx_lens"
                else:
                    bars = y_bars
                    src = "yahoo_ka"

                bars = [b for b in bars if b[0] <= max_closed_date and not is_weekend_date(b[0])]
                return sym, bars, src, y_splits

            with ThreadPoolExecutor(max_workers=4) as pool:
                for sym, bars, src, y_splits in pool.map(load_symbol, batch):
                    if not bars:
                        missing.append(sym)
                        continue
                    bars_for_db[sym] = bars
                    stocks_payload[sym] = {
                        "source": src,
                        "first_date": bars[0][0],
                        "last_date": bars[-1][0],
                        "known_splits": y_splits,
                        "bars": [[b[0], round(b[4], 2)] for b in bars],
                    }
            print(
                f"Batch {i // 8 + 1}/{(len(all_syms) + 7) // 8} complete ({len(stocks_payload)}/{len(all_syms)} loaded)",
                flush=True,
            )
            time.sleep(0.25)

        kse_info = fetch_kse100_history(
            client,
            start_date="2016-12-01",
            include_wikipedia=True,
            max_closed_date=max_closed_date,
        )
        bars_for_db[KSE100_SYMBOL] = kse_info["ohlcv"]

    from ..database import Base, SessionLocal, engine

    Base.metadata.create_all(bind=engine, checkfirst=True)
    owns_db = db is None
    session = db if db is not None else SessionLocal()
    try:
        upsert_res = upsert_daily_closes(session, bars_for_db, source="backfill", update_existing=True)
        legacy_inserted = sync_legacy_historical_prices(
            session,
            {s: b for s, b in bars_for_db.items() if s != KSE100_SYMBOL},
            sym_to_sector,
        )
    finally:
        if owns_db:
            session.close()

    all_first = [v["first_date"] for v in stocks_payload.values()]
    all_last = [v["last_date"] for v in stocks_payload.values()]
    out_doc = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "first_date": min(all_first) if all_first else None,
        "last_date": max(all_last) if all_last else None,
        "stock_count": len(stocks_payload),
        "missing_stocks": missing,
        "kse100": {
            "source": "wikipedia_annual + psxdata_daily + psx_lens_daily",
            "first_date": kse_info["series"][0][0] if kse_info["series"] else None,
            "last_date": kse_info["series"][-1][0] if kse_info["series"] else None,
            "daily_first": kse_info["daily_first"],
            "bars": [[d, v] for d, v in kse_info["series"]],
        },
        "stocks": stocks_payload,
    }

    if write_json:
        for target_root in (backend_dir / "app" / "data", root_dir / "frontend" / "app" / "data"):
            target_root.mkdir(parents=True, exist_ok=True)
            out_file = target_root / "sector_history_eod.json"
            out_file.write_text(json.dumps(out_doc, separators=(",", ":")), encoding="utf-8")

    return {
        "doc": out_doc,
        "rows_inserted": upsert_res["inserted"],
        "rows_updated": upsert_res["updated"],
        "legacy_rows_inserted": legacy_inserted,
        "split_events": upsert_res["split_events"],
    }


def _get_readonly_kaggle_db_path() -> Path | None:
    """Decompress bundled kaggle_seed.db.gz once into temp storage for read-only fallback queries."""
    seed_gz = Path(__file__).resolve().parents[2] / "kaggle_seed.db.gz"
    if not seed_gz.is_file():
        return None
    target = Path(tempfile.gettempdir()) / "psa_kaggle_seed_ro.db"
    with _RO_KAGGLE_LOCK:
        if target.is_file() and target.stat().st_size > 1_000_000:
            return target
        tmp_path = target.with_suffix(".tmp")
        try:
            with gzip.open(seed_gz, "rb") as f_in, tmp_path.open("wb") as f_out:
                shutil.copyfileobj(f_in, f_out)
            tmp_path.replace(target)
            return target
        except Exception:
            tmp_path.unlink(missing_ok=True)
            return None


def load_readonly_kse100_bars() -> list[tuple[str, float, float, float, float, int]]:
    """Load verified KSE-100 sessions from bundled sector_history_eod.json without touching DB."""
    doc = _load_eod_json()
    bars = (doc.get("kse100") or {}).get("bars") or []
    out: list[tuple[str, float, float, float, float, int]] = []
    for pt in bars:
        if not isinstance(pt, (list, tuple)) or len(pt) < 2:
            continue
        dt_str = str(pt[0])[:10]
        try:
            if not dt_str or is_weekend_date(dt_str):
                continue
            val = float(pt[1])
        except (TypeError, ValueError):
            continue
        if not math.isfinite(val) or val <= 0:
            continue
        r_val = round(val, 2)
        out.append((dt_str, r_val, r_val, r_val, r_val, 0))
    return out


def load_readonly_stock_baseline_bars(symbol: str) -> tuple[dict[str, dict[str, Any]], int, int]:
    """Load genuine non-DB historical bars from kaggle_seed.db.gz and EOD baselines for read-only fallback."""
    sym = symbol.strip().upper()
    daily_by_date: dict[str, dict[str, Any]] = {}
    weekend_filtered = 0
    omitted_bars = 0

    def _insert_bar(
        dt_str: str,
        raw_open: float | None,
        raw_high: float | None,
        raw_low: float | None,
        raw_close: float | None,
        raw_vol: int | float | None,
        src: str,
    ) -> None:
        nonlocal weekend_filtered, omitted_bars
        try:
            if not dt_str or is_weekend_date(dt_str):
                weekend_filtered += 1
                return
        except ValueError:
            omitted_bars += 1
            return
        norm = normalize_ohlc_values(raw_open, raw_high, raw_low, raw_close, raw_vol)
        if norm is None:
            omitted_bars += 1
            return
        op, hi, lo, cl, vol, was_norm = norm
        prio = source_rank(src)
        rank = (prio, 1 if hi > lo else 0, 1 if vol > 0 else 0, 0)
        existing = daily_by_date.get(dt_str)
        if existing is not None and rank <= existing["_rank"]:
            if existing["volume"] <= 0 and vol > 0:
                existing["volume"] = vol
            return
        daily_by_date[dt_str] = {
            "timestamp": dt_str,
            "open": op,
            "high": hi,
            "low": lo,
            "close": cl,
            "volume": vol,
            "_priority": prio,
            "_rank": rank,
            "_normalized": was_norm,
            "_source": src,
        }

    # 1. Bundled screener EOD baseline + sector_history_eod.json (priority 1)
    try:
        from .screener_enrichment import _load_long_eod_stocks

        for dt_s, cl_v, vol_v in _load_long_eod_stocks().get(sym, []):
            _insert_bar(dt_s, cl_v, cl_v, cl_v, cl_v, vol_v, "sector_eod_baseline")
    except Exception:
        pass

    # 2. Bundled Kaggle OHLCV archive (priority 2)
    kaggle_path = _get_readonly_kaggle_db_path()
    if kaggle_path is not None:
        try:
            conn = sqlite3.connect(f"file:{kaggle_path.as_posix()}?mode=ro", uri=True)
            try:
                rows = conn.execute(
                    "SELECT hp.timestamp, hp.open, hp.high, hp.low, hp.close, hp.volume "
                    "FROM historical_prices hp "
                    "JOIN stocks s ON hp.stock_id = s.id "
                    "WHERE s.symbol = ? "
                    "ORDER BY hp.timestamp ASC, hp.id ASC",
                    (sym,),
                ).fetchall()
                for ts_r, op_r, hi_r, lo_r, cl_r, vol_r in rows:
                    _insert_bar(str(ts_r)[:10], op_r, hi_r, lo_r, cl_r, vol_r, "kaggle")
            finally:
                conn.close()
        except Exception:
            pass

    return daily_by_date, weekend_filtered, omitted_bars
