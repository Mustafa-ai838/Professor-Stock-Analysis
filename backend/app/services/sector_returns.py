"""Compute real PSX Sector Returns (Yearly, Half-Yearly, Quarterly, Sector Kings) with DB + live quotes."""

from __future__ import annotations

import json
import statistics
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.services.config import market_data_config
from app.services.eod_history import DATA_FILE, KSE100_SYMBOL, SPLIT_DROP_THRESHOLD, get_db_history_bars
from app.services.sector_returns_config import SECTOR_RETURN_CONFIG

try:
    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    _PKT = timezone(timedelta(hours=5))

_EOD_CACHE: tuple[float, dict[str, Any]] | None = None
_RESULT_CACHE: tuple[float, tuple[Any, ...], dict[str, Any]] | None = None
_CLOSED_PERIODS_CACHE: tuple[float, tuple[Any, ...], dict[str, Any]] | None = None

CURRENT_PERIOD_MAX_CACHE_SECONDS = 60.0
OPEN_MARKET_CACHE_SECONDS = 45.0
CLOSED_PERIODS_CACHE_SECONDS = 3600.0


def invalidate_sector_returns_cache() -> None:
    """Clear cached sector returns computations after DB history updates."""
    global _RESULT_CACHE, _CLOSED_PERIODS_CACHE
    _RESULT_CACHE = None
    _CLOSED_PERIODS_CACHE = None


def _load_eod_data() -> dict[str, Any]:
    global _EOD_CACHE
    if not DATA_FILE.is_file():
        return {"stocks": {}, "kse100": {"bars": []}}
    mtime = DATA_FILE.stat().st_mtime
    if _EOD_CACHE is not None and _EOD_CACHE[0] == mtime:
        return _EOD_CACHE[1]
    parsed = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    _EOD_CACHE = (mtime, parsed)
    return parsed


def adjust_splits(
    symbol: str,
    bars: list[list[Any]] | list[tuple[str, float]],
) -> tuple[list[tuple[str, float]], list[dict[str, Any]]]:
    """Adjust out any one-day drop >= 38% backwards as a split/bonus and record the event."""
    clean_bars: dict[str, float] = {}
    for item in bars:
        dt = str(item[0])[:10]
        cl = float(item[1])
        if cl > 0:
            clean_bars[dt] = cl

    ordered = [[dt, clean_bars[dt]] for dt in sorted(clean_bars)]
    events: list[dict[str, Any]] = []
    for idx in range(1, len(ordered)):
        prev_close = ordered[idx - 1][1]
        cur_close = ordered[idx][1]
        if prev_close <= 0:
            continue
        chg = (cur_close - prev_close) / prev_close
        if chg <= SPLIT_DROP_THRESHOLD:
            factor = cur_close / prev_close
            events.append(
                {
                    "symbol": symbol,
                    "date": ordered[idx][0],
                    "prev_close": round(prev_close, 2),
                    "close": round(cur_close, 2),
                    "drop_pct": round(chg * 100, 1),
                    "factor": round(prev_close / cur_close, 2),
                }
            )
            for j in range(idx):
                ordered[j][1] *= factor

    return [(dt, round(cl, 4)) for dt, cl in ordered], events


def _parse_date(dt_str: str) -> date:
    return datetime.strptime(dt_str[:10], "%Y-%m-%d").date()


def period_return_pct(
    series: list[tuple[str, float]],
    start_exclusive: str,
    min_end_date: str,
    end_inclusive: str,
    max_start_lag_days: int = 45,
) -> float | None:
    """Calculate exact price return (%) from closing price <= start_exclusive to closing price <= end_inclusive."""
    if not series:
        return None

    start_bar: tuple[str, float] | None = None
    end_bar: tuple[str, float] | None = None
    for dt, cl in series:
        if dt <= start_exclusive:
            start_bar = (dt, cl)
        elif dt <= end_inclusive:
            end_bar = (dt, cl)
        else:
            break

    if start_bar is None or end_bar is None or start_bar[1] <= 0:
        return None
    if end_bar[0] < min_end_date:
        return None
    if (_parse_date(start_exclusive) - _parse_date(start_bar[0])).days > max_start_lag_days:
        return None

    return round(((end_bar[1] / start_bar[1]) - 1.0) * 100.0, 1)


