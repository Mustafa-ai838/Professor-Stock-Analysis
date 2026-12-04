"""Background collector & candle builder for 1H/4H intraday bars from psx.com.pk/market-summary/."""

import asyncio
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import IntradayTick
from .config import market_data_config
from .psx_provider import PSXLensProviderAdapter

logger = logging.getLogger(__name__)

COLLECT_INTERVAL_SECONDS = 60

try:
    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    _PKT = timezone(timedelta(hours=5))

_lock = threading.Lock()
_last_collect_mono = 0.0


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _db_seconds_since_last_tick(db: Session, now_utc: datetime) -> float:
    latest = db.scalar(select(func.max(IntradayTick.recorded_at)))
    if latest is None:
        return float("inf")
    if latest.tzinfo is not None:
        latest = latest.astimezone(timezone.utc).replace(tzinfo=None)
    return max(0.0, (now_utc - latest).total_seconds())


def record_ticks_from_quotes(
    db: Session,
    quotes: dict[str, dict] | list[dict],
    recorded_at: datetime | None = None,
    bypass_rate_limit: bool = False,
) -> int:
    """Persist price + volume ticks for all symbols at most once every 60 seconds."""
    global _last_collect_mono
    now_utc = recorded_at or _utcnow_naive()
    if now_utc.tzinfo is not None:
        now_utc = now_utc.astimezone(timezone.utc).replace(tzinfo=None)

    with _lock:
        if not bypass_rate_limit:
            if (time.monotonic() - _last_collect_mono) < COLLECT_INTERVAL_SECONDS:
                return 0
            if _db_seconds_since_last_tick(db, now_utc) < COLLECT_INTERVAL_SECONDS:
                _last_collect_mono = time.monotonic()
                return 0

        items = quotes.values() if isinstance(quotes, dict) else quotes
        rows: list[IntradayTick] = []
        seen: set[str] = set()
        for q in items:
            if not isinstance(q, dict):
                continue
            sym = str(q.get("symbol") or "").strip().upper()
            price = q.get("price")
            if not sym or sym in seen or not isinstance(price, (int, float)) or price <= 0:
                continue
            seen.add(sym)
            vol = q.get("volume")
            rows.append(
                IntradayTick(
                    symbol=sym,
                    price=round(float(price), 2),
                    volume=int(vol) if isinstance(vol, (int, float)) and vol >= 0 else 0,
                    recorded_at=now_utc,
                )
            )
        if not rows:
            return 0
        db.add_all(rows)
        db.commit()
        _last_collect_mono = time.monotonic()
        return len(rows)


def collect_once_if_due(db: Session) -> int:
    """Fetch psx.com.pk/market-summary/ and store ticks if >= 60s elapsed since last poll."""
    global _last_collect_mono
    now_utc = _utcnow_naive()
    if (time.monotonic() - _last_collect_mono) < COLLECT_INTERVAL_SECONDS:
        return 0
    if _db_seconds_since_last_tick(db, now_utc) < COLLECT_INTERVAL_SECONDS:
        _last_collect_mono = time.monotonic()
        return 0

    try:
        now_pkt = datetime.now(_PKT)
        today_pkt = now_pkt.strftime("%Y-%m-%d")
        fetched_at = now_pkt.replace(microsecond=0).isoformat()
        with httpx.Client(timeout=12, follow_redirects=True) as client:
            resp = client.get(
                "https://www.psx.com.pk/market-summary/",
                headers={
                    "User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)",
                    "Cache-Control": "no-cache, no-store",
                    "Pragma": "no-cache",
                },
            )
            resp.raise_for_status()
        parsed = PSXLensProviderAdapter._parse_psx_summary_html(resp.text, today_pkt, fetched_at)
        quotes = parsed.get("quotes") or {}
        if not quotes:
            return 0
        return record_ticks_from_quotes(db, quotes, recorded_at=now_utc)
    except Exception as exc:
        logger.warning("Intraday collector skipped cycle: %s", exc)
        return 0


def _collect_sync() -> int:
    with SessionLocal() as db:
        return collect_once_if_due(db)


async def run_collector_loop() -> None:
    """Background loop that polls psx.com.pk every 60s while PSX market is open."""
    if os.getenv("VERCEL") or os.getenv("DISABLE_INTRADAY_COLLECTOR") == "1" or os.getenv("PYTEST_CURRENT_TEST"):
        return
    while True:
        try:
            if market_data_config.is_market_open_now():
                await asyncio.to_thread(_collect_sync)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("Intraday background loop error: %s", exc)
        await asyncio.sleep(COLLECT_INTERVAL_SECONDS)


def build_intraday_candles(db: Session, symbol: str, timeframe: str) -> list[dict]:
    """Build 1H or 4H OHLCV candles strictly from stored IntradayTick rows."""
    tf = timeframe.upper()
    if tf not in {"1H", "4H"}:
        return []
    ticks = db.scalars(
        select(IntradayTick)
        .where(IntradayTick.symbol == symbol.upper())
        .order_by(IntradayTick.recorded_at.asc(), IntradayTick.id.asc())
    ).all()
    if not ticks:
        return []

    buckets: dict[datetime, list[IntradayTick]] = {}
    order: list[datetime] = []
    for tick in ticks:
        rec = tick.recorded_at
        if rec.tzinfo is None:
            rec = rec.replace(tzinfo=timezone.utc)
        dt_pkt = rec.astimezone(_PKT)
        if tf == "1H":
            bucket_pkt = dt_pkt.replace(minute=0, second=0, microsecond=0)
        else:
            bucket_pkt = dt_pkt.replace(hour=(dt_pkt.hour // 4) * 4, minute=0, second=0, microsecond=0)
        if bucket_pkt not in buckets:
            order.append(bucket_pkt)
            buckets[bucket_pkt] = []
        buckets[bucket_pkt].append(tick)

    candles: list[dict] = []
    prev_cum_vol_by_day: dict[str, int] = {}
    for bucket_pkt in order:
        group = buckets[bucket_pkt]
        prices = [float(t.price) for t in group]
        day_key = bucket_pkt.strftime("%Y-%m-%d")
        last_cum_vol = max(0, int(group[-1].volume or 0))
        prev_cum = prev_cum_vol_by_day.get(day_key, 0)
        period_vol = max(0, last_cum_vol - prev_cum)
        if last_cum_vol > prev_cum:
            prev_cum_vol_by_day[day_key] = last_cum_vol
        ts_utc = bucket_pkt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        candles.append({
            "timestamp": ts_utc,
            "open": round(prices[0], 2),
            "high": round(max(prices), 2),
            "low": round(min(prices), 2),
            "close": round(prices[-1], 2),
            "volume": period_vol,
        })
    return candles
