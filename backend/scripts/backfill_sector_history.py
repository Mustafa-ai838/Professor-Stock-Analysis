"""One-time, idempotent backfill script for 10+ year daily PSX sector stock closes & KSE-100 index.

Safe to re-run at any time: avoids duplicates in SQLite (historical_prices) and refreshes the
verified snapshot JSON in backend/app/data/sector_history_eod.json & frontend/app/data/sector_history_eod.json.
"""

from __future__ import annotations

import json
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

import httpx
from sqlalchemy import select

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.database import Base, SessionLocal, engine
from app.models import HistoricalPrice, Sector, Stock
from app.services.sector_returns_config import SECTOR_RETURN_CONFIG


def _get_with_retry(client: httpx.Client, url: str, params: dict | None = None, attempts: int = 3):
    for attempt in range(attempts):
        try:
            return client.get(url, params=params)
        except httpx.HTTPError:
            if attempt == attempts - 1:
                raise
            time.sleep(1.0 + attempt)
    return None


def _fetch_yahoo_daily(
    client: httpx.Client, symbol: str
) -> tuple[list[tuple[str, float, float, float, float, int]], list[dict]]:
    resp = _get_with_retry(
        client,
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.KA",
        params={"range": "12y", "interval": "1d", "events": "split"},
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
        by_date[dt_str] = (dt_str, round(float(op), 4), round(float(hi), 4), round(float(lo), 4), round(float(cl), 4), vo)

    splits_meta: list[dict] = []
    for sp in (r0.get("events", {}).get("splits") or {}).values():
        num = float(sp.get("numerator") or 1)
        den = float(sp.get("denominator") or 1)
        if den > 0 and num / den >= 1.6:
            sp_dt = datetime.fromtimestamp(int(sp["date"]), tz=timezone.utc).strftime("%Y-%m-%d")
            splits_meta.append({"date": sp_dt, "ratio": sp.get("splitRatio") or f"{int(num)}:{int(den)}", "factor": round(num / den, 2)})
    splits_meta.sort(key=lambda x: x["date"])
    return [by_date[d] for d in sorted(by_date)], splits_meta


def _fetch_psxlens_daily(client: httpx.Client, symbol: str) -> list[tuple[str, float, float, float, float, int]]:
    resp = _get_with_retry(client, f"https://api.psxlens.com/v1/prices/{symbol}", params={"limit": 5000})
    if resp.status_code != 200:
        return []
    rows = resp.json().get("data", [])
    by_date: dict[str, tuple[str, float, float, float, float, int]] = {}
    for row in rows:
        dt_str = row.get("date")
        cl = row.get("close")
        if not dt_str or cl is None or cl <= 0:
            continue
        op = row.get("open") if row.get("open") is not None else cl
        hi = row.get("high") if row.get("high") is not None else max(op, cl)
        lo = row.get("low") if row.get("low") is not None else min(op, cl)
        vo = int(row["volume"]) if row.get("volume") is not None else 0
        by_date[dt_str] = (dt_str, round(float(op), 4), round(float(hi), 4), round(float(lo), 4), round(float(cl), 4), vo)
    return [by_date[d] for d in sorted(by_date)]


def _fetch_kse100_history(client: httpx.Client) -> dict[str, list[tuple[str, float]]]:
    """Fetch KSE-100 verified annual closes (Wikipedia) + recent daily closes (PSX Lens)."""
    daily_points: dict[str, float] = {}
    annual_points: dict[str, float] = {}

    # 1. Verified Wikipedia KSE-100 year-end closing values (2015..2025)
    try:
        rw = client.get("https://en.wikipedia.org/wiki/KSE_100_Index")
        if rw.status_code == 200:
            for m in re.finditer(r'<tr[^>]*>(.*?)</tr>', rw.text, re.S):
                cells = [re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', td)).strip() for td in re.findall(r'<t[hd][^>]*>(.*?)</t[hd]>', m.group(1), re.S)]
                if len(cells) >= 2 and re.fullmatch(r'20\d{2}', cells[0]):
                    yr = cells[0]
                    val_str = cells[1].replace(",", "").strip()
                    if re.fullmatch(r'[\d.]+', val_str):
                        annual_points[f"{yr}-12-31"] = round(float(val_str), 2)
    except Exception:
        pass

    # 2. Recent daily KSE-100 closes from PSX Lens
    try:
        rk = client.get("https://api.psxlens.com/v1/indices/KSE100")
        if rk.status_code == 200:
            j = rk.json()
            for pt in j.get("history", []) or []:
                if pt.get("date") and pt.get("value") is not None:
                    daily_points[str(pt["date"])[:10]] = round(float(pt["value"]), 2)
            if j.get("as_of") and j.get("value") is not None:
                daily_points[str(j["as_of"])[:10]] = round(float(j["value"]), 2)
    except Exception:
        pass

    merged = dict(annual_points)
    merged.update(daily_points)
    return {
        "series": [(d, merged[d]) for d in sorted(merged)],
        "annual_only_years": sorted(d[:4] for d in annual_points),
        "daily_first": min(daily_points) if daily_points else None,
        "daily_last": max(daily_points) if daily_points else None,
    }


def _upsert_sqlite_bars(
    symbol: str,
    sector_name: str,
    bars: list[tuple[str, float, float, float, float, int]],
) -> int:
    if not bars:
        return 0
    with SessionLocal() as db:
        sector = db.scalar(select(Sector).where(Sector.name == sector_name))
        if sector is None:
            sector = Sector(name=sector_name)
            db.add(sector)
            db.flush()
        stock = db.scalar(select(Stock).where(Stock.symbol == symbol))
        last_close = bars[-1][4]
        prev_close = bars[-2][4] if len(bars) >= 2 else last_close
        chg_pct = round(((last_close - prev_close) / prev_close) * 100, 2) if prev_close > 0 else 0.0
        if stock is None:
            stock = Stock(
                symbol=symbol,
                name=symbol,
                sector_id=sector.id,
                price=last_close,
                change_pct=chg_pct,
                volume=bars[-1][5],
                market_cap=0.0,
                dividend_yield=0.0,
            )
            db.add(stock)
            db.flush()
        else:
            stock.price = last_close
            stock.change_pct = chg_pct
            stock.volume = bars[-1][5]
        existing_rows = {
            row.timestamp.strftime("%Y-%m-%d"): row
            for row in db.scalars(
                select(HistoricalPrice).where(HistoricalPrice.stock_id == stock.id)
            ).all()
        }
        to_insert = []
        updated = False
        for dt_str, op, hi, lo, cl, vo in bars:
            existing = existing_rows.get(dt_str)
            if existing is not None:
                if abs(existing.close - cl) > 0.01:
                    existing.open, existing.high, existing.low, existing.close, existing.volume = op, hi, lo, cl, vo
                    updated = True
                continue
            to_insert.append(
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime.strptime(dt_str, "%Y-%m-%d"),
                    open=op,
                    high=hi,
                    low=lo,
                    close=cl,
                    volume=vo,
                )
            )
        if to_insert:
            db.add_all(to_insert)
        if to_insert or updated:
            db.commit()
        return len(to_insert)


def run_backfill() -> dict:
    Base.metadata.create_all(bind=engine)
    sym_to_sector: dict[str, str] = {}
    for entry in SECTOR_RETURN_CONFIG:
        site_sec = entry["site_sectors"][0]
        for sym in entry["stocks"]:
            sym_to_sector[sym] = site_sec

    all_syms = list(sym_to_sector.keys())
    stocks_payload: dict[str, dict] = {}
    inserted_total = 0
    missing: list[str] = []

    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)"}) as client:
        for i in range(0, len(all_syms), 8):
            batch = all_syms[i:i + 8]

            def load_symbol(sym: str) -> tuple[str, list[tuple[str, float, float, float, float, int]], str, list[dict]]:
                y_bars, y_splits = _fetch_yahoo_daily(client, sym)
                pl_bars = _fetch_psxlens_daily(client, sym)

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
                return sym, bars, src, y_splits

            with ThreadPoolExecutor(max_workers=4) as pool:
                for sym, bars, src, y_splits in pool.map(load_symbol, batch):
                    if not bars:
                        missing.append(sym)
                        continue
                    inserted = _upsert_sqlite_bars(sym, sym_to_sector[sym], bars)
                    inserted_total += inserted
                    stocks_payload[sym] = {
                        "source": src,
                        "first_date": bars[0][0],
                        "last_date": bars[-1][0],
                        "known_splits": y_splits,
                        "bars": [[b[0], round(b[4], 2)] for b in bars],
                    }
            print(f"Batch {i // 8 + 1}/{(len(all_syms) + 7) // 8} complete ({len(stocks_payload)}/{len(all_syms)} loaded)", flush=True)
            time.sleep(0.35)

        kse_info = _fetch_kse100_history(client)

    all_first = [v["first_date"] for v in stocks_payload.values()]
    all_last = [v["last_date"] for v in stocks_payload.values()]
    out_doc = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "first_date": min(all_first) if all_first else None,
        "last_date": max(all_last) if all_last else None,
        "stock_count": len(stocks_payload),
        "missing_stocks": missing,
        "kse100": {
            "source": "wikipedia_annual + psx_lens_daily",
            "first_date": kse_info["series"][0][0] if kse_info["series"] else None,
            "last_date": kse_info["series"][-1][0] if kse_info["series"] else None,
            "daily_first": kse_info["daily_first"],
            "bars": [[d, v] for d, v in kse_info["series"]],
        },
        "stocks": stocks_payload,
    }

    for target_root in (BACKEND_DIR / "app" / "data", ROOT_DIR / "frontend" / "app" / "data"):
        target_root.mkdir(parents=True, exist_ok=True)
        out_file = target_root / "sector_history_eod.json"
        out_file.write_text(json.dumps(out_doc, separators=(",", ":")), encoding="utf-8")

    print("\n=== BACKFILL SUMMARY ===")
    print("Stocks loaded:", len(stocks_payload), "/", len(all_syms))
    print("Missing stocks:", missing)
    print("First date:", out_doc["first_date"], "| Last date:", out_doc["last_date"])
    print("SQLite rows newly inserted:", inserted_total)
    print("KSE-100 range:", out_doc["kse100"]["first_date"], "->", out_doc["kse100"]["last_date"], "| daily starts:", out_doc["kse100"]["daily_first"])
    return out_doc


if __name__ == "__main__":
    run_backfill()