def _format_period_month_range(year: int, start_month: int, end_dt_str: str) -> str:
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    end_m = _parse_date(end_dt_str).month
    if end_m <= start_month:
        return f"{months[start_month - 1]} {year}*"
    return f"{months[start_month - 1]}-{months[end_m - 1]} {year}*"


def _build_yearly_periods(calendar_date: date, current_end_date: str) -> list[dict[str, str]]:
    """Build rolling 10-year window anchored by calendar_date; only current year keeps '*'."""
    cur_year = calendar_date.year
    start_year = max(2017, cur_year - 9)
    cur_end_dt = max(calendar_date.strftime("%Y-%m-%d"), current_end_date)
    min_cur_dt = (calendar_date - timedelta(days=20)).strftime("%Y-%m-%d")
    periods: list[dict[str, str]] = []
    for yr in range(start_year, cur_year + 1):
        is_current = yr == cur_year
        periods.append(
            {
                "id": str(yr),
                "label": f"{yr}*" if is_current else str(yr),
                "start_exclusive": f"{yr - 1}-12-31",
                "min_end_date": min_cur_dt if is_current else f"{yr}-12-01",
                "end_inclusive": cur_end_dt if is_current else f"{yr}-12-31",
                "is_current": "1" if is_current else "0",
            }
        )
    return periods


def _build_half_yearly_periods(calendar_date: date, current_end_date: str) -> list[dict[str, str]]:
    """Build rolling 10-half-year window anchored by calendar_date; only current half keeps '*'."""
    cur_half = 1 if calendar_date.month <= 6 else 2
    cur_idx = calendar_date.year * 2 + (cur_half - 1)
    label_anchor_dt = (
        calendar_date.strftime("%Y-%m-%d")
        if _parse_date(current_end_date) < calendar_date
        else current_end_date
    )
    cur_end_dt = max(calendar_date.strftime("%Y-%m-%d"), current_end_date)
    min_cur_dt = (calendar_date - timedelta(days=20)).strftime("%Y-%m-%d")
    periods: list[dict[str, str]] = []
    for idx in range(cur_idx - 9, cur_idx + 1):
        yr, half_zero = divmod(idx, 2)
        half = half_zero + 1
        is_current = idx == cur_idx
        if half == 1:
            start_excl = f"{yr - 1}-12-31"
            end_incl = cur_end_dt if is_current else f"{yr}-06-30"
            min_end = min_cur_dt if is_current else f"{yr}-06-01"
            label = _format_period_month_range(yr, 1, label_anchor_dt) if is_current else f"H1 {yr}"
        else:
            start_excl = f"{yr}-06-30"
            end_incl = cur_end_dt if is_current else f"{yr}-12-31"
            min_end = min_cur_dt if is_current else f"{yr}-12-01"
            label = _format_period_month_range(yr, 7, label_anchor_dt) if is_current else f"H2 {yr}"
        periods.append(
            {
                "id": f"H{half}-{yr}",
                "label": label,
                "start_exclusive": start_excl,
                "min_end_date": min_end,
                "end_inclusive": end_incl,
                "is_current": "1" if is_current else "0",
            }
        )
    return periods


