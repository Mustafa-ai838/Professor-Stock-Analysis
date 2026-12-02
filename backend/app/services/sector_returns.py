"""Compute real PSX Sector Returns (Yearly, Half-Yearly, Quarterly, Sector Kings) from EOD closes."""

from __future__ import annotations

import json
import statistics
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from app.services.sector_returns_config import SECTOR_RETURN_CONFIG

DATA_FILE = Path(__file__).resolve().parents[1] / "data" / "sector_history_eod.json"
SPLIT_DROP_THRESHOLD = -0.38

_EOD_CACHE: tuple[float, dict[str, Any]] | None = None
_RESULT_CACHE: tuple[float, dict[str, Any]] | None = None


def _load_eod_data() -> dict[str, Any]:
    global _EOD_CACHE
    mtime = DATA_FILE.stat().st_mtime
    if _EOD_CACHE is not None and _EOD_CACHE[0] == mtime:
        return _EOD_CACHE[1]
    parsed = json.loads(DATA_FILE.read_text(encoding="utf-8"))
    _EOD_CACHE = (mtime, parsed)
    return parsed


def adjust_splits(symbol: str, bars: list[list[Any]] | list[tuple[str, float]]) -> tuple[list[tuple[str, float]], list[dict[str, Any]]]:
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


def _build_yearly_periods(last_real_date: str) -> list[dict[str, str]]:
    cur_year = _parse_date(last_real_date).year
    start_year = max(2017, cur_year - 9)
    periods: list[dict[str, str]] = []
    for yr in range(start_year, cur_year + 1):
        is_ytd = yr == cur_year
        periods.append(
            {
                "id": str(yr),
                "label": f"{yr}*" if is_ytd else str(yr),
                "start_exclusive": f"{yr - 1}-12-31",
                "min_end_date": (
                    (_parse_date(last_real_date) - timedelta(days=20)).strftime("%Y-%m-%d")
                    if is_ytd
                    else f"{yr}-12-01"
                ),
                "end_inclusive": last_real_date if is_ytd else f"{yr}-12-31",
            }
        )
    return periods


def _build_half_yearly_periods(last_real_date: str) -> list[dict[str, str]]:
    last_d = _parse_date(last_real_date)
    cur_half = 1 if last_d.month <= 6 else 2
    cur_idx = last_d.year * 2 + (cur_half - 1)
    periods: list[dict[str, str]] = []
    # Last 10 half-years (5 years, purely covered by PSX Lens real daily closes)
    for idx in range(cur_idx - 9, cur_idx + 1):
        yr, half_zero = divmod(idx, 2)
        half = half_zero + 1
        is_current = idx == cur_idx
        if half == 1:
            start_excl = f"{yr - 1}-12-31"
            end_incl = last_real_date if is_current else f"{yr}-06-30"
            min_end = (last_d - timedelta(days=20)).strftime("%Y-%m-%d") if is_current else f"{yr}-06-01"
            label = _format_period_month_range(yr, 1, last_real_date) if is_current else f"H1 {yr}"
        else:
            start_excl = f"{yr}-06-30"
            end_incl = last_real_date if is_current else f"{yr}-12-31"
            min_end = (last_d - timedelta(days=20)).strftime("%Y-%m-%d") if is_current else f"{yr}-12-01"
            label = _format_period_month_range(yr, 7, last_real_date) if is_current else f"H2 {yr}"
        periods.append(
            {
                "id": f"H{half}-{yr}",
                "label": label,
                "start_exclusive": start_excl,
                "min_end_date": min_end,
                "end_inclusive": end_incl,
            }
        )
    return periods


def _build_quarterly_periods(last_real_date: str) -> list[dict[str, str]]:
    last_d = _parse_date(last_real_date)
    cur_q = (last_d.month - 1) // 3 + 1
    cur_idx = last_d.year * 4 + (cur_q - 1)
    q_ends = {1: "03-31", 2: "06-30", 3: "09-30", 4: "12-31"}
    q_mins = {1: "03-01", 2: "06-01", 3: "09-01", 4: "12-01"}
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
                "min_end_date": (
                    (last_d - timedelta(days=20)).strftime("%Y-%m-%d")
                    if is_current
                    else f"{yr}-{q_mins[q]}"
                ),
                "end_inclusive": last_real_date if is_current else f"{yr}-{q_ends[q]}",
            }
        )
    return periods


def _compute_grid(
    periods: list[dict[str, str]],
    adjusted_stocks: dict[str, list[tuple[str, float]]],
    kse_series: list[tuple[str, float]],
) -> dict[str, Any]:
    columns: list[dict[str, Any]] = []
    for period in periods:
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

        # Rank best to worst; any N/A sector sinks to bottom
        tiles.sort(key=lambda t: (t["return_pct"] is None, -(t["return_pct"] or 0.0), t["sector"]))
        columns.append(
            {
                "id": period["id"],
                "label": period["label"],
                "kse100_return_pct": kse_ret,
                "sectors": tiles,
            }
        )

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


