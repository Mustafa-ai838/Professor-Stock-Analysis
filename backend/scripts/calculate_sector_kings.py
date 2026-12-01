"""Calculate core ("king") stocks per PSX sector from real size/liquidity data and rewrite sector_kings.json."""

from __future__ import annotations

import json
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
sys.path.insert(0, str(BACKEND_DIR))

from app.services.sector_returns_config import CONFIG_FILE, SECTOR_RETURN_CONFIG, SITE_SECTOR_TO_GROUP

FRONTEND_CONFIG_FILE = ROOT_DIR / "frontend" / "app" / "data" / "sector_kings.json"
EOD_FILE = BACKEND_DIR / "app" / "data" / "sector_history_eod.json"
ROOT_DB = ROOT_DIR / "professor_stocks.db"

MIN_TRADING_DAYS_3M = 15
MIN_AVG_DAILY_VALUE_PKR = 500_000.0
MAX_STALE_DAYS = 90
MIN_STARS = 3
MAX_STARS = 8
COVERAGE_TARGET = 0.75


def _fmt_pkr_compact(value: float | None, method: str) -> str:
    if value is None or value <= 0:
        return "N/A"
    if value >= 1e12:
        scaled = f"Rs {value / 1e12:.2f}T"
    elif value >= 1e9:
        scaled = f"Rs {value / 1e9:.1f}B"
    elif value >= 1e6:
        scaled = f"Rs {value / 1e6:.1f}M"
    elif value >= 1e3:
        scaled = f"Rs {value / 1e3:.0f}K"
    else:
        scaled = f"Rs {value:.0f}"
    return f"{scaled} mcap" if method == "market_cap" else f"{scaled}/d vol"


def _get_with_retry(client: httpx.Client, url: str, params: dict[str, Any] | None = None, attempts: int = 3) -> httpx.Response:
    for attempt in range(attempts):
        try:
            return client.get(url, params=params)
        except httpx.HTTPError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.8 + attempt)
    raise RuntimeError(f"Failed to fetch {url}")


def _fetch_psxlens_catalog(client: httpx.Client) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    screener_rows: dict[str, dict[str, Any]] = {}
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 500, "include_not_trading": "true"}
        if cursor is not None:
            params["cursor"] = cursor
        resp = _get_with_retry(client, "https://api.psxlens.com/v1/screener", params=params)
        if resp.status_code != 200:
            break
        payload = resp.json()
        batch = payload.get("matches") or []
        for row in batch:
            sym = str(row.get("symbol") or "").upper()
            if sym:
                screener_rows[sym] = row
        cursor = payload.get("next_cursor")
        if not cursor or not batch:
            break

    quotes_map: dict[str, dict[str, Any]] = {}
    qr = _get_with_retry(client, "https://api.psxlens.com/v1/quotes")
    if qr.status_code == 200:
        for q in qr.json().get("data") or []:
            sym = str(q.get("symbol") or "").upper()
            if sym:
                quotes_map[sym] = q

    companies_map: dict[str, dict[str, Any]] = {}
    offset = 0
    while True:
        cr = _get_with_retry(client, "https://api.psxlens.com/v1/companies", params={"limit": 500, "offset": offset})
        if cr.status_code != 200:
            break
        cdata = cr.json().get("data") or []
        for comp in cdata:
            sym = str(comp.get("symbol") or "").upper()
            if sym:
                companies_map[sym] = comp
        if len(cdata) < 500:
            break
        offset += 500

    return screener_rows, quotes_map, companies_map


def _upsert_sqlite_stock(
    conn: sqlite3.Connection,
    symbol: str,
    name: str,
    sector_name: str,
    price: float,
    change_pct: float,
    volume: int,
    market_cap_rs: float,
) -> None:
    sec_row = conn.execute("SELECT id FROM sectors WHERE name = ?", (sector_name,)).fetchone()
    if sec_row is None:
        conn.execute("INSERT INTO sectors (name) VALUES (?)", (sector_name,))
        sec_id = conn.execute("SELECT id FROM sectors WHERE name = ?", (sector_name,)).fetchone()[0]
    else:
        sec_id = sec_row[0]

    st_row = conn.execute("SELECT id FROM stocks WHERE symbol = ?", (symbol,)).fetchone()
    now_ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    if st_row is None:
        conn.execute(
            "INSERT INTO stocks (symbol, name, sector_id, price, change_pct, volume, market_cap, dividend_yield, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 0.0, ?)",
            (symbol, name, sec_id, price, change_pct, volume, market_cap_rs, now_ts),
        )
    else:
        conn.execute(
            "UPDATE stocks SET name = ?, sector_id = ?, price = ?, change_pct = ?, volume = ?, market_cap = ?, updated_at = ? WHERE id = ?",
            (name, sec_id, price, change_pct, volume, market_cap_rs, now_ts, st_row[0]),
        )