def _build_quarterly_periods(calendar_date: date, current_end_date: str) -> list[dict[str, str]]:
    """Build rolling 8-quarter window anchored by calendar_date; only current quarter keeps '*'."""
    cur_q = (calendar_date.month - 1) // 3 + 1
    cur_idx = calendar_date.year * 4 + (cur_q - 1)
    q_ends = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}
    q_mins = {1: "03-01", 2: "06-01", 3: "09-01", 4: "12-01"}
    cur_end_dt = max(calendar_date.strftime("%Y-%m-%d"), current_end_date)
    min_cur_dt = (calendar_date - timedelta(days=20)).strftime("%Y-%m-%d")
    periods: list[dict[str, str]] = []
    for idx in range(cur_idx - 7, cur_idx + 1):
        yr, q_zero = divmod(idx, 4)
        q = q_zero + 1
        is_current = idx == cur_idx
        prev_idx = idx - 1
        prev_yr, prev_q_zero = divmod(prev_idx, 4)
        prev_q = prev_q_zero + 1
        periods.append(
            {
                "id": f"Q{q}-{yr}",
                "label": f"Q{q} {yr}*" if is_current else f"Q{q} {yr}",
                "start_exclusive": f"{prev_yr}-{q_ends[prev_q]}",
                "min_end_date": min_cur_dt if is_current else f"{yr}-{q_mins[q]}",
                "end_inclusive": cur_end_dt if is_current else f"{yr}-{q_ends[q]}",
                "is_current": "1" if is_current else "0",
            }
        )
    return periods


def _compute_period_column(
    period: dict[str, str],
    adjusted_stocks: dict[str, list[tuple[str, float]]],
    kse_series: list[tuple[str, float]],
) -> dict[str, Any]:
    kse_ret = period_return_pct(
        kse_series,
        period["start_exclusive"],
        period["min_end_date"],
        period["end_inclusive"],
        max_start_lag_days=30,
    )
    tiles: list[dict[str, Any]] = []
    for cfg in SECTOR_RETURN_CONFIG:
        all_stock_rows: list[dict[str, Any]] = []
        kings_valid_returns: list[float] = []
        all_valid_returns: list[float] = []
        kings = tuple(cfg["kings"]) if cfg["kings"] else tuple(cfg["stocks"])
        king_set = set(kings)
        size_basis = cfg.get("size_basis") or {}
        ordered_symbols = list(kings) + [s for s in cfg["others"] if s not in king_set]
        if not ordered_symbols:
            ordered_symbols = list(cfg["stocks"])
        for sym in ordered_symbols:
            ret = period_return_pct(
                adjusted_stocks.get(sym, []),
                period["start_exclusive"],
                period["min_end_date"],
                period["end_inclusive"],
            )
            basis = size_basis.get(sym, {})
            all_stock_rows.append(
                {
                    "symbol": sym,
                    "return_pct": ret,
                    "is_king": sym in king_set,
                    "size_label": basis.get("label", "N/A"),
                    "size_method": basis.get("method", cfg.get("method") or "market_cap"),
                }
            )
            if ret is not None:
                all_valid_returns.append(ret)
                if sym in king_set:
                    kings_valid_returns.append(ret)

        kings_median = round(statistics.median(kings_valid_returns), 1) if kings_valid_returns else None
        all_median = round(statistics.median(all_valid_returns), 1) if all_valid_returns else None
        tiles.append(
            {
                "sector": cfg["name"],
                "color": cfg["color"],
                "text_color": cfg["text_color"],
                "return_pct": kings_median,
                "kings_return_pct": kings_median,
                "all_return_pct": all_median,
                "valid_count": len(kings_valid_returns),
                "total_kings": len(kings),
                "all_valid_count": len(all_valid_returns),
                "total_count": len(ordered_symbols),
                "stocks": all_stock_rows,
            }
        )

    tiles.sort(key=lambda t: (t["return_pct"] is None, -(t["return_pct"] or 0.0), t["sector"]))
    return {
        "id": period["id"],
        "label": period["label"],
        "kse100_return_pct": kse_ret,
        "sectors": tiles,
    }


