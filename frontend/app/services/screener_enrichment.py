"""Timeframe OHLCV metrics and corporate announcement/dividend enrichment for the Screener."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from .indicators import calculate_latest_rsi

logger = logging.getLogger(__name__)

_PKT = timezone(timedelta(hours=5))
_CACHE_DIR = Path("/tmp") if os.getenv("VERCEL") else Path(__file__).resolve().parents[2]
_TF_CACHE_FILE = _CACHE_DIR / ".screener_tf_cache.json"
_CORP_CACHE_FILE = _CACHE_DIR / ".screener_corp_cache.json"

_TF_TTL_SECONDS = 4 * 3600
_CORP_TTL_SECONDS = 12 * 3600
_SERIES_CACHE_VERSION = 2
_SPLIT_DROP_THRESHOLD = -0.38

_tf_lock = threading.RLock()
_corp_lock = threading.RLock()
_memory_tf_cache: dict[str, Any] | None = None
_live_metrics_memo: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
_eod_long_cache: dict[str, list[tuple[str, float]]] | None = None
_memory_corp_cache: dict[str, dict[str, Any]] | None = None
_warm_started = False


def _load_long_eod_stocks() -> dict[str, list[tuple[str, float]]]:
    global _eod_long_cache
    if _eod_long_cache is not None:
        return _eod_long_cache
    data_path = Path(__file__).resolve().parents[1] / "data" / "sector_history_eod.json"
    loaded: dict[str, list[tuple[str, float]]] = {}
    try:
        if data_path.exists():
            raw = json.loads(data_path.read_text(encoding="utf-8")).get("stocks", {})
            if isinstance(raw, dict):
                for sym, info in raw.items():
                    bars = info.get("bars") if isinstance(info, dict) else None
                    if isinstance(bars, list):
                        loaded[sym.upper()] = [
                            (str(b[0])[:10], round(float(b[1]), 4))
                            for b in bars
                            if isinstance(b, (list, tuple)) and len(b) >= 2 and float(b[1]) > 0
                        ]
    except Exception as exc:
        logger.debug("Could not load long EOD history: %s", exc)
    _eod_long_cache = loaded
    return _eod_long_cache


def _adjust_series_splits(cleaned: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Adjust out unadjusted splits/bonuses (>= 38% single-day close drop) backwards."""
    if len(cleaned) < 2:
        return cleaned
    for idx in range(1, len(cleaned)):
        prev_close = cleaned[idx - 1]["close"]
        cur_close = cleaned[idx]["close"]
        if prev_close <= 0:
            continue
        if (cur_close - prev_close) / prev_close <= _SPLIT_DROP_THRESHOLD:
            factor = cur_close / prev_close
            for j in range(idx):
                cleaned[j]["close"] = round(cleaned[j]["close"] * factor, 4)
    return cleaned


def _pkt_today() -> str:
    return datetime.now(_PKT).strftime("%Y-%m-%d")


