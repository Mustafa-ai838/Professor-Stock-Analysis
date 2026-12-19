"""Intraday snapshot collector & PSX session-anchored 1H/4H candle builder."""

from __future__ import annotations

import asyncio
import logging
import math
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import SessionLocal
from ..models import IntradayTick
from .config import market_data_config
from .corporate_actions import CORPORATE_ACTIONS
from .psx_provider import PSXLensProviderAdapter

logger = logging.getLogger(__name__)

COLLECT_INTERVAL_SECONDS = 60

try:
    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    _PKT = timezone(timedelta(hours=5))

_lock = threading.Lock()
_last_collect_mono = 0.0


def get_allowed_intraday_symbols() -> set[str] | None:
    """Return explicit rollout allowlist from INTRADAY_ROLLOUT_SYMBOLS, or None for all symbols."""
    raw = (os.getenv("INTRADAY_ROLLOUT_SYMBOLS") or "*").strip()
    if not raw or raw == "*":
        return None
    syms = {token.strip().upper() for token in raw.split(",") if token.strip()}
    return syms or None


def is_intraday_symbol_enabled(symbol: str) -> bool:
    """Check whether 1H/4H intraday chart serving is enabled for the given symbol."""
    allowed = get_allowed_intraday_symbols()
    if allowed is None:
        return True
    return symbol.strip().upper() in allowed