def _compute_grid(
    periods: list[dict[str, str]],
    adjusted_stocks: dict[str, list[tuple[str, float]]],
    kse_series: list[tuple[str, float]],
    *,
    cached_closed_cols: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    columns: list[dict[str, Any]] = []
    for period in periods:
        is_closed = period.get("is_current") != "1"
        col_key = f"{period['id']}|{period['start_exclusive']}|{period['end_inclusive']}"
        if is_closed and cached_closed_cols is not None and col_key in cached_closed_cols:
            columns.append(cached_closed_cols[col_key])
            continue
        col = _compute_period_column(period, adjusted_stocks, kse_series)
        if is_closed and cached_closed_cols is not None:
            cached_closed_cols[col_key] = col
        columns.append(col)
    return {"periods": [p["label"] for p in periods], "columns": columns}


def _compute_sector_kings(
    yearly_periods: list[dict[str, str]],
    adjusted_stocks: dict[str, list[tuple[str, float]]],
) -> list[dict[str, Any]]:
    kings: list[dict[str, Any]] = []
    for cfg in SECTOR_RETURN_CONFIG:
        king_symbols = cfg["kings"] or cfg["stocks"]
        other_symbols = cfg["others"]
        stock_rows: list[dict[str, Any]] = []
        median_by_period: list[float | None] = []
        all_median_by_period: list[float | None] = []

        for period in yearly_periods:
            vals = []
            all_vals = []
            for sym in king_symbols:
                ret = period_return_pct(
                    adjusted_stocks.get(sym, []),
                    period["start_exclusive"],
                    period["min_end_date"],
                    period["end_inclusive"],
                )
                if ret is not None:
                    vals.append(ret)
                    all_vals.append(ret)
            for sym in other_symbols:
                ret = period_return_pct(
                    adjusted_stocks.get(sym, []),
                    period["start_exclusive"],
                    period["min_end_date"],
                    period["end_inclusive"],
                )
                if ret is not None:
                    all_vals.append(ret)
            median_by_period.append(round(statistics.median(vals), 1) if vals else None)
            all_median_by_period.append(round(statistics.median(all_vals), 1) if all_vals else None)

        for sym in king_symbols:
            returns = [
                period_return_pct(
                    adjusted_stocks.get(sym, []),
                    period["start_exclusive"],
                    period["min_end_date"],
                    period["end_inclusive"],
                )
                for period in yearly_periods
            ]
            stock_rows.append({"symbol": sym, "returns": returns, "is_king": True})
        for sym in other_symbols:
            returns = [
                period_return_pct(
                    adjusted_stocks.get(sym, []),
                    period["start_exclusive"],
                    period["min_end_date"],
                    period["end_inclusive"],
                )
                for period in yearly_periods
            ]
            stock_rows.append({"symbol": sym, "returns": returns, "is_king": False})

        kings.append(
            {
                "sector": cfg["name"],
                "color": cfg["color"],
                "text_color": cfg["text_color"],
                "site_sectors": list(cfg["site_sectors"]),
                "periods": [p["label"] for p in yearly_periods],
                "median_returns": median_by_period,
                "all_median_returns": all_median_by_period,
                "stocks": stock_rows,
                "kings": list(king_symbols),
                "others": list(other_symbols),
                "excluded": list(cfg["excluded"]),
                "calculated_at": cfg["calculated_at"],
                "method": cfg["method"],
                "size_basis": cfg["size_basis"],
            }
        )
    return kings


def _merge_eod_and_db_series(
    eod: dict[str, Any],
    db_stock_bars: dict[str, list[tuple[str, float]]] | None,
    db_kse_bars: list[tuple[str, float]] | None,
) -> tuple[dict[str, dict[str, Any]], list[list[Any]], str | None]:
    """Combine baseline JSON EOD series with incremental/full PostgreSQL daily bars cleanly."""
    merged_stocks: dict[str, dict[str, Any]] = {}
    json_stocks = eod.get("stocks") or {}
    all_syms = set(json_stocks.keys()) | set((db_stock_bars or {}).keys())
    eod_dates: list[str] = []

    for sym in all_syms:
        info = dict(json_stocks.get(sym) or {})
        bar_map: dict[str, float] = {}
        for dt_raw, cl_raw in info.get("bars") or []:
            cl_f = float(cl_raw)
            if cl_f > 0:
                bar_map[str(dt_raw)[:10]] = cl_f
        for dt_raw, cl_raw in (db_stock_bars or {}).get(sym, []):
            cl_f = float(cl_raw)
            if cl_f > 0:
                bar_map[str(dt_raw)[:10]] = cl_f
        sorted_bars = [[d, bar_map[d]] for d in sorted(bar_map)]
        if sorted_bars:
            eod_dates.append(sorted_bars[-1][0])
        info["bars"] = sorted_bars
        merged_stocks[sym] = info

    kse_map: dict[str, float] = {}
    for dt_raw, cl_raw in (eod.get("kse100") or {}).get("bars") or []:
        cl_f = float(cl_raw)
        if cl_f > 0:
            kse_map[str(dt_raw)[:10]] = cl_f
    for dt_raw, cl_raw in db_kse_bars or []:
        cl_f = float(cl_raw)
        if cl_f > 0:
            kse_map[str(dt_raw)[:10]] = cl_f
    kse_bars = [[d, kse_map[d]] for d in sorted(kse_map)]
    if kse_bars:
        eod_dates.append(kse_bars[-1][0])

    history_last = max(eod_dates) if eod_dates else (str(eod.get("last_date") or "")[:10] or None)
    return merged_stocks, kse_bars, history_last


def compute_sector_returns(
    live_quotes: dict[str, dict[str, Any]] | None = None,
    live_kse100: dict[str, Any] | None = None,
    eod_override: dict[str, Any] | None = None,
    *,
    db_stock_bars: dict[str, list[tuple[str, float]]] | None = None,
    db_kse_bars: list[tuple[str, float]] | None = None,
    reference_date: date | None = None,
    live_timestamp_iso: str | None = None,
    market_is_open: bool | None = None,
    closed_cache_key: tuple[Any, ...] | None = None,
) -> dict[str, Any]:
    """Build Yearly, Half-Yearly, Quarterly grids & Sector Kings using stored EOD history + optional live overlay."""
    global _CLOSED_PERIODS_CACHE
    eod = eod_override if eod_override is not None else _load_eod_data()
    if db_stock_bars or db_kse_bars:
        stocks_source, kse_raw_init, history_last_date = _merge_eod_and_db_series(
            eod,
            db_stock_bars,
            db_kse_bars,
        )
    else:
        stocks_source = eod.get("stocks") or {}
        kse_raw_init = [list(b) for b in (eod.get("kse100") or {}).get("bars", [])]
        raw_dates = [
            str(info["bars"][-1][0])[:10]
            for info in stocks_source.values()
            if info and info.get("bars")
        ]
        if kse_raw_init:
            raw_dates.append(str(kse_raw_init[-1][0])[:10])
        history_last_date = max(raw_dates) if raw_dates else (eod.get("last_date") or None)

    adjusted_stocks: dict[str, list[tuple[str, float]]] = {}
    all_splits: list[dict[str, Any]] = []
    pre_adjusted_splits: list[dict[str, Any]] = []
    partial_stocks: list[dict[str, Any]] = []
    latest_dates: list[str] = []

    for cfg in SECTOR_RETURN_CONFIG:
        for sym in cfg["stocks"]:
            info = stocks_source.get(sym)
            if not info or not info.get("bars"):
                partial_stocks.append({"symbol": sym, "sector": cfg["name"], "status": "missing"})
                continue

            raw_bars = [list(b) for b in info["bars"]]
            live = live_quotes.get(sym) if live_quotes else None
            if live and live.get("price") and float(live["price"]) > 0 and live.get("date"):
                live_dt = str(live["date"])[:10]
                if not raw_bars or live_dt >= str(raw_bars[-1][0])[:10]:
                    if raw_bars and str(raw_bars[-1][0])[:10] == live_dt:
                        raw_bars[-1][1] = float(live["price"])
                    else:
                        raw_bars.append([live_dt, float(live["price"])])

            adj_bars, split_events = adjust_splits(sym, raw_bars)
            adjusted_stocks[sym] = adj_bars
            all_splits.extend(split_events)
            for ks in info.get("known_splits") or []:
                pre_adjusted_splits.append({"symbol": sym, **ks})
            if adj_bars:
                latest_dates.append(adj_bars[-1][0])
                fdt = adj_bars[0][0]
                ldt = adj_bars[-1][0]
                if fdt > "2016-12-31" or ldt < "2026-11-25":
                    partial_stocks.append(
                        {
                            "symbol": sym,
                            "sector": cfg["name"],
                            "first_date": fdt,
                            "last_date": ldt,
                            "source": info.get("source"),
                        }
                    )

    kse_raw = [list(b) for b in kse_raw_init]
    if live_kse100 and live_kse100.get("value") and float(live_kse100["value"]) > 0 and live_kse100.get("date"):
        kdt = str(live_kse100["date"])[:10]
        if not kse_raw or kdt >= str(kse_raw[-1][0])[:10]:
            if kse_raw and str(kse_raw[-1][0])[:10] == kdt:
                kse_raw[-1][1] = float(live_kse100["value"])
            else:
                kse_raw.append([kdt, float(live_kse100["value"])])
    kse_series = [(str(b[0])[:10], float(b[1])) for b in sorted(kse_raw, key=lambda x: x[0])]

    all_dates = list(latest_dates)
    if kse_series:
        all_dates.append(kse_series[-1][0])

    calendar_date = reference_date if reference_date is not None else datetime.now(_PKT).date()
    last_real_date = max(all_dates) if all_dates else (history_last_date or calendar_date.strftime("%Y-%m-%d"))

    yearly_periods = _build_yearly_periods(calendar_date, last_real_date)
    half_yearly_periods = _build_half_yearly_periods(calendar_date, last_real_date)
    quarterly_periods = _build_quarterly_periods(calendar_date, last_real_date)

    all_splits.sort(key=lambda x: (x["date"], x["symbol"]))

    # Long cache for finished periods; keyed by history state, calendar date, and detected split events
    closed_cols_cache: dict[str, dict[str, Any]] | None = None
    if closed_cache_key is not None:
        split_sig = tuple((ev["symbol"], ev["date"], ev["factor"]) for ev in all_splits)
        full_closed_key = (*closed_cache_key, calendar_date.strftime("%Y-%m-%d"), split_sig)
        now_mono = time.monotonic()
        if (
            _CLOSED_PERIODS_CACHE is not None
            and _CLOSED_PERIODS_CACHE[1] == full_closed_key
            and (now_mono - _CLOSED_PERIODS_CACHE[0]) < CLOSED_PERIODS_CACHE_SECONDS
        ):
            closed_cols_cache = _CLOSED_PERIODS_CACHE[2]
        else:
            closed_cols_cache = {}
            _CLOSED_PERIODS_CACHE = (now_mono, full_closed_key, closed_cols_cache)

    methods = {cfg.get("method") for cfg in SECTOR_RETURN_CONFIG if cfg.get("method")}
    if methods == {"market_cap"}:
        method_summary = "market cap"
    elif methods == {"traded_value"}:
        method_summary = "12-month avg daily traded value"
    else:
        method_summary = "market cap / traded value"
    calc_dates = [cfg["calculated_at"] for cfg in SECTOR_RETURN_CONFIG if cfg.get("calculated_at")]

    resolved_open = market_is_open if market_is_open is not None else market_data_config.is_market_open_now()
    is_live = bool(resolved_open and (live_quotes or live_kse100))
    if live_timestamp_iso and is_live:
        resolved_as_of_ts = live_timestamp_iso
    elif last_real_date:
        close_hhmm = market_data_config.closing_time_for_weekday(_parse_date(last_real_date).weekday())
        resolved_as_of_ts = f"{last_real_date}T{close_hhmm}:00+05:00"
    else:
        resolved_as_of_ts = datetime.now(_PKT).replace(microsecond=0).isoformat()

    kse_daily_dates = [d for d, _ in kse_series if d >= "2016-12-01" and not d.endswith("-12-31")]
    kse_daily_first = eod.get("kse100", {}).get("daily_first")
    if kse_daily_dates:
        earliest_daily_k = min(kse_daily_dates)
        if not kse_daily_first or earliest_daily_k < kse_daily_first:
            kse_daily_first = earliest_daily_k

    return {
        "as_of": last_real_date,
        "as_of_timestamp": resolved_as_of_ts,
        "history_last_date": history_last_date or last_real_date,
        "is_live": is_live,
        "market_is_open": resolved_open,
        "calculated_at": max(calc_dates) if calc_dates else last_real_date,
        "method_summary": method_summary,
        "first_date": eod.get("first_date"),
        "stock_count": len(adjusted_stocks),
        "total_configured": sum(len(c["stocks"]) for c in SECTOR_RETURN_CONFIG),
        "missing_stocks": eod.get("missing_stocks", []),
        "partial_stocks": partial_stocks,
        "kse100_first_date": kse_series[0][0] if kse_series else eod.get("kse100", {}).get("first_date"),
        "kse100_daily_first": kse_daily_first,
        "split_events": all_splits,
        "pre_adjusted_splits": sorted(pre_adjusted_splits, key=lambda x: (x["date"], x["symbol"])),
        "legend": [
            {
                "sector": cfg["name"],
                "color": cfg["color"],
                "text_color": cfg["text_color"],
                "stocks": list(cfg["stocks"]),
                "kings": list(cfg["kings"]),
                "others": list(cfg["others"]),
                "site_sectors": list(cfg["site_sectors"]),
            }
            for cfg in SECTOR_RETURN_CONFIG
        ],
        "yearly": _compute_grid(yearly_periods, adjusted_stocks, kse_series, cached_closed_cols=closed_cols_cache),
        "half_yearly": _compute_grid(half_yearly_periods, adjusted_stocks, kse_series, cached_closed_cols=closed_cols_cache),
        "quarterly": _compute_grid(quarterly_periods, adjusted_stocks, kse_series, cached_closed_cols=closed_cols_cache),
        "sector_kings": _compute_sector_kings(yearly_periods, adjusted_stocks),
    }


def _extract_bundle_overlay(bundle: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    live_quotes: dict[str, dict[str, Any]] = {}
    live_kse100: dict[str, Any] | None = None

    raw_as_of = str(bundle.get("last_updated") or bundle.get("checked_at") or "")[:10]
    fallback_dt = raw_as_of if len(raw_as_of) == 10 else datetime.now(_PKT).strftime("%Y-%m-%d")

    stocks_data = bundle.get("stocks")
    rows_iter: list[dict[str, Any]] = []
    if isinstance(stocks_data, list):
        rows_iter = [r for r in stocks_data if isinstance(r, dict)]
    elif isinstance(stocks_data, dict):
        for sym, row in stocks_data.items():
            if isinstance(row, dict):
                rows_iter.append({"symbol": sym, **row})

    for row in rows_iter:
        sym = str(row.get("symbol") or "").strip().upper()
        price = row.get("price")
        if not sym or not isinstance(price, (int, float)) or price <= 0:
            continue
        dt_raw = str(row.get("last_traded") or row.get("date") or row.get("updated_at") or fallback_dt)[:10]
        dt_clean = dt_raw if len(dt_raw) == 10 and dt_raw[4] == "-" else fallback_dt
        live_quotes[sym] = {"price": float(price), "date": dt_clean}

    k = bundle.get("kse100")
    if isinstance(k, dict) and isinstance(k.get("value"), (int, float)) and k["value"] > 0:
        k_dt = str(k.get("as_of") or fallback_dt)[:10]
        if len(k_dt) == 10 and bundle.get("freshness_status") == "LIVE" and fallback_dt > k_dt:
            k_dt = fallback_dt
        live_kse100 = {"value": float(k["value"]), "date": k_dt if len(k_dt) == 10 else fallback_dt}
    else:
        indices = bundle.get("board", {}).get("indices") if isinstance(bundle.get("board"), dict) else None
        if isinstance(indices, list):
            for idx in indices:
                if (
                    isinstance(idx, dict)
                    and idx.get("index_id") == "KSE100"
                    and isinstance(idx.get("value"), (int, float))
                    and idx["value"] > 0
                ):
                    k_dt = str(idx.get("ts") or fallback_dt)[:10]
                    if len(k_dt) == 10 and bundle.get("freshness_status") == "LIVE" and fallback_dt > k_dt:
                        k_dt = fallback_dt
                    live_kse100 = {"value": float(idx["value"]), "date": k_dt if len(k_dt) == 10 else fallback_dt}
                    break

    return live_quotes, live_kse100


def get_sector_returns_payload(
    provider: Any = None,
    ttl_seconds: float = OPEN_MARKET_CACHE_SECONDS,
    db_overlay: dict[str, Any] | None = None,
    force_refresh: bool = False,
    db: Session | None = None,
    reference_date: date | None = None,
    market_is_open: bool | None = None,
) -> dict[str, Any]:
    """Compute Sector Returns from DB/EOD history + live quotes while open, capping current-period cache <= 60s."""
    global _RESULT_CACHE
    resolved_open = market_is_open if market_is_open is not None else market_data_config.is_market_open_now()
    effective_ttl = min(float(ttl_seconds), CURRENT_PERIOD_MAX_CACHE_SECONDS)
    calendar_date = reference_date if reference_date is not None else datetime.now(_PKT).date()

    eod = _load_eod_data()
    json_last_date = str(eod.get("last_date") or "")[:10] or None
    json_has_stocks = bool(eod.get("stocks"))

    db_stock_bars: dict[str, list[tuple[str, float]]] = {}
    db_kse_bars: list[tuple[str, float]] = []
    if db is not None:
        db_stock_bars, db_kse_bars = get_db_history_bars(
            db,
            after_stock_date=json_last_date if json_has_stocks else None,
            include_all_stocks=not json_has_stocks,
        )

    db_max_dt = max(
        [*(bars[-1][0] for bars in db_stock_bars.values() if bars), *( [db_kse_bars[-1][0]] if db_kse_bars else [] )],
        default=None,
    )
    cache_key = (resolved_open, calendar_date.isoformat(), json_last_date, db_max_dt, len(db_stock_bars), len(db_kse_bars))
    now_mono = time.monotonic()
    if (
        not force_refresh
        and _RESULT_CACHE is not None
        and _RESULT_CACHE[1] == cache_key
        and (now_mono - _RESULT_CACHE[0]) < effective_ttl
    ):
        return _RESULT_CACHE[2]

    live_quotes: dict[str, dict[str, Any]] = {}
    live_kse100: dict[str, Any] | None = None
    live_timestamp_iso: str | None = None

    if resolved_open:
        if isinstance(db_overlay, dict):
            if isinstance(db_overlay.get("quotes"), dict):
                live_quotes.update(db_overlay["quotes"])
            if isinstance(db_overlay.get("kse100"), dict):
                live_kse100 = db_overlay["kse100"]

        if provider is not None:
            try:
                bundle = provider._market_bundle()
                if isinstance(bundle, dict):
                    q_overlay, k_overlay = _extract_bundle_overlay(bundle)
                    if q_overlay:
                        live_quotes.update(q_overlay)
                    if k_overlay:
                        live_kse100 = k_overlay
                    ts_cand = bundle.get("last_updated") or bundle.get("checked_at")
                    if isinstance(ts_cand, str) and ts_cand.strip():
                        live_timestamp_iso = ts_cand.strip()
            except Exception:
                pass

    payload = compute_sector_returns(
        live_quotes=live_quotes,
        live_kse100=live_kse100,
        eod_override=eod,
        db_stock_bars=db_stock_bars,
        db_kse_bars=db_kse_bars,
        reference_date=calendar_date,
        live_timestamp_iso=live_timestamp_iso,
        market_is_open=resolved_open,
        closed_cache_key=(DATA_FILE.stat().st_mtime if DATA_FILE.is_file() else 0.0, db_max_dt),
    )
    _RESULT_CACHE = (now_mono, cache_key, payload)
    return payload
