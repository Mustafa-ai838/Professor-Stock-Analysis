"""Build compact multi-year EOD baseline for all active PSX equities for fast accurate Screener RSI."""

from __future__ import annotations

import gzip
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parents[2]
BACKEND_DIR = ROOT_DIR / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.eod_history import compute_max_closed_session_date, fetch_psxlens_market_status  # noqa: E402
from app.services.psx_provider import PSXLensProviderAdapter  # noqa: E402

_PKT = timezone(timedelta(hours=5))
_DEBT_EXACT = {
    "AGSILSC",
    "BCEMSTSC",
    "BIPLSC",
    "BIPLSC2",
    "CNERGYSC",
    "DAWHSC1",
    "DAWHSC2",
    "EPCLSC",
    "HSMPSR",
    "HUBCSC2",
    "HUBCSC4",
    "HUBPHLSC",
    "KELSC5",
    "KELSC6",
    "KFGB1",
    "MUGHALSC",
    "PESC2",
    "TPLSC",
}


def is_non_equity_symbol(sym: str, name: str = "", sector: str = "") -> bool:
    s = sym.upper().strip()
    n = (name or "").lower()
    sec = (sector or "").lower()
    if not s or "-" in s:
        return True
    if s.endswith("ETF") or "etf" in sec:
        return True
    if re.match(r"^P\d{2}[A-Z]{2,4}\d{5,}", s):
        return True
    if "TFC" in s or "term finance" in n or "sukuk" in n or "ijara" in n or "bond" in sec or "debt" in sec:
        return True
    if s in _DEBT_EXACT:
        return True
    if not sec and re.search(r"(?:SC\d*$|PRS$|CPS$)", s):
        return True
    return False


def adjust_splits_backwards(bars: list[tuple[str, float]]) -> list[tuple[str, float]]:
    if len(bars) < 2:
        return bars
    mutable = [[dt, float(cl)] for dt, cl in bars if float(cl) > 0]
    for idx in range(1, len(mutable)):
        prev_c = mutable[idx - 1][1]
        cur_c = mutable[idx][1]
        if prev_c <= 0:
            continue
        chg = (cur_c - prev_c) / prev_c
        if (prev_c >= 5.0 and chg <= -0.35) or (prev_c >= 1.0 and chg >= 1.20):
            factor = cur_c / prev_c
            for j in range(idx):
                mutable[j][1] = round(mutable[j][1] * factor, 4)
    return [(dt, round(cl, 4)) for dt, cl in mutable if cl > 0]


def fetch_corporate_action_dates(client: httpx.Client, sym: str) -> list[str]:
    """Fetch verified bonus, right, or share-subdivision dates for confirming -18%..-35% ex-date drops."""
    dates: list[str] = []
    try:
        r_d = client.get(f"/v1/dividends/{sym}")
        if r_d.status_code == 200:
            for d in r_d.json().get("history") or []:
                if not isinstance(d, dict):
                    continue
                if d.get("type") in {"bonus", "right", "split"}:
                    dt = str(d.get("ex_date") or d.get("announced_date") or "")[:10]
                    if len(dt) == 10:
                        dates.append(dt)
    except Exception:
        pass
    try:
        r_a = client.get(f"/v1/announcements/{sym}", params={"limit": 30})
        if r_a.status_code == 200:
            for a in r_a.json().get("data") or []:
                if not isinstance(a, dict):
                    continue
                tl = (a.get("title") or "").lower()
                if any(k in tl for k in ("bonus", "right share", "right issue", "unpaid right", "subdiv", "face value", "split", "specie")) and not any(b in tl for b in ("unclaimed", "revoked", "physical")):
                    dt = str(a.get("date") or "")[:10]
                    if len(dt) == 10:
                        dates.append(dt)
    except Exception:
        pass
    return dates


def fetch_psx_summary(max_closed_date: str) -> dict[str, dict[str, Any]]:
    try:
        r = httpx.get(
            "https://www.psx.com.pk/market-summary/",
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"},
            timeout=20.0,
        )
        r.raise_for_status()
        parsed = PSXLensProviderAdapter._parse_psx_summary_html(
            r.text,
            max_closed_date,
            datetime.now(_PKT).isoformat(),
        )
        quotes = parsed.get("quotes") or {}
        for q in quotes.values():
            q["last_traded"] = max_closed_date
        return quotes
    except Exception as exc:
        print(f"psx.com.pk summary warning: {exc}", flush=True)
        return {}