def _compute_12m_and_3m_activity(
    sym: str,
    conn: sqlite3.Connection,
    eod_stocks: dict[str, Any],
    cutoff_12m: str,
    cutoff_3m: str,
    client: httpx.Client | None,
) -> tuple[float | None, int, str | None]:
    bars = conn.execute(
        "SELECT hp.timestamp, hp.close, hp.volume FROM historical_prices hp "
        "JOIN stocks st ON st.id = hp.stock_id WHERE st.symbol = ? AND hp.timestamp >= ? ORDER BY hp.timestamp",
        (sym, cutoff_12m),
    ).fetchall()

    formatted_bars: list[tuple[str, float, int]] = [
        (str(r[0])[:10], float(r[1]), max(0, int(r[2] or 0))) for r in bars if r[1] and float(r[1]) > 0
    ]

    # Prefer fresh PSX Lens bars if DB lacks recent 12m history or volume for newly discovered sector members
    has_recent_vol = any(v > 0 for dt, _, v in formatted_bars if dt >= cutoff_3m)
    if (len(formatted_bars) < 30 or not has_recent_vol) and client is not None:
        try:
            resp = _get_with_retry(client, f"https://api.psxlens.com/v1/prices/{sym}", params={"limit": 300})
            if resp.status_code == 200:
                raw = [b for b in resp.json().get("data") or [] if b.get("date") and b.get("close")]
                raw.sort(key=lambda x: x["date"])
                pl_bars = [
                    (str(b["date"])[:10], float(b["close"]), max(0, int(b.get("volume") or 0)))
                    for b in raw
                    if str(b["date"])[:10] >= cutoff_12m and float(b["close"]) > 0
                ]
                if pl_bars:
                    formatted_bars = pl_bars
        except Exception:
            pass

    if not formatted_bars and sym in eod_stocks:
        # EOD JSON stores [date, close]; fallback date info if volume isn't in EOD JSON
        eb = eod_stocks[sym].get("bars") or []
        if eb:
            return None, 0, str(eb[-1][0])[:10]

    if not formatted_bars:
        last_db = conn.execute(
            "SELECT max(hp.timestamp) FROM historical_prices hp JOIN stocks st ON st.id = hp.stock_id "
            "WHERE st.symbol = ? AND coalesce(hp.volume, 0) > 0",
            (sym,),
        ).fetchone()
        return None, 0, (str(last_db[0])[:10] if last_db and last_db[0] else None)

    values_12m = [close * vol for _, close, vol in formatted_bars]
    avg_daily_val_12m = sum(values_12m) / len(values_12m) if values_12m else None
    traded_bars = [dt for dt, _, vol in formatted_bars if vol > 0]
    traded_days_3m = sum(1 for dt, _, vol in formatted_bars if dt >= cutoff_3m and vol > 0)
    last_traded_dt = traded_bars[-1] if traded_bars else formatted_bars[-1][0]
    return avg_daily_val_12m, traded_days_3m, last_traded_dt