def compute_sector_returns(
    live_quotes: dict[str, dict[str, Any]] | None = None,
    live_kse100: dict[str, Any] | None = None,
    eod_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build Yearly, Half-Yearly, Quarterly ranking grids & Sector Kings from EOD history + optional live overlay."""
    eod = eod_override if eod_override is not None else _load_eod_data()

    adjusted_stocks: dict[str, list[tuple[str, float]]] = {}
    all_splits: list[dict[str, Any]] = []
    pre_adjusted_splits: list[dict[str, Any]] = []
    partial_stocks: list[dict[str, Any]] = []
    latest_dates: list[str] = []

    for cfg in SECTOR_RETURN_CONFIG:
        for sym in cfg["stocks"]:
            info = eod.get("stocks", {}).get(sym)
            if not info or not info.get("bars"):
                partial_stocks.append({"symbol": sym, "sector": cfg["name"], "status": "missing"})
                continue

            raw_bars = [list(b) for b in info["bars"]]
            live = live_quotes.get(sym) if live_quotes else None
            if live and live.get("price") and float(live["price"]) > 0 and live.get("date"):
                live_dt = str(live["date"])[:10]
                if not raw_bars or live_dt >= raw_bars[-1][0]:
                    if raw_bars and raw_bars[-1][0] == live_dt:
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

    kse_raw = [list(b) for b in eod.get("kse100", {}).get("bars", [])]
    if live_kse100 and live_kse100.get("value") and float(live_kse100["value"]) > 0 and live_kse100.get("date"):
        kdt = str(live_kse100["date"])[:10]
        if not kse_raw or kdt >= kse_raw[-1][0]:
            if kse_raw and kse_raw[-1][0] == kdt:
                kse_raw[-1][1] = float(live_kse100["value"])
            else:
                kse_raw.append([kdt, float(live_kse100["value"])])
    kse_series = [(str(b[0])[:10], float(b[1])) for b in sorted(kse_raw, key=lambda x: x[0])]

    all_dates = list(latest_dates)
    if kse_series:
        all_dates.append(kse_series[-1][0])
    last_real_date = max(all_dates) if all_dates else (eod.get("last_date") or date.today().strftime("%Y-%m-%d"))
    yearly_periods = _build_yearly_periods(last_real_date)
    half_yearly_periods = _build_half_yearly_periods(last_real_date)
    quarterly_periods = _build_quarterly_periods(last_real_date)

    all_splits.sort(key=lambda x: (x["date"], x["symbol"]))

    methods = {cfg.get("method") for cfg in SECTOR_RETURN_CONFIG if cfg.get("method")}
    if methods == {"market_cap"}:
        method_summary = "market cap"
    elif methods == {"traded_value"}:
        method_summary = "12-month avg daily traded value"
    else:
        method_summary = "market cap / traded value"
    calc_dates = [cfg["calculated_at"] for cfg in SECTOR_RETURN_CONFIG if cfg.get("calculated_at")]

    return {
        "as_of": last_real_date,
        "calculated_at": max(calc_dates) if calc_dates else last_real_date,
        "method_summary": method_summary,
        "first_date": eod.get("first_date"),
        "stock_count": len(adjusted_stocks),
        "total_configured": sum(len(c["stocks"]) for c in SECTOR_RETURN_CONFIG),
        "missing_stocks": eod.get("missing_stocks", []),
        "partial_stocks": partial_stocks,
        "kse100_first_date": eod.get("kse100", {}).get("first_date"),
        "kse100_daily_first": eod.get("kse100", {}).get("daily_first"),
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
        "yearly": _compute_grid(yearly_periods, adjusted_stocks, kse_series),
        "half_yearly": _compute_grid(half_yearly_periods, adjusted_stocks, kse_series),
        "quarterly": _compute_grid(quarterly_periods, adjusted_stocks, kse_series),
        "sector_kings": _compute_sector_kings(yearly_periods, adjusted_stocks),
    }


def _extract_bundle_overlay(bundle: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], dict[str, Any] | None]:
    live_quotes: dict[str, dict[str, Any]] = {}
    live_kse100: dict[str, Any] | None = None

    raw_as_of = str(bundle.get("last_updated") or bundle.get("checked_at") or "")[:10]
    fallback_dt = raw_as_of if len(raw_as_of) == 10 else date.today().strftime("%Y-%m-%d")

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
        live_kse100 = {"value": float(k["value"]), "date": k_dt if len(k_dt) == 10 else fallback_dt}
    else:
        indices = bundle.get("board", {}).get("indices") if isinstance(bundle.get("board"), dict) else None
        if isinstance(indices, list):
            for idx in indices:
                if isinstance(idx, dict) and idx.get("index_id") == "KSE100" and isinstance(idx.get("value"), (int, float)) and idx["value"] > 0:
                    k_dt = str(idx.get("ts") or fallback_dt)[:10]
                    live_kse100 = {"value": float(idx["value"]), "date": k_dt if len(k_dt) == 10 else fallback_dt}
                    break

    return live_quotes, live_kse100


def get_sector_returns_payload(
    provider: Any = None,
    ttl_seconds: float = 120.0,
    db_overlay: dict[str, Any] | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Cached accessor merging latest live PSX Lens prices onto the verified EOD dataset."""
    global _RESULT_CACHE
    now = time.monotonic()
    if not force_refresh and _RESULT_CACHE is not None and (now - _RESULT_CACHE[0]) < ttl_seconds:
        return _RESULT_CACHE[1]

    live_quotes: dict[str, dict[str, Any]] = {}
    live_kse100: dict[str, Any] | None = None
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
        except Exception:
            pass

    payload = compute_sector_returns(live_quotes=live_quotes, live_kse100=live_kse100)
    _RESULT_CACHE = (now, payload)
    return payload