def main() -> int:
    t_start = time.monotonic()
    sector_eod_path = BACKEND_DIR / "app" / "data" / "sector_history_eod.json"
    sector_eod: dict[str, list[tuple[str, float]]] = {}
    if sector_eod_path.is_file():
        raw = json.loads(sector_eod_path.read_text(encoding="utf-8")).get("stocks", {})
        for sym, info in raw.items():
            bars = info.get("bars") if isinstance(info, dict) else None
            if isinstance(bars, list) and bars:
                sector_eod[sym.upper()] = [
                    (str(b[0])[:10], round(float(b[1]), 4))
                    for b in bars
                    if isinstance(b, (list, tuple)) and len(b) >= 2 and float(b[1]) > 0
                ]

    with httpx.Client(base_url="https://api.psxlens.com", headers={"User-Agent": "ProfessorStocks/1.0"}, timeout=30.0) as c:
        status_info = fetch_psxlens_market_status(c)
        max_closed_date, _, schedule_note = compute_max_closed_session_date(status_info)
        print(f"Target closed session date: {max_closed_date} ({schedule_note})", flush=True)
        psx_q = fetch_psx_summary(max_closed_date)
        p1 = c.get("/v1/screener", params={"limit": 500}).json()
        matches = list(p1.get("matches", []))
        cur = p1.get("next_cursor")
        while cur is not None:
            pg = c.get("/v1/screener", params={"limit": 500, "cursor": str(cur)}).json()
            matches.extend(pg.get("matches", []))
            cur = pg.get("next_cursor")

    sym_meta: dict[str, dict[str, Any]] = {}
    for m in matches:
        if not isinstance(m, dict) or not isinstance(m.get("symbol"), str):
            continue
        sym = m["symbol"].upper()
        pq = psx_q.get(sym, {})
        if is_non_equity_symbol(sym, m.get("name", ""), m.get("sector") or pq.get("sector") or ""):
            continue
        sym_meta[sym] = m

    for sym, pq in psx_q.items():
        if sym.startswith("GEM") and sym not in sym_meta:
            sym_meta[sym] = {"symbol": sym, "sector": pq.get("sector") or "GEM Board"}

    all_syms = sorted(sym_meta.keys())
    print(f"Building baseline for {len(all_syms)} active PSX equities (sector_eod covers {len(sector_eod)})...", flush=True)

    # 1. Fetch latest 500 bars for all equities in polite batches
    lens_batch: dict[str, dict[str, float]] = {}
    lens_vols: dict[str, dict[str, int]] = {}
    chunks = [all_syms[i : i + 20] for i in range(0, len(all_syms), 20)]
    with httpx.Client(
        base_url="https://api.psxlens.com",
        headers={"User-Agent": "ProfessorStocks/1.0"},
        timeout=30.0,
        limits=httpx.Limits(max_connections=8, max_keepalive_connections=8),
    ) as lc:
        def get_ch(ch: list[str]) -> dict[str, Any]:
            for att in range(3):
                try:
                    r = lc.get("/v1/prices", params={"symbols": ",".join(ch), "limit": 500})
                    if r.status_code == 200:
                        return r.json().get("data") or {}
                except Exception:
                    time.sleep(0.6 * (att + 1))
            return {}

        with ThreadPoolExecutor(max_workers=6) as pool:
            for idx, data in enumerate(pool.map(get_ch, chunks), 1):
                for sym, item in (data or {}).items():
                    pts = item.get("data") if isinstance(item, dict) else None
                    if isinstance(pts, list):
                        sym_u = sym.upper()
                        lens_batch[sym_u] = {
                            str(p["date"])[:10]: round(float(p["close"]), 4)
                            for p in pts
                            if isinstance(p, dict) and p.get("date") and p.get("close") and float(p["close"]) > 0
                        }
                        lens_vols[sym_u] = {
                            str(p["date"])[:10]: max(0, int(round(float(p["volume"]))))
                            for p in pts
                            if isinstance(p, dict) and p.get("date") and p.get("volume") is not None
                        }
                if idx % 10 == 0 or idx == len(chunks):
                    print(f"  batch /v1/prices: {idx}/{len(chunks)} chunks", flush=True)

    # 2. For symbols NOT in sector_eod, fetch deep 10Y history via psxdata-api + fallback /v1/prices/{sym}?limit=5000
    need_deep = [s for s in all_syms if s not in sector_eod]
    print(f"Fetching deep multi-year history for {len(need_deep)} equities not in sector_history_eod.json...", flush=True)
    deep_map: dict[str, dict[str, float]] = {}

    with httpx.Client(
        base_url="https://psxdata-api.fastapicloud.dev",
        timeout=18.0,
        limits=httpx.Limits(max_connections=12, max_keepalive_connections=12),
    ) as pxc:
        def fetch_deep_psxdata(sym: str) -> tuple[str, dict[str, float]]:
            for att in range(2):
                try:
                    r = pxc.get(f"/stocks/{sym}/historical", params={"start": "2014-01-01", "end": "2026-12-15"})
                    if r.status_code == 200:
                        rows = r.json().get("data") or []
                        return sym, {
                            str(x["date"])[:10]: round(float(x["close"]), 4)
                            for x in rows
                            if isinstance(x, dict) and x.get("date") and x.get("close") and float(x["close"]) > 0
                        }
                    if r.status_code == 404:
                        return sym, {}
                except Exception:
                    time.sleep(0.4 * (att + 1))
            return sym, {}

        with ThreadPoolExecutor(max_workers=8) as pool:
            for fut in as_completed([pool.submit(fetch_deep_psxdata, s) for s in need_deep]):
                sym, mp = fut.result()
                if mp:
                    deep_map[sym] = mp

    still_short = [s for s in need_deep if len(deep_map.get(s, {})) <= len(lens_batch.get(s, {})) + 5]
    print(f"psxdata-api enriched {len(deep_map)} symbols; trying /v1/prices/{{sym}}?limit=5000 on {len(still_short)} short symbols...", flush=True)
    with httpx.Client(
        base_url="https://api.psxlens.com",
        headers={"User-Agent": "ProfessorStocks/1.0"},
        timeout=25.0,
        limits=httpx.Limits(max_connections=4, max_keepalive_connections=4),
    ) as lc5:
        def fetch_5k(sym: str) -> tuple[str, dict[str, float]]:
            for att in range(2):
                try:
                    r = lc5.get(f"/v1/prices/{sym}", params={"limit": 5000})
                    if r.status_code == 200:
                        rows = r.json().get("data") or []
                        return sym, {
                            str(x["date"])[:10]: round(float(x["close"]), 4)
                            for x in rows
                            if isinstance(x, dict) and x.get("date") and x.get("close") and float(x["close"]) > 0
                        }
                except Exception:
                    time.sleep(0.5 * (att + 1))
            return sym, {}

        with ThreadPoolExecutor(max_workers=4) as pool:
            for fut in as_completed([pool.submit(fetch_5k, s) for s in still_short]):
                sym, mp = fut.result()
                if len(mp) > len(deep_map.get(sym, {})):
                    deep_map[sym] = mp

    # 3. Merge clean split-adjusted timelines for every symbol
    prelim_stocks: dict[str, tuple[list[tuple[str, float]], dict[str, int]]] = {}
    corp_check_candidates: list[str] = []
    for sym in all_syms:
        by_date: dict[str, float] = {}
        raw_long = sector_eod.get(sym) or sorted(deep_map.get(sym, {}).items())
        long_pts = adjust_splits_backwards(raw_long) if raw_long else []
        raw_recent = sorted((d, c) for d, c in lens_batch.get(sym, {}).items() if d <= max_closed_date and c > 0)
        adj_recent = adjust_splits_backwards(raw_recent) if raw_recent else []
        recent_pts = {d: c for d, c in adj_recent}
        if long_pts:
            first_recent = min(recent_pts) if recent_pts else "9999-12-31"
            scale = 1.0
            if recent_pts:
                overlaps = [recent_pts[d] / c for d, c in long_pts if d in recent_pts and c > 0]
                if overlaps:
                    head_ov = sorted(overlaps[:20])
                    ratio = head_ov[len(head_ov) // 2]
                    if abs(ratio - 1.0) >= 0.30:
                        scale = ratio
            for dt, cl in long_pts:
                if dt < first_recent:
                    by_date[dt] = round(cl * scale, 4)
        for dt, cl in recent_pts.items():
            if dt <= max_closed_date:
                by_date[dt] = cl
        vols_by_date = dict(lens_vols.get(sym, {}))
        pq = psx_q.get(sym)
        if pq and pq.get("price") and float(pq["price"]) > 0:
            by_date[max_closed_date] = round(float(pq["price"]), 4)
            if pq.get("volume") is not None and int(pq["volume"]) > 0:
                vols_by_date[max_closed_date] = int(pq["volume"])
        sorted_pairs = [(d, c) for d, c in sorted(by_date.items(), key=lambda x: x[0]) if d <= max_closed_date]
        if not sorted_pairs:
            continue
        sorted_pairs = sorted_pairs[-3200:]
        adj = adjust_splits_backwards(sorted_pairs)
        if not adj:
            continue
        prelim_stocks[sym] = (adj, vols_by_date)
        for idx_c in range(1, len(adj)):
            d1, c1 = adj[idx_c]
            c0 = adj[idx_c - 1][1]
            if d1 >= "2023-01-01" and c0 >= 5.0 and -0.35 < (c1 - c0) / c0 <= -0.18:
                corp_check_candidates.append(sym)
                break

    # Verify -18%..-35% single-day drops against official bonus/right/subdivision ex-dates
    if corp_check_candidates:
        print(f"Checking verified bonus/right events on {len(corp_check_candidates)} candidate symbols...", flush=True)
        with httpx.Client(base_url="https://api.psxlens.com", headers={"User-Agent": "ProfessorStocks/1.0"}, timeout=15.0) as lc_ca:
            for sym in corp_check_candidates:
                adj, vols_by_date = prelim_stocks[sym]
                ev_dates = fetch_corporate_action_dates(lc_ca, sym)
                if not ev_dates:
                    continue
                ev_objs = [datetime.strptime(d, "%Y-%m-%d").date() for d in ev_dates]
                mutable = [[dt, float(cl)] for dt, cl in adj]
                for idx_c in range(1, len(mutable)):
                    d0 = mutable[idx_c - 1][0]
                    d1 = mutable[idx_c][0]
                    p0 = mutable[idx_c - 1][1]
                    p1 = mutable[idx_c][1]
                    chg = (p1 - p0) / p0 if p0 > 0 else 0.0
                    if d1 >= "2023-01-01" and p0 >= 5.0 and -0.35 < chg <= -0.18:
                        try:
                            d0_dt = datetime.strptime(d0, "%Y-%m-%d").date()
                            d1_dt = datetime.strptime(d1, "%Y-%m-%d").date()
                        except ValueError:
                            continue
                        # Ensure normal trading gap (<= 5 calendar days) and near verified bonus/right announcement or ex-date
                        if (d1_dt - d0_dt).days <= 5 and any(-20 <= (ed - d1_dt).days <= 25 for ed in ev_objs):
                            fac = p1 / p0
                            for j in range(idx_c):
                                mutable[j][1] = round(mutable[j][1] * fac, 4)
                prelim_stocks[sym] = ([(d, round(c, 4)) for d, c in mutable], vols_by_date)

    out_stocks: dict[str, list[list[Any]]] = {}
    all_last_dates: list[str] = []
    for sym, (adj, vols_by_date) in sorted(prelim_stocks.items()):
        vol_cutoff_idx = max(0, len(adj) - 35)
        out_bars: list[list[Any]] = []
        for idx_b, (d, c) in enumerate(adj):
            c_out = round(c, 2) if c >= 10 else round(c, 4)
            v = vols_by_date.get(d, 0) if idx_b >= vol_cutoff_idx else 0
            out_bars.append([d, c_out, v] if v > 0 else [d, c_out])
        out_stocks[sym] = out_bars
        all_last_dates.append(adj[-1][0])

    max_dt = max(all_last_dates) if all_last_dates else datetime.now(_PKT).strftime("%Y-%m-%d")
    payload = {
        "generated_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        "last_date": max_dt,
        "stock_count": len(out_stocks),
        "stocks": out_stocks,
    }
    raw_bytes = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    for app_dir in (BACKEND_DIR / "app" / "data", ROOT_DIR / "frontend" / "app" / "data"):
        app_dir.mkdir(parents=True, exist_ok=True)
        out_gz = app_dir / "screener_eod_baseline.json.gz"
        with gzip.open(out_gz, "wb", compresslevel=9) as fh:
            fh.write(raw_bytes)
        print(f"Wrote {out_gz} ({out_gz.stat().st_size / (1024*1024):.2f} MB, {len(out_stocks)} stocks, last_date={max_dt})", flush=True)

    print(f"Done in {time.monotonic() - t_start:.1f}s.", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