def main() -> dict[str, dict]:
    conn = sqlite3.connect(str(ROOT_DB))
    conn.row_factory = sqlite3.Row

    eod_stocks: dict[str, Any] = {}
    if EOD_FILE.exists():
        try:
            eod_stocks = json.loads(EOD_FILE.read_text(encoding="utf-8")).get("stocks", {})
        except Exception:
            eod_stocks = {}

    screener_map: dict[str, dict[str, Any]] = {}
    quotes_map: dict[str, dict[str, Any]] = {}
    companies_map: dict[str, dict[str, Any]] = {}
    with httpx.Client(timeout=25, headers={"User-Agent": "ProfessorStocks/2.0"}) as client:
        try:
            screener_map, quotes_map, companies_map = _fetch_psxlens_catalog(client)
        except Exception as err:
            print(f"Warning: PSX Lens live catalog unavailable ({err}); using SQLite fallback.", file=sys.stderr)

        # Upsert live PSX Lens sector catalog + market caps into SQLite
        if screener_map:
            for sym, row in screener_map.items():
                sec_name = str(row.get("sector") or "").strip()
                if not sec_name:
                    continue
                _upsert_sqlite_stock(
                    conn,
                    sym,
                    str(row.get("name") or sym),
                    sec_name,
                    float(row.get("price") or 0.0),
                    float(row.get("daily_change_pct") or row.get("change_pct") or 0.0),
                    int(row.get("avg_volume_30d") or 0),
                    float(row.get("market_cap_rs") or 0.0),
                )
            conn.commit()

        # Determine authoritative calculation date
        session_dates = [
            str(r.get("last_traded") or "")[:10]
            for r in screener_map.values()
            if r.get("trading_status") == "trading" and r.get("last_traded")
        ]
        if session_dates:
            as_of = max(session_dates)
        else:
            max_row = conn.execute("SELECT max(timestamp) FROM historical_prices").fetchone()
            as_of = str(max_row[0])[:10] if max_row and max_row[0] else datetime.now(timezone.utc).strftime("%Y-%m-%d")

        as_of_date = date.fromisoformat(as_of)
        cutoff_12m = (as_of_date - timedelta(days=365)).isoformat()
        cutoff_3m = (as_of_date - timedelta(days=MAX_STALE_DAYS)).isoformat()

        # Build complete sector -> set(symbols) from PSX Lens catalog + companies + SQLite
        group_symbols: dict[str, dict[str, dict[str, Any]]] = {cfg["name"]: {} for cfg in SECTOR_RETURN_CONFIG}

        def add_candidate(sym: str, sector_label: str, source_meta: dict[str, Any]) -> None:
            group = SITE_SECTOR_TO_GROUP.get(sector_label.strip().lower())
            if not group:
                return
            entry = group_symbols[group].setdefault(sym, {})
            entry.update(source_meta)

        for sym, row in screener_map.items():
            add_candidate(
                sym,
                str(row.get("sector") or ""),
                {
                    "listing_status": row.get("listing_status"),
                    "trading_status": row.get("trading_status"),
                    "days_since_trade": row.get("days_since_trade"),
                    "last_traded": row.get("last_traded"),
                    "market_cap_rs": float(row["market_cap_rs"]) if row.get("market_cap_rs") else None,
                    "avg_value_traded_30d": float(row["avg_value_traded_30d"]) if row.get("avg_value_traded_30d") is not None else None,
                },
            )

        for sym, row in companies_map.items():
            add_candidate(
                sym,
                str(row.get("sector") or ""),
                {
                    "listing_status": group_symbols.get(SITE_SECTOR_TO_GROUP.get(str(row.get("sector") or "").lower(), ""), {}).get(sym, {}).get("listing_status") or row.get("listing_status"),
                },
            )

        # Only add DB rows when offline (when screener_map is empty) so demo seed mis-sectors don't leak in
        if not screener_map:
            db_rows = conn.execute(
                "SELECT st.symbol, st.market_cap, sec.name as sector_name FROM stocks st JOIN sectors sec ON sec.id = st.sector_id"
            ).fetchall()
            for row in db_rows:
                sym = str(row["symbol"]).upper()
                qinfo = quotes_map.get(sym, {})
                group = SITE_SECTOR_TO_GROUP.get(str(row["sector_name"]).strip().lower())
                if group and sym not in group_symbols[group]:
                    group_symbols[group][sym] = {
                        "listing_status": "listed",
                        "trading_status": qinfo.get("trading_status") or "not_trading",
                        "days_since_trade": qinfo.get("days_since_trade"),
                        "last_traded": qinfo.get("last_traded"),
                        "market_cap_rs": float(row["market_cap"]) if row["market_cap"] and float(row["market_cap"]) > 0 else None,
                        "avg_value_traded_30d": float(qinfo["value_traded"]) if qinfo.get("value_traded") is not None else None,
                    }

        # Check legacy symbols from /v1/quotes that were restructured out of /v1/screener (e.g. ENGRO)
        if "ENGRO" in quotes_map and "ENGRO" not in screener_map:
            try:
                er = _get_with_retry(client, "https://api.psxlens.com/v1/companies/ENGRO")
                if er.status_code == 200:
                    ed = er.json()
                    sec_obj = ed.get("sector") or {}
                    sec_lbl = str(sec_obj.get("name") if isinstance(sec_obj, dict) else sec_obj or "")
                    group = SITE_SECTOR_TO_GROUP.get(sec_lbl.strip().lower())
                    if group and "ENGRO" not in group_symbols[group]:
                        qinfo = quotes_map["ENGRO"]
                        group_symbols[group]["ENGRO"] = {
                            "listing_status": ed.get("listing_status") or "delisted",
                            "trading_status": qinfo.get("trading_status") or "not_trading",
                            "days_since_trade": qinfo.get("days_since_trade"),
                            "last_traded": qinfo.get("last_traded"),
                            "market_cap_rs": None,
                            "avg_value_traded_30d": None,
                        }
            except Exception:
                pass

        # Fetch 12m/3m volume activity only for stocks lacking clearscreener activity or missing market_cap
        all_candidates = sorted({sym for mapping in group_symbols.values() for sym in mapping})
        candidate_meta: dict[str, dict[str, Any]] = {}
        for mapping in group_symbols.values():
            for sym, meta in mapping.items():
                candidate_meta[sym] = meta

        activity_map: dict[str, tuple[float | None, int, str | None]] = {}
        remote_needed: list[str] = []
        for sym in all_candidates:
            bars = conn.execute(
                "SELECT hp.timestamp, hp.close, hp.volume FROM historical_prices hp "
                "JOIN stocks st ON st.id = hp.stock_id WHERE st.symbol = ? AND hp.timestamp >= ? ORDER BY hp.timestamp",
                (sym, cutoff_12m),
            ).fetchall()
            formatted = [
                (str(r[0])[:10], float(r[1]), max(0, int(r[2] or 0))) for r in bars if r[1] and float(r[1]) > 0
            ]
            has_recent_vol = any(v > 0 for dt, _, v in formatted if dt >= cutoff_3m)
            if len(formatted) >= 30 and has_recent_vol:
                vals = [c * v for _, c, v in formatted]
                t3m = sum(1 for dt, _, v in formatted if dt >= cutoff_3m and v > 0)
                tr_dates = [dt for dt, _, v in formatted if v > 0]
                activity_map[sym] = (sum(vals) / len(vals), t3m, tr_dates[-1] if tr_dates else formatted[-1][0])
                continue

            meta = candidate_meta.get(sym, {})
            av30 = meta.get("avg_value_traded_30d")
            dst = meta.get("days_since_trade")
            has_mc = bool(meta.get("market_cap_rs") and float(meta["market_cap_rs"]) > 0)
            if (
                meta.get("listing_status") == "listed"
                and meta.get("trading_status") == "trading"
                and dst is not None
                and int(dst) <= 14
                and has_mc
                and av30 is not None
                and float(av30) >= 1_000_000.0
            ):
                # Screener already proves active daily trading >= Rs 1M/day and valid market cap
                activity_map[sym] = (float(av30), 60, str(meta.get("last_traded") or as_of)[:10])
            elif meta.get("trading_status") == "unknown" or meta.get("listing_status") != "listed":
                activity_map[sym] = (0.0, 0, str(meta.get("last_traded") or "")[:10] or None)
            else:
                remote_needed.append(sym)

        def fetch_remote(sym: str) -> tuple[str, float | None, int, str | None]:
            try:
                with httpx.Client(timeout=20, headers={"User-Agent": "ProfessorStocks/2.0"}) as wc:
                    resp = _get_with_retry(wc, f"https://api.psxlens.com/v1/prices/{sym}", params={"limit": 300})
                    if resp.status_code != 200:
                        return sym, None, 0, None
                    raw = [b for b in resp.json().get("data") or [] if b.get("date") and b.get("close")]
                    raw.sort(key=lambda x: x["date"])
                    b12 = [
                        (str(b["date"])[:10], float(b["close"]), max(0, int(b.get("volume") or 0)))
                        for b in raw
                        if str(b["date"])[:10] >= cutoff_12m and float(b["close"]) > 0
                    ]
                    if not b12:
                        last_raw = str(raw[-1]["date"])[:10] if raw else None
                        return sym, 0.0, 0, last_raw
                    vals = [c * v for _, c, v in b12]
                    t3m = sum(1 for dt, _, v in b12 if dt >= cutoff_3m and v > 0)
                    tr_dates = [dt for dt, _, v in b12 if v > 0]
                    return sym, (sum(vals) / len(vals)), t3m, (tr_dates[-1] if tr_dates else b12[-1][0])
            except Exception:
                return sym, None, 0, None

        for i in range(0, len(remote_needed), 6):
            with ThreadPoolExecutor(max_workers=2) as pool:
                for sym, av12, t3m, ldt in pool.map(fetch_remote, remote_needed[i:i + 6]):
                    activity_map[sym] = (av12, t3m, ldt)
            time.sleep(0.2)

    output: dict[str, dict[str, Any]] = {}
    for cfg in SECTOR_RETURN_CONFIG:
        sector_name = cfg["name"]
        candidates = group_symbols.get(sector_name, {})

        star_eligible: list[dict[str, Any]] = []
        active_all: list[dict[str, Any]] = []
        excluded: list[dict[str, str]] = []
        size_basis: dict[str, dict[str, Any]] = {}
        methods_used_a: list[str] = []
        methods_used_b: list[str] = []

        for sym, meta in sorted(candidates.items()):
            mc = meta.get("market_cap_rs")
            av12, t3m, ldt = activity_map.get(sym, (None, 0, None))
            lst = meta.get("listing_status") or "listed"
            trs = meta.get("trading_status") or "unknown"
            dst = meta.get("days_since_trade")
            last_trade = ldt or (str(meta.get("last_traded"))[:10] if meta.get("last_traded") else None)

            if mc is not None and mc > 0:
                size_val = mc
                basis_method = "market_cap"
                methods_used_a.append(sym)
            elif av12 is not None and av12 > 0:
                size_val = av12
                basis_method = "traded_value"
                methods_used_b.append(sym)
            else:
                size_val = None
                basis_method = "traded_value"
                methods_used_b.append(sym)

            is_delisted = lst != "listed"
            no_trades_3m = (
                trs != "trading"
                or (dst is not None and int(dst) > MAX_STALE_DAYS)
                or last_trade is None
                or last_trade < cutoff_3m
                or t3m == 0
            )
            av12_num = av12 if av12 is not None else 0.0
            near_zero_trading = t3m < MIN_TRADING_DAYS_3M or av12_num < MIN_AVG_DAILY_VALUE_PKR

            if is_delisted or no_trades_3m or size_val is None:
                if is_delisted:
                    reason = f"listing_status={lst} (last={last_trade or 'N/A'})"
                elif no_trades_3m:
                    reason = f"no trades in last 3 months (status={trs}, last={last_trade or 'never'})"
                else:
                    reason = "missing size & trading data"
                excluded.append({"symbol": sym, "reason": reason, "method": basis_method})
                continue

            entry = {
                "symbol": sym,
                "size": float(size_val),
                "method": basis_method,
                "label": _fmt_pkr_compact(size_val, basis_method),
                "av12": round(av12_num, 2),
                "t3m": t3m,
            }
            size_basis[sym] = {
                "value": round(float(size_val), 2),
                "label": entry["label"],
                "method": basis_method,
                "avg_daily_value_12m": round(av12_num, 2),
                "traded_days_3m": t3m,
            }
            active_all.append(entry)

            if near_zero_trading:
                excluded.append(
                    {
                        "symbol": sym,
                        "reason": f"excluded from stars: near-zero trading (12m avg Rs {av12_num / 1e6:.2f}M/d, {t3m}d/3m)",
                        "method": basis_method,
                    }
                )
            else:
                star_eligible.append(entry)

        star_eligible.sort(key=lambda r: (-r["size"], r["symbol"]))
        active_all.sort(key=lambda r: (-r["size"], r["symbol"]))

        total_size = sum(r["size"] for r in star_eligible)
        covered = 0.0
        kings: list[str] = []
        for row in star_eligible:
            if len(kings) >= MAX_STARS:
                break
            kings.append(row["symbol"])
            covered += row["size"]
            if len(kings) >= MIN_STARS and total_size > 0 and (covered / total_size) >= COVERAGE_TARGET:
                break

        king_set = set(kings)
        others = [r["symbol"] for r in active_all if r["symbol"] not in king_set]
        ordered_stocks = kings + others

        active_methods = sorted({r["method"] for r in active_all})
        sector_method = (
            "market_cap"
            if active_methods == ["market_cap"]
            else ("traded_value" if active_methods == ["traded_value"] else "mixed")
        )
        cov_pct = round((covered / total_size) * 100, 1) if total_size > 0 else 0.0

        output[sector_name] = {
            "stocks": ordered_stocks,
            "kings": kings,
            "others": others,
            "excluded": excluded,
            "calculated_at": as_of,
            "method": sector_method,
            "method_a_stocks": [r["symbol"] for r in active_all if r["method"] == "market_cap"],
            "method_b_stocks": [r["symbol"] for r in active_all if r["method"] == "traded_value"],
            "kings_coverage_pct": cov_pct,
            "size_basis": size_basis,
        }

    conn.close()
    for target in (CONFIG_FILE, FRONTEND_CONFIG_FILE):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(output, indent=2) + "\n", encoding="utf-8")
    return output


if __name__ == "__main__":
    res = main()
    for sec, info in res.items():
        print(
            f"{sec:12s} | method={info['method']:10s} | cov={info['kings_coverage_pct']:5.1f}% | "
            f"{len(info['kings'])} kings={info['kings']} | others={len(info['others'])} | excluded={len(info['excluded'])}"
        )