def _number(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _integer(value: Any) -> int | None:
    num = _number(value)
    return None if num is None else int(round(num))


def _base_url() -> str:
    return os.getenv("PSX_LENS_BASE_URL", "https://api.psxlens.com").rstrip("/")


def _client(timeout_sec: float = 12.0, max_conn: int = 24) -> httpx.Client:
    return httpx.Client(
        base_url=_base_url(),
        headers={"User-Agent": "ProfessorStocks/1.0"},
        timeout=timeout_sec,
        limits=httpx.Limits(max_connections=max_conn, max_keepalive_connections=max_conn),
    )


def _prepare_cleaned_bars(symbol: str | None, bars: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize remote daily bars, prepend 12Y EOD history when available, and adjust splits."""
    by_date: dict[str, dict[str, Any]] = {}
    for point in bars:
        if isinstance(point, dict):
            date = point.get("date")
            close = _number(point.get("close"))
            vol = _integer(point.get("volume"))
        elif isinstance(point, (list, tuple)) and len(point) >= 2:
            date = point[0]
            close = _number(point[1])
            vol = _integer(point[2]) if len(point) >= 3 else 0
        else:
            continue
        if not isinstance(date, str) or close is None or close <= 0:
            continue
        dt_str = date[:10]
        by_date[dt_str] = {
            "date": dt_str,
            "close": round(close, 4),
            "volume": max(0, vol or 0),
        }

    if symbol:
        long_bars = _load_long_eod_stocks().get(symbol.upper())
        if long_bars:
            scale = 1.0
            if by_date:
                first_remote = min(by_date)
                overlaps = [
                    by_date[dt]["close"] / cl
                    for dt, cl in long_bars
                    if dt in by_date and cl > 0
                ]
                if overlaps:
                    overlaps.sort()
                    ratio = overlaps[len(overlaps) // 2]
                    if abs(ratio - 1.0) >= 0.30:
                        scale = ratio
            else:
                first_remote = "9999-12-31"
            for dt, cl in long_bars:
                if dt < first_remote and dt not in by_date:
                    by_date[dt] = {
                        "date": dt,
                        "close": round(cl * scale, 4),
                        "volume": 0,
                    }

    cleaned = [by_date[d] for d in sorted(by_date)]
    return _adjust_series_splits(cleaned)


def _compute_symbol_timeframes(
    bars: list[dict[str, Any]],
    spot_price: float,
    spot_change: float | None,
    spot_change_pct: float,
    spot_volume: int | None,
    last_traded: str | None,
    precleaned: bool = False,
) -> dict[str, Any]:
    """Compute genuine Daily, Weekly, and Monthly metrics from split-adjusted historical OHLCV bars."""
    if precleaned:
        cleaned = [{"date": b["date"], "close": b["close"], "volume": b["volume"]} for b in bars]
    else:
        cleaned = _prepare_cleaned_bars(None, bars)

    # Ensure the latest session aligns cleanly with the live/delayed quote snapshot
    day_str = last_traded[:10] if isinstance(last_traded, str) and len(last_traded) >= 10 else None
    if day_str:
        if cleaned and cleaned[-1]["date"] == day_str:
            cleaned[-1]["close"] = round(spot_price, 2)
            if spot_volume is not None:
                cleaned[-1]["volume"] = max(0, spot_volume)
        elif not cleaned or day_str > cleaned[-1]["date"]:
            cleaned.append({
                "date": day_str,
                "close": round(spot_price, 2),
                "volume": max(0, spot_volume or 0),
            })

    dc = [b["close"] for b in cleaned]
    dv = [b["volume"] for b in cleaned]

    daily_price = round(spot_price, 2)
    daily_change = (
        round(spot_change, 2)
        if spot_change is not None
        else (round(dc[-1] - dc[-2], 2) if len(dc) >= 2 else None)
    )
    daily_change_pct = round(spot_change_pct, 2)
    daily_volume = spot_volume if spot_volume is not None else (dv[-1] if dv else None)
    rsi_daily = calculate_latest_rsi(dc) if len(dc) >= 15 else None

    if len(dc) >= 5:
        w_slice = dc[-5:]
        w_vol_slice = dv[-5:]
        weekly_price = round(sum(w_slice) / len(w_slice), 2)
        w_ref = dc[-6] if len(dc) >= 6 else dc[0]
        weekly_change = round(dc[-1] - w_ref, 2)
        weekly_change_pct = round(((dc[-1] - w_ref) / w_ref) * 100, 2) if w_ref > 0 else 0.0
        weekly_volume = sum(w_vol_slice)
    else:
        weekly_price = daily_price
        weekly_change = daily_change
        weekly_change_pct = daily_change_pct
        weekly_volume = daily_volume

    weekly_map: dict[tuple[int, int], float] = {}
    weekly_order: list[tuple[int, int]] = []
    for bar in cleaned:
        try:
            iso = datetime.strptime(bar["date"], "%Y-%m-%d").isocalendar()
            key = (iso.year, iso.week)
        except ValueError:
            continue
        if key not in weekly_map:
            weekly_order.append(key)
        weekly_map[key] = bar["close"]
    weekly_closes = [weekly_map[k] for k in weekly_order]
    rsi_weekly = calculate_latest_rsi(weekly_closes) if len(weekly_closes) >= 15 else None

    if len(dc) >= 10:
        m_slice = dc[-21:]
        m_vol_slice = dv[-21:]
        monthly_price = round(sum(m_slice) / len(m_slice), 2)
        m_ref = dc[-22] if len(dc) >= 22 else dc[0]
        monthly_change = round(dc[-1] - m_ref, 2)
        monthly_change_pct = round(((dc[-1] - m_ref) / m_ref) * 100, 2) if m_ref > 0 else 0.0
        monthly_volume = sum(m_vol_slice)
    else:
        monthly_price = daily_price
        monthly_change = daily_change
        monthly_change_pct = daily_change_pct
        monthly_volume = daily_volume

    monthly_map: dict[str, float] = {}
    monthly_order: list[str] = []
    for bar in cleaned:
        ym = bar["date"][:7]
        if ym not in monthly_map:
            monthly_order.append(ym)
        monthly_map[ym] = bar["close"]
    monthly_closes = [monthly_map[k] for k in monthly_order]
    rsi_monthly = calculate_latest_rsi(monthly_closes) if len(monthly_closes) >= 15 else None

    return {
        "daily_price": daily_price,
        "daily_change": daily_change,
        "daily_change_pct": daily_change_pct,
        "daily_volume": daily_volume,
        "rsi_daily": rsi_daily,
        "weekly_price": weekly_price,
        "weekly_change": weekly_change,
        "weekly_change_pct": weekly_change_pct,
        "weekly_volume": weekly_volume,
        "rsi_weekly": rsi_weekly,
        "monthly_price": monthly_price,
        "monthly_change": monthly_change,
        "monthly_change_pct": monthly_change_pct,
        "monthly_volume": monthly_volume,
        "rsi_monthly": rsi_monthly,
    }


def _read_disk_json(path: Path) -> dict[str, Any] | None:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
    except Exception:
        pass
    return None


def _write_disk_json(path: Path, payload: dict[str, Any]) -> None:
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")), encoding="utf-8")
        tmp.replace(path)
    except Exception as exc:
        logger.debug("Could not write cache file %s: %s", path.name, exc)


def _apply_live_metrics(
    by_sym: dict[str, dict[str, Any]],
    series_map: dict[str, list[dict[str, Any]]],
) -> dict[str, dict[str, Any]]:
    """Compute/update RSI and timeframe prices against the latest live spot quote per symbol."""
    out: dict[str, dict[str, Any]] = {}
    for sym, stock in by_sym.items():
        bars = series_map.get(sym)
        if not bars:
            continue
        spot_price = float(stock["price"])
        spot_change = _number(stock.get("change"))
        spot_chg_pct = float(stock["change_pct"])
        spot_vol = _integer(stock.get("volume"))
        last_traded = stock.get("last_traded")
        tail_sig = bars[-1]["date"] if bars else ""
        sig = (len(bars), tail_sig, round(spot_price, 2), spot_vol, str(last_traded or "")[:10])
        cached = _live_metrics_memo.get(sym)
        if cached is not None and cached[0] == sig:
            out[sym] = cached[1]
            continue
        metrics = _compute_symbol_timeframes(
            bars=bars,
            spot_price=spot_price,
            spot_change=spot_change,
            spot_change_pct=spot_chg_pct,
            spot_volume=spot_vol,
            last_traded=last_traded,
            precleaned=True,
        )
        _live_metrics_memo[sym] = (sig, metrics)
        out[sym] = metrics
    return out


def export_raw_tf_snapshot() -> dict[str, Any] | None:
    """Return compact session raw OHLCV series cache if populated for DB persistence."""
    with _tf_lock:
        if _memory_tf_cache and _memory_tf_cache.get("version") == _SERIES_CACHE_VERSION:
            raw = _memory_tf_cache.get("raw")
            if isinstance(raw, dict) and len(raw) >= 100:
                return {
                    "version": _SERIES_CACHE_VERSION,
                    "fetched_at": _memory_tf_cache.get("fetched_at"),
                    "session_date": _memory_tf_cache.get("session_date"),
                    "raw": raw,
                }
        disk = _read_disk_json(_TF_CACHE_FILE)
        if disk and disk.get("version") == _SERIES_CACHE_VERSION and isinstance(disk.get("raw"), dict) and len(disk["raw"]) >= 100:
            return disk
    return None


def hydrate_tf_cache_from_snapshot(snapshot: dict[str, Any] | None) -> bool:
    """Warm memory timeframe cache from a DB MarketSnapshot so cold Vercel containers avoid 30s timeouts."""
    global _memory_tf_cache
    if not isinstance(snapshot, dict) or snapshot.get("version") != _SERIES_CACHE_VERSION:
        return False
    raw = snapshot.get("raw")
    if not isinstance(raw, dict) or len(raw) < 100:
        return False
    today = _pkt_today()
    now = time.time()
    fetched_at = float(snapshot.get("fetched_at") or 0)
    with _tf_lock:
        if _memory_tf_cache is not None and isinstance(_memory_tf_cache.get("series"), dict) and len(_memory_tf_cache["series"]) >= 100:
            return True
        rebuilt = {
            sym.upper(): _prepare_cleaned_bars(sym, pts)
            for sym, pts in raw.items()
            if isinstance(sym, str) and pts
        }
        if not rebuilt:
            return False
        _memory_tf_cache = {
            "version": _SERIES_CACHE_VERSION,
            "fetched_at": fetched_at or now,
            "session_date": snapshot.get("session_date") or today,
            "raw": raw,
            "series": rebuilt,
        }
        _live_metrics_memo.clear()
        return True


def get_timeframe_metrics_map(stocks: list[dict[str, Any]], blocking: bool = True) -> dict[str, dict[str, Any]]:
    """Return live timeframe metrics per symbol, caching multi-year history once per session."""
    global _memory_tf_cache
    now = time.time()
    today = _pkt_today()
    by_sym = {s["symbol"].upper(): s for s in stocks if isinstance(s.get("symbol"), str)}
    if not by_sym:
        return {}

    with _tf_lock:
        if _memory_tf_cache is None:
            disk = _read_disk_json(_TF_CACHE_FILE)
            if disk and disk.get("version") == _SERIES_CACHE_VERSION:
                if isinstance(disk.get("series"), dict):
                    _memory_tf_cache = disk
                elif isinstance(disk.get("raw"), dict):
                    rebuilt = {
                        sym: _prepare_cleaned_bars(sym, pts)
                        for sym, pts in disk["raw"].items()
                        if pts
                    }
                    _memory_tf_cache = {**disk, "series": rebuilt}

        cache_ok = (
            _memory_tf_cache is not None
            and _memory_tf_cache.get("version") == _SERIES_CACHE_VERSION
            and (now - float(_memory_tf_cache.get("fetched_at", 0))) < _TF_TTL_SECONDS
            and _memory_tf_cache.get("session_date") == today
        )
        if cache_ok and _memory_tf_cache is not None:
            series_map: dict[str, list[dict[str, Any]]] = _memory_tf_cache["series"]
            missing_syms = [s for s in by_sym if s not in series_map]
            if not missing_syms:
                return _apply_live_metrics(by_sym, series_map)

        if not blocking and _memory_tf_cache and isinstance(_memory_tf_cache.get("series"), dict):
            return _apply_live_metrics(by_sym, _memory_tf_cache["series"])

        symbols = list(by_sym.keys())
        # PSX Lens /v1/prices rejects >25 unique symbols per request with 400
        chunks = [symbols[i:i + 25] for i in range(0, len(symbols), 25)]
        bars_by_symbol: dict[str, list[dict[str, Any]]] = {}

        try:
            with _client(timeout_sec=14.0, max_conn=24) as client:
                def fetch_chunk(chunk: list[str]) -> dict[str, Any]:
                    for attempt in range(2):
                        try:
                            resp = client.get(
                                "/v1/prices",
                                params={"symbols": ",".join(chunk), "limit": 500},
                            )
                            resp.raise_for_status()
                            return resp.json()
                        except Exception:
                            if attempt == 1:
                                return {}
                            time.sleep(0.15)
                    return {}

                pool = ThreadPoolExecutor(max_workers=12)
                futures = [pool.submit(fetch_chunk, chunk) for chunk in chunks]
                try:
                    for fut in as_completed(futures, timeout=16.0):
                        payload = fut.result()
                        data_map = payload.get("data") if isinstance(payload, dict) else None
                        if not isinstance(data_map, dict):
                            continue
                        for sym, item in data_map.items():
                            if isinstance(item, dict) and isinstance(item.get("data"), list):
                                bars_by_symbol[sym.upper()] = item["data"]
                except TimeoutError:
                    logger.warning("Screener batched price enrichment hit 12s deadline (%d symbols loaded).", len(bars_by_symbol))
                finally:
                    pool.shutdown(wait=False, cancel_futures=True)
        except Exception as exc:
            logger.warning("Screener batched price enrichment fell back cleanly: %s", exc)
            if _memory_tf_cache and isinstance(_memory_tf_cache.get("series"), dict):
                return _apply_live_metrics(by_sym, _memory_tf_cache["series"])
            return {}

        if not bars_by_symbol and _memory_tf_cache and isinstance(_memory_tf_cache.get("series"), dict):
            return _apply_live_metrics(by_sym, _memory_tf_cache["series"])

        # Keep compact [date, close, vol] tuples in disk/memory cache while stitching 12Y EOD in memory
        raw_cache = dict(_memory_tf_cache.get("raw", {})) if _memory_tf_cache and _memory_tf_cache.get("version") == _SERIES_CACHE_VERSION else {}
        series_map: dict[str, list[dict[str, Any]]] = dict(_memory_tf_cache.get("series", {})) if _memory_tf_cache and _memory_tf_cache.get("version") == _SERIES_CACHE_VERSION else {}

        for sym in by_sym:
            raw_bars = bars_by_symbol.get(sym)
            if raw_bars is None and sym in series_map:
                continue
            compact: list[list[Any]] = []
            for pt in raw_bars or []:
                if not isinstance(pt, dict):
                    continue
                dt = pt.get("date")
                cl = _number(pt.get("close"))
                if not isinstance(dt, str) or cl is None or cl <= 0:
                    continue
                compact.append([dt[:10], round(cl, 4), max(0, _integer(pt.get("volume")) or 0)])
            if compact:
                raw_cache[sym] = compact
            cleaned = _prepare_cleaned_bars(sym, raw_bars or raw_cache.get(sym, []))
            if cleaned:
                series_map[sym] = cleaned

        if len(series_map) >= 100 or not _memory_tf_cache:
            _memory_tf_cache = {
                "version": _SERIES_CACHE_VERSION,
                "fetched_at": now,
                "session_date": today,
                "raw": raw_cache,
                "series": series_map,
            }
            _live_metrics_memo.clear()
            if len(series_map) >= 100:
                _write_disk_json(
                    _TF_CACHE_FILE,
                    {
                        "version": _SERIES_CACHE_VERSION,
                        "fetched_at": now,
                        "session_date": today,
                        "raw": raw_cache,
                    },
                )
        return _apply_live_metrics(by_sym, series_map)


def _is_financial_results_title(title: str) -> bool:
    tl = title.lower()
    if any(bad in tl for bad in ("revoked", "other than financial", "rescheduled", "postponed", "board meeting")):
        return False
    return any(
        kw in tl
        for kw in (
            "financial result",
            "financial results",
            "quarterly report",
            "annual report",
            "half year ended",
            "nine months ended",
            "quarter ended",
            "year ended",
            "condensed interim",
            "accounts for the",
        )
    )


def _is_upcoming_dividend_declaration(title: str) -> bool:
    tl = title.lower()
    if any(bad in tl for bad in ("credit of", "unclaimed", "revoked", "advertisement", "despatch", "dispatch", "physical")):
        return False
    return any(
        kw in tl
        for kw in (
            "interim cash dividend",
            "final cash dividend",
            "cash dividend",
            "declaration of dividend",
            "book closure",
        )
    )


def _is_upcoming_results_bm(title: str) -> bool:
    tl = title.lower()
    if any(bad in tl for bad in ("other than financial", "revoked", "postponed", "in progress")):
        return False
    return "board meeting" in tl or "closed period" in tl


def extract_corporate_info(
    symbol: str,
    dividends_payload: dict[str, Any] | None,
    announcements: list[dict[str, Any]],
    calendar_row: dict[str, Any] | None,
    stock: dict[str, Any],
    today_str: str | None = None,
) -> dict[str, Any]:
    """Build exact Last/Next Dividend and Last/Next Earning Date fields without guessing."""
    today = today_str or _pkt_today()
    history = dividends_payload.get("history") if isinstance(dividends_payload, dict) else []
    history = [row for row in (history or []) if isinstance(row, dict)]
    history.sort(key=lambda r: str(r.get("ex_date") or r.get("announced_date") or ""), reverse=True)

    last_div_amount: float | None = None
    last_div_date: str | None = None
    last_div_note: str | None = None
    next_div_amount: float | None = None
    next_div_date: str | None = None
    next_div_note: str | None = None

    # Calendar upcoming payout (highest authority when scheduled)
    if isinstance(calendar_row, dict):
        cal_date = calendar_row.get("ex_date") or calendar_row.get("last_buy_date")
        if isinstance(cal_date, str) and cal_date >= today:
            next_div_date = cal_date
            next_div_amount = _number(calendar_row.get("dps"))
            next_div_note = "Ex-Date"

    past_divs = []
    future_divs = []
    for row in history:
        ex_d = row.get("ex_date")
        ann_d = row.get("announced_date")
        d = ex_d if isinstance(ex_d, str) else (ann_d if isinstance(ann_d, str) else "")
        if d and d > today:
            future_divs.append((d, row))
        else:
            past_divs.append((d, row))

    if not next_div_date and future_divs:
        d, row = future_divs[-1]
        next_div_date = d
        next_div_amount = _number(row.get("dps"))
        next_div_note = "Upcoming Ex-Date"

    if past_divs:
        d, latest = past_divs[0]
        last_div_date = d or None
        last_div_amount = _number(latest.get("dps"))
        last_div_note = latest.get("raw") if isinstance(latest.get("raw"), str) else None
        if last_div_amount is None:
            for _, older in past_divs:
                cand = _number(older.get("dps"))
                if cand is not None:
                    last_div_amount = cand
                    break
            if last_div_amount is None:
                last_div_amount = _number((dividends_payload or {}).get("trailing_12m_dps")) or _number(stock.get("latest_dividend"))
                if last_div_amount is not None and not last_div_note:
                    last_div_note = "12M DPS"
    else:
        t12 = _number(stock.get("latest_dividend"))
        if t12 is not None and t12 > 0:
            last_div_amount = t12
            last_div_note = "Trailing 12M"

    clean_anns = [a for a in announcements if isinstance(a, dict) and isinstance(a.get("title"), str)]
    clean_anns.sort(key=lambda a: str(a.get("date") or a.get("published_at") or ""), reverse=True)

    # Check recently declared dividend announcement if not already slated above
    if not next_div_date:
        cutoff_14d = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=14)).strftime("%Y-%m-%d")
        for ann in clean_anns:
            adate = str(ann.get("date") or "")[:10]
            if adate >= cutoff_14d and _is_upcoming_dividend_declaration(ann["title"]):
                if not last_div_date or adate > last_div_date:
                    next_div_date = adate
                    next_div_note = "Declared"
                    break

    last_earning_date: str | None = None
    last_earning_note: str | None = None
    for ann in clean_anns:
        adate = str(ann.get("date") or ann.get("published_at") or "")[:10]
        if adate and adate <= today and _is_financial_results_title(ann["title"]):
            last_earning_date = adate
            last_earning_note = ann["title"]
            break

    next_earning_date: str | None = None
    next_earning_note: str | None = None
    cutoff_14d = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=14)).strftime("%Y-%m-%d")
    for ann in clean_anns:
        ev = ann.get("event_date")
        adate = str(ann.get("date") or "")[:10]
        title = ann["title"]
        if isinstance(ev, str) and ev[:10] >= today and ("board" in title.lower() or "financial" in title.lower() or "result" in title.lower()):
            next_earning_date = ev[:10]
            next_earning_note = title
            break
        if adate >= cutoff_14d and (not last_earning_date or adate > last_earning_date) and _is_upcoming_results_bm(title):
            next_earning_date = adate
            next_earning_note = "Board Meeting Notice"
            break

    return {
        "last_dividend_amount": last_div_amount,
        "last_dividend_date": last_div_date,
        "last_dividend_note": last_div_note,
        "next_dividend_amount": next_div_amount,
        "next_dividend_date": next_div_date,
        "next_dividend_note": next_div_note,
        "last_earning_date": last_earning_date,
        "last_earning_note": last_earning_note,
        "next_earning_date": next_earning_date,
        "next_earning_note": next_earning_note,
    }


def enrich_corporate_slice(
    target_stocks: list[dict[str, Any]],
    calendar_rows: dict[str, dict[str, Any]] | None = None,
    skip_network: bool = False,
) -> dict[str, dict[str, Any]]:
    """Enrich visible screener stocks with real announcements and dividends, cached on disk."""
    global _memory_corp_cache
    now = time.time()

    with _corp_lock:
        if _memory_corp_cache is None:
            disk = _read_disk_json(_CORP_CACHE_FILE)
            _memory_corp_cache = disk.get("symbols", {}) if disk and isinstance(disk.get("symbols"), dict) else {}

        missing = [
            s for s in target_stocks
            if isinstance(s.get("symbol"), str)
            and (
                s["symbol"] not in _memory_corp_cache
                or (now - float(_memory_corp_cache[s["symbol"]].get("_fetched_at", 0))) >= _CORP_TTL_SECONDS
            )
        ]

    if missing and not skip_network:
        cal_map = calendar_rows or {}
        fetched: dict[str, dict[str, Any]] = {}
        try:
            # Cap uncached corporate HTTP calls + strict 2.5s deadline so Vercel never hits 504
            batch_missing = missing[:12]
            with _client(timeout_sec=2.5, max_conn=16) as client:
                def load_one(stock: dict[str, Any]) -> tuple[str, dict[str, Any]]:
                    sym = stock["symbol"]
                    anns: list[Any] = []
                    try:
                        ann_resp = client.get(f"/v1/announcements/{sym}", params={"limit": 15})
                        if ann_resp.status_code == 200:
                            anns = ann_resp.json().get("data", [])
                    except Exception:
                        pass
                    div_payload = None
                    if stock.get("latest_dividend") is not None or stock.get("dividend_yield") is not None or stock.get("ex_dividend"):
                        try:
                            div_resp = client.get(f"/v1/dividends/{sym}")
                            if div_resp.status_code == 200:
                                div_payload = div_resp.json()
                        except Exception:
                            pass
                    info = extract_corporate_info(
                        symbol=sym,
                        dividends_payload=div_payload,
                        announcements=anns if isinstance(anns, list) else [],
                        calendar_row=cal_map.get(sym),
                        stock=stock,
                    )
                    info["_fetched_at"] = now
                    return sym, info

                with ThreadPoolExecutor(max_workers=12) as pool:
                    futures = [pool.submit(load_one, stk) for stk in batch_missing]
                    try:
                        for fut in as_completed(futures, timeout=2.5):
                            try:
                                sym, info = fut.result()
                                fetched[sym] = info
                            except Exception:
                                pass
                    except TimeoutError:
                        logger.warning("Corporate screener enrichment hit 4s deadline (%d fetched).", len(fetched))
        except Exception as exc:
            logger.warning("Corporate screener enrichment degraded cleanly: %s", exc)

        if fetched:
            with _corp_lock:
                if _memory_corp_cache is None:
                    _memory_corp_cache = {}
                _memory_corp_cache.update(fetched)
                _write_disk_json(_CORP_CACHE_FILE, {"symbols": _memory_corp_cache})

    with _corp_lock:
        cache = _memory_corp_cache or {}
        return {
            s["symbol"]: {k: v for k, v in cache[s["symbol"]].items() if not k.startswith("_")}
            for s in target_stocks
            if s.get("symbol") in cache
        }


def warm_screener_background(stocks: list[dict[str, Any]]) -> None:
    """Warm full-market OHLCV screener cache once in the background without blocking startup."""
    global _warm_started
    if _warm_started or not stocks:
        return
    _warm_started = True

    def runner() -> None:
        try:
            get_timeframe_metrics_map(stocks, blocking=True)
        except Exception as exc:
            logger.debug("Background screener warm skipped: %s", exc)

    threading.Thread(target=runner, daemon=True, name="screener-warm").start()