def _to_pkt(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(_PKT)


def _to_utc_naive(dt: datetime) -> datetime:
    if dt.tzinfo is not None:
        return dt.astimezone(timezone.utc).replace(tzinfo=None)
    return dt


def _utcnow_naive() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def get_psx_session_bucket(
    dt_pkt: datetime,
    timeframe: str,
    *,
    holidays: set[str] | None = None,
) -> datetime | None:
    """Map a PKT timestamp onto its PSX session-anchored 1H or 4H bucket start (or None if off-session).

    PSX Continuous Trading Schedule (Asia/Karachi, UTC+05:00):
    - Mon-Thu: 09:30-15:30 PKT (+5m close-print grace <= 15:35 clamped to final bucket)
        * 1H: 09:30, 10:30, 11:30, 12:30, 13:30, 14:30 (6 exact 1h candles)
        * 4H: 09:30 (09:30-13:30, 4h), 13:30 (13:30-15:30, 2h)
    - Friday: Morning 09:30-12:00 (+5m grace <= 12:05) & Afternoon 14:30-16:30 (+5m grace <= 16:35)
        * 1H: 09:30, 10:30, 11:30 | 14:30, 15:30
        * 4H: 09:30 (09:30-12:00, 2.5h) | 14:30 (14:30-16:30, 2h)
    - Weekends, holidays, pre-open (< 09:30), Friday break (12:06-14:29), and post-close (> close+5m) return None.
    """
    tf = timeframe.upper()
    if tf not in {"1H", "4H"}:
        return None
    local = _to_pkt(dt_pkt)
    wd = local.weekday()
    if wd >= 5:
        return None
    day_str = local.strftime("%Y-%m-%d")
    if holidays and day_str in holidays:
        return None

    mins = local.hour * 60 + local.minute
    base = local.replace(hour=0, minute=0, second=0, microsecond=0)

    if wd < 4:
        # Mon-Thu continuous 09:30..15:30 (with 5m closing auction print tolerance to 15:35)
        if mins < 570 or mins > 935:
            return None
        offset = min(359, max(0, mins - 570))
        step = 60 if tf == "1H" else 240
        bucket_min = 570 + (offset // step) * step
        return base + timedelta(minutes=bucket_min)

    # Friday morning 09:30..12:00 (+5m grace -> 12:05)
    if 570 <= mins <= 725:
        offset = min(149, max(0, mins - 570))
        if tf == "1H":
            bucket_min = 570 + (offset // 60) * 60
        else:
            bucket_min = 570
        return base + timedelta(minutes=bucket_min)

    # Friday afternoon 14:30..16:30 (+5m grace -> 16:35)
    if 870 <= mins <= 995:
        offset = min(119, max(0, mins - 870))
        if tf == "1H":
            bucket_min = 870 + (offset // 60) * 60
        else:
            bucket_min = 870
        return base + timedelta(minutes=bucket_min)

    return None


def get_expected_day_buckets(
    day_str: str,
    timeframe: str,
    *,
    holidays: set[str] | None = None,
    cutoff_pkt: datetime | None = None,
) -> list[datetime]:
    """Return expected PSX session-anchored 1H or 4H bucket starts (PKT) for a single date."""
    tf = timeframe.upper()
    if tf not in {"1H", "4H"}:
        return []
    if holidays and day_str in holidays:
        return []
    try:
        day_base = datetime.strptime(day_str, "%Y-%m-%d").replace(tzinfo=_PKT)
    except ValueError:
        return []
    wd = day_base.weekday()
    if wd >= 5:
        return []
    if tf == "1H":
        starts_min = [570, 630, 690, 750, 810, 870] if wd < 4 else [570, 630, 690, 870, 930]
    else:
        starts_min = [570, 810] if wd < 4 else [570, 870]

    buckets = [day_base + timedelta(minutes=m) for m in starts_min]
    if cutoff_pkt is not None:
        cutoff_local = _to_pkt(cutoff_pkt)
        if cutoff_local.strftime("%Y-%m-%d") == day_str:
            buckets = [b for b in buckets if b <= cutoff_local]
    return buckets


def _db_seconds_since_last_tick(db: Session, now_utc: datetime) -> float:
    latest = db.scalar(select(func.max(IntradayTick.recorded_at)))
    if latest is None:
        return float("inf")
    latest_utc = _to_utc_naive(latest)
    return max(0.0, (now_utc - latest_utc).total_seconds())


def record_ticks_from_quotes(
    db: Session,
    quotes: dict[str, dict] | list[dict],
    recorded_at: datetime | None = None,
    bypass_rate_limit: bool = False,
    min_interval_seconds: int = COLLECT_INTERVAL_SECONDS,
) -> int:
    """Persist live price + cumulative volume ticks during PSX session hours (deduped per symbol/second)."""
    global _last_collect_mono
    now_utc = _to_utc_naive(recorded_at or _utcnow_naive()).replace(microsecond=0)
    now_pkt = _to_pkt(now_utc.replace(tzinfo=timezone.utc))
    today_pkt = now_pkt.strftime("%Y-%m-%d")
    interval = max(1, int(min_interval_seconds))

    if not bypass_rate_limit and get_psx_session_bucket(now_pkt, "1H") is None:
        return 0

    with _lock:
        if not bypass_rate_limit:
            if recorded_at is None and (time.monotonic() - _last_collect_mono) < interval:
                return 0
            if _db_seconds_since_last_tick(db, now_utc) < interval:
                if recorded_at is None:
                    _last_collect_mono = time.monotonic()
                return 0

        items = quotes.values() if isinstance(quotes, dict) else quotes
        candidates: list[tuple[str, float, int]] = []
        seen: set[str] = set()
        for q in items:
            if not isinstance(q, dict):
                continue
            sym = str(q.get("symbol") or "").strip().upper()
            if not sym or sym in seen:
                continue
            # Reject prior-day stale carryover quotes from polluting today's opening volume
            last_traded = q.get("last_traded")
            if isinstance(last_traded, str) and len(last_traded.strip()) >= 10:
                if last_traded.strip()[:10] != today_pkt and not bypass_rate_limit:
                    continue
            price = q.get("price")
            if not isinstance(price, (int, float)) or not math.isfinite(float(price)) or price <= 0:
                continue
            seen.add(sym)
            vol = q.get("volume")
            clean_vol = (
                min(2_147_483_647, int(vol))
                if isinstance(vol, (int, float)) and math.isfinite(float(vol)) and vol >= 0
                else 0
            )
            candidates.append((sym, round(float(price), 2), clean_vol))
        if not candidates:
            return 0

        # Guard against concurrent serverless writes or unchanged exchange source_timestamps
        existing_syms = set(
            db.scalars(
                select(IntradayTick.symbol).where(
                    IntradayTick.recorded_at == now_utc,
                    IntradayTick.symbol.in_([c[0] for c in candidates]),
                )
            ).all()
        )
        rows = [
            IntradayTick(
                symbol=sym,
                price=px,
                volume=clean_vol,
                recorded_at=now_utc,
            )
            for sym, px, clean_vol in candidates
            if sym not in existing_syms
        ]
        if not rows:
            _last_collect_mono = time.monotonic()
            return 0
        db.add_all(rows)
        db.commit()
        _last_collect_mono = time.monotonic()
        return len(rows)


def collect_once_if_due(db: Session, *, holidays: set[str] | None = None) -> int:
    """Fetch psx.com.pk/market-summary/ and store ticks if >= 60s elapsed during PSX session."""
    global _last_collect_mono
    now_utc = _utcnow_naive()
    now_pkt = _to_pkt(now_utc.replace(tzinfo=timezone.utc))
    if get_psx_session_bucket(now_pkt, "1H", holidays=holidays) is None:
        return 0
    if (time.monotonic() - _last_collect_mono) < COLLECT_INTERVAL_SECONDS:
        return 0
    if _db_seconds_since_last_tick(db, now_utc) < COLLECT_INTERVAL_SECONDS:
        _last_collect_mono = time.monotonic()
        return 0

    try:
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
        source_dt = _parse_iso_utc(parsed.get("source_timestamp"))
        rec_dt = _to_utc_naive(source_dt) if source_dt is not None else now_utc
        return record_ticks_from_quotes(db, quotes, recorded_at=rec_dt)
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


def _apply_intraday_corporate_actions(
    symbol: str,
    candles: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Adjust earlier intraday bars across an ex-date boundary within the intraday range without mid-day splits."""
    events = CORPORATE_ACTIONS.get(symbol.upper())
    if not events or len(candles) < 2:
        return candles, []

    day_keys = [_to_pkt(_parse_iso_utc(c["timestamp"]) or datetime.now(timezone.utc)).strftime("%Y-%m-%d") for c in candles]
    first_dt = day_keys[0]
    last_dt = day_keys[-1]
    out = [dict(c) for c in candles]
    cum_price_mult = [1.0] * len(out)
    cum_vol_mult = [1.0] * len(out)
    applied: list[dict[str, Any]] = []

    for ev_dt, factor, label in sorted(events, key=lambda item: item[0], reverse=True):
        if factor <= 0.0 or abs(factor - 1.0) < 1e-6 or ev_dt <= first_dt or ev_dt > last_dt:
            continue
        try:
            ev_date_obj = datetime.strptime(ev_dt, "%Y-%m-%d")
        except ValueError:
            continue

        expected_ret = (1.0 / factor) - 1.0
        cut_idx: int | None = None
        best_score: tuple[float, int] | None = None

        # Only examine day transitions (first candle of each trading day) to prevent mid-day cutoffs
        for idx in range(1, len(out)):
            if day_keys[idx] == day_keys[idx - 1]:
                continue
            try:
                bar_dt_obj = datetime.strptime(day_keys[idx], "%Y-%m-%d")
            except ValueError:
                continue
            day_delta = (bar_dt_obj - ev_date_obj).days
            if -5 <= day_delta <= 5:
                prev_c = float(out[idx - 1].get("close") or 0.0)
                cur_o = float(out[idx].get("open") or out[idx].get("close") or 0.0)
                if prev_c > 0.0 and cur_o > 0.0:
                    chg = (cur_o - prev_c) / prev_c
                    score = (abs(chg - expected_ret), abs(day_delta))
                    if factor >= 1.50 and chg <= -0.15 and (best_score is None or score < best_score):
                        best_score = score
                        cut_idx = idx
                    elif factor <= 0.70 and chg >= 0.30 and (best_score is None or score < best_score):
                        best_score = score
                        cut_idx = idx
        if cut_idx is None and 0.70 < factor < 1.50:
            for idx, dkey in enumerate(day_keys):
                if dkey >= ev_dt:
                    cut_idx = idx
                    break
        if cut_idx is None or cut_idx <= 0:
            continue

        inv_factor = 1.0 / factor
        for j in range(cut_idx):
            cum_price_mult[j] *= inv_factor
            cum_vol_mult[j] *= factor
        applied.append({"ex_date": day_keys[cut_idx], "hint_date": ev_dt, "factor": round(factor, 6), "label": label})

    if not applied:
        return out, []

    for j, bar in enumerate(out):
        pm = cum_price_mult[j]
        vm = cum_vol_mult[j]
        if abs(pm - 1.0) > 1e-9:
            op = round(bar["open"] * pm, 2)
            hi = round(bar["high"] * pm, 2)
            lo = round(bar["low"] * pm, 2)
            cl = round(bar["close"] * pm, 2)
            bar["open"] = op
            bar["high"] = max(hi, op, cl)
            bar["low"] = min(lo, op, cl)
            bar["close"] = cl
            bar["volume"] = max(0, int(round(bar["volume"] * vm)))
    applied.sort(key=lambda item: item["ex_date"])
    return out, applied


def merge_live_quote_into_intraday_candles(
    candles: list[dict[str, Any]],
    timeframe: str,
    live_quote: dict[str, Any] | None,
    *,
    holidays: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Update the active forming 1H/4H candle from a live quote without double-counting volume."""
    if not live_quote or not isinstance(live_quote, dict):
        return candles
    price = live_quote.get("price")
    if not isinstance(price, (int, float)) or not math.isfinite(float(price)) or price <= 0:
        return candles
    freshness = str(live_quote.get("freshness_status") or live_quote.get("status") or "").upper()
    if freshness not in {"LIVE"}:
        return candles

    q_dt_utc = _parse_iso_utc(live_quote.get("timestamp") or live_quote.get("updated_at")) or datetime.now(timezone.utc)
    q_pkt = _to_pkt(q_dt_utc)
    today_pkt = q_pkt.strftime("%Y-%m-%d")
    last_traded = str(live_quote.get("last_traded") or "")[:10]
    if last_traded and last_traded != today_pkt:
        return candles

    bucket_pkt = get_psx_session_bucket(q_pkt, timeframe, holidays=holidays)
    if bucket_pkt is None:
        return candles
    bucket_utc_str = bucket_pkt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    q_px = round(float(price), 2)
    raw_vol = live_quote.get("volume")
    q_cum_vol = int(raw_vol) if isinstance(raw_vol, (int, float)) and math.isfinite(float(raw_vol)) and raw_vol >= 0 else 0

    out = [dict(c) for c in candles]
    if out and bucket_utc_str < out[-1]["timestamp"]:
        # Never mutate finalized historical candles with an older quote timestamp
        return out

    # Cumulative volume already attributed to earlier buckets on today_pkt
    prior_day_vol = 0
    for c in out:
        c_dt = _parse_iso_utc(c["timestamp"])
        if c_dt and _to_pkt(c_dt).strftime("%Y-%m-%d") == today_pkt:
            if c["timestamp"] == bucket_utc_str:
                continue
            prior_day_vol += int(c.get("volume") or 0)

    if out and out[-1]["timestamp"] == bucket_utc_str:
        cur = out[-1]
        cur["high"] = max(float(cur["high"]), q_px)
        cur["low"] = min(float(cur["low"]), q_px)
        cur["close"] = q_px
        if q_cum_vol > 0:
            cur["volume"] = max(int(cur.get("volume") or 0), max(0, q_cum_vol - prior_day_vol))
        return out

    # Start of a brand-new active bucket
    new_vol = max(0, q_cum_vol - prior_day_vol) if q_cum_vol > 0 else 0
    out.append({
        "timestamp": bucket_utc_str,
        "open": q_px,
        "high": q_px,
        "low": q_px,
        "close": q_px,
        "volume": new_vol,
    })
    return out


def build_intraday_candles_with_meta(
    db: Session,
    symbol: str,
    timeframe: str,
    *,
    holidays: set[str] | None = None,
    trading_days: set[str] | None = None,
    live_quote: dict[str, Any] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build verified session-anchored 1H/4H OHLCV candles + honest coverage metadata."""
    tf = timeframe.upper()
    norm_sym = symbol.strip().upper()
    empty_meta: dict[str, Any] = {
        "intraday_source": "unavailable",
        "session_anchoring": "PSX PKT 09:30 (Mon-Thu 09:30-15:30; Fri 09:30-12:00 / 14:30-16:30)",
        "tick_count": 0,
        "valid_session_ticks": 0,
        "dropped_off_session": 0,
        "days_covered": 0,
        "sparse_days": 0,
        "complete_candles": 0,
        "single_tick_candles": 0,
        "flat_ohlc_candles": 0,
        "expected_session_buckets": 0,
        "missing_session_buckets": 0,
        "coverage_pct": 0.0,
        "partial_coverage": False,
        "earliest_tick": None,
        "latest_tick": None,
        "corporate_actions": [],
    }
    if tf not in {"1H", "4H"}:
        return [], empty_meta
    if not is_intraday_symbol_enabled(norm_sym):
        return [], {**empty_meta, "rollout_gated": True}

    ticks = db.scalars(
        select(IntradayTick)
        .where(IntradayTick.symbol == norm_sym)
        .order_by(IntradayTick.recorded_at.asc(), IntradayTick.id.asc())
    ).all()

    # Deduplicate exact timestamp duplicates (keep latest id on exact same UTC second) and enforce valid price/vol
    deduped: dict[datetime, tuple[int, float, int]] = {}
    for tick in ticks:
        rec = tick.recorded_at
        if rec is None:
            continue
        rec_utc = rec.replace(tzinfo=timezone.utc) if rec.tzinfo is None else rec.astimezone(timezone.utc)
        px_val = tick.price
        if px_val is None or not math.isfinite(float(px_val)) or float(px_val) <= 0:
            continue
        vol_val = int(tick.volume or 0)
        if vol_val < 0:
            continue
        tid = int(tick.id or 0)
        prev_entry = deduped.get(rec_utc)
        if prev_entry is None or tid >= prev_entry[0]:
            deduped[rec_utc] = (tid, round(float(px_val), 2), vol_val)

    buckets: dict[datetime, list[tuple[float, int]]] = {}
    order: list[datetime] = []
    ticks_per_day: dict[str, int] = {}
    dropped_off_session = 0
    valid_session_ticks = 0
    earliest_tick_pkt: str | None = None
    latest_tick_pkt: str | None = None

    for rec_utc in sorted(deduped):
        _, px, vol = deduped[rec_utc]
        dt_pkt = rec_utc.astimezone(_PKT)
        bucket_pkt = get_psx_session_bucket(dt_pkt, tf, holidays=holidays)
        if bucket_pkt is None:
            dropped_off_session += 1
            continue
        valid_session_ticks += 1
        ts_pkt_str = dt_pkt.isoformat()
        if earliest_tick_pkt is None:
            earliest_tick_pkt = ts_pkt_str
        latest_tick_pkt = ts_pkt_str
        day_str = dt_pkt.strftime("%Y-%m-%d")
        ticks_per_day[day_str] = ticks_per_day.get(day_str, 0) + 1
        if bucket_pkt not in buckets:
            order.append(bucket_pkt)
            buckets[bucket_pkt] = []
        buckets[bucket_pkt].append((px, vol))

    candles: list[dict[str, Any]] = []
    cum_vol_by_day: dict[str, int] = {}
    for bucket_pkt in order:
        group = buckets[bucket_pkt]
        prices = [p for p, _ in group]
        day_key = bucket_pkt.strftime("%Y-%m-%d")
        prev_cum = cum_vol_by_day.get(day_key, 0)
        bucket_cum_max = max((v for _, v in group), default=0)
        effective_cum = max(prev_cum, bucket_cum_max)
        period_vol = max(0, effective_cum - prev_cum)
        cum_vol_by_day[day_key] = effective_cum
        ts_utc = bucket_pkt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        candles.append({
            "timestamp": ts_utc,
            "open": round(prices[0], 2),
            "high": round(max(prices), 2),
            "low": round(min(prices), 2),
            "close": round(prices[-1], 2),
            "volume": period_vol,
        })

    pre_live_count = len(candles)
    ticks_per_candle = [len(buckets[b]) for b in order]
    if live_quote:
        candles = merge_live_quote_into_intraday_candles(candles, tf, live_quote, holidays=holidays)
        if len(candles) > pre_live_count:
            ticks_per_candle.extend([1] * (len(candles) - pre_live_count))

    candles, ca_applied = _apply_intraday_corporate_actions(norm_sym, candles)

    single_tick_candles = sum(1 for n in ticks_per_candle if n == 1)
    complete_candles = sum(1 for n in ticks_per_candle if n >= 2)
    flat_ohlc_candles = sum(
        1 for c in candles if c["open"] == c["high"] == c["low"] == c["close"]
    )

    expected_buckets = 0
    if candles:
        first_dt_utc = _parse_iso_utc(candles[0]["timestamp"])
        last_dt_utc = _parse_iso_utc(candles[-1]["timestamp"])
        cutoff_pkt = _to_pkt(_parse_iso_utc(latest_tick_pkt) or last_dt_utc or datetime.now(timezone.utc))
        if first_dt_utc and last_dt_utc:
            cur_day = _to_pkt(first_dt_utc).date()
            end_day = cutoff_pkt.date()
            while cur_day <= end_day:
                d_str = cur_day.strftime("%Y-%m-%d")
                if trading_days is None or d_str in trading_days:
                    expected_buckets += len(
                        get_expected_day_buckets(
                            d_str,
                            tf,
                            holidays=holidays,
                            cutoff_pkt=cutoff_pkt if cur_day == end_day else None,
                        )
                    )
                cur_day += timedelta(days=1)

    expected_buckets = max(expected_buckets, len(candles))
    missing_session_buckets = max(0, expected_buckets - len(candles))
    coverage_pct = round(100.0 * len(candles) / expected_buckets, 1) if expected_buckets > 0 else 0.0
    sparse_days = sum(1 for c in ticks_per_day.values() if c < 15)
    meta = {
        "intraday_source": "collected_ticks" if candles else "unavailable",
        "session_anchoring": "PSX PKT 09:30 (Mon-Thu 09:30-15:30; Fri 09:30-12:00 / 14:30-16:30)",
        "tick_count": len(ticks),
        "valid_session_ticks": valid_session_ticks,
        "dropped_off_session": dropped_off_session,
        "days_covered": len(ticks_per_day),
        "sparse_days": sparse_days,
        "complete_candles": complete_candles,
        "single_tick_candles": single_tick_candles,
        "flat_ohlc_candles": flat_ohlc_candles,
        "expected_session_buckets": expected_buckets,
        "missing_session_buckets": missing_session_buckets,
        "coverage_pct": coverage_pct,
        "partial_coverage": (sparse_days > 0) or (single_tick_candles > 0) or (missing_session_buckets > 0),
        "earliest_tick": earliest_tick_pkt,
        "latest_tick": latest_tick_pkt,
        "corporate_actions": ca_applied,
    }
    return candles, meta


def build_intraday_candles(
    db: Session,
    symbol: str,
    timeframe: str,
    *,
    holidays: set[str] | None = None,
) -> list[dict[str, Any]]:
    """Build verified session-anchored 1H or 4H OHLCV candles from stored IntradayTick rows."""
    candles, _ = build_intraday_candles_with_meta(db, symbol, timeframe, holidays=holidays)
    return candles
