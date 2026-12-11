"""Backend-only adapter for the documented, delayed PSX Lens REST API."""

import html as _html_mod
from html.parser import HTMLParser
import math
import os
import re
import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from statistics import median
from typing import Any, Callable
from urllib.parse import quote, urlencode, urljoin
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .cache import CacheResult, market_data_cache
from .config import MarketDataConfig, market_data_config
from .indicators import calculate_indicators
from .provider_errors import DataUnavailable, ProviderNotFound, ProviderUnavailable
from .provider_http import ProviderHttpClient
from .sector_mapping import gics_sector_for, matches_sector_filter

try:
    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    _PKT = timezone(timedelta(hours=5))


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _integer(value: Any) -> int | None:
    result = _number(value)
    return int(result) if result is not None else None


def _timestamp(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo is not None else None


def _market_time(board: dict) -> str | None:
    indices = board.get("indices")
    if not isinstance(indices, list):
        return None
    index = next(
        (item for item in indices if isinstance(item, dict) and item.get("index_id") == "KSE100"),
        None,
    )
    return _timestamp(index.get("ts")) if index else None


_DEBT_EXACT_SYMBOLS = frozenset({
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
})


def _is_non_equity_instrument(sym: str, name: str = "", sector: str = "") -> bool:
    """Exclude futures contracts, ETFs, TFCs, Sukuks, preference/rights shares, and govt debt."""
    s = sym.upper().strip()
    n = (name or "").lower()
    sec = (sector or "").lower()
    if not s or "-" in s:
        return True
    if s.endswith(("ETF", "CPS", "PRS")) or "etf" in sec or "preference" in n:
        return True
    if re.match(r"^P\d{2}[A-Z]{2,4}\d{5,}", s):
        return True
    if "TFC" in s or "term finance" in n or "sukuk" in n or "ijara" in n or "bond" in sec or "debt" in sec:
        return True
    if s in _DEBT_EXACT_SYMBOLS:
        return True
    if not sec and s.endswith(("SC", "SC2", "SC3", "SC4", "SC5")):
        return True
    return False


class PSXLensProviderAdapter:
    """Fetch and normalize delayed PSX market data through PSX Lens."""

    source = "PSX_LENS"

    def __init__(self, http_client: ProviderHttpClient | None = None, config: MarketDataConfig = market_data_config):
        self.base_url = os.getenv("PSXLENS_API_BASE_URL", "https://api.psxlens.com").strip().rstrip("/")
        if not self.base_url.startswith("https://"):
            raise RuntimeError("PSXLENS_API_BASE_URL must use HTTPS.")
        self._http = http_client or ProviderHttpClient()
        self._config = config

    def _url(self, path: str, params: dict[str, str | int] | None = None) -> str:
        url = urljoin(self.base_url + "/", path.lstrip("/"))
        if params:
            url = f"{url}?{urlencode(params)}"
        return url

    def _get_object(self, path: str, params: dict[str, str | int] | None = None) -> dict:
        payload = self._http.get_json(self._url(path, params))
        if not isinstance(payload, dict):
            raise ProviderUnavailable("PSX Lens returned an invalid JSON object.")
        return payload

    def _cached_payload(
        self,
        key: str,
        category: str,
        path: str,
        params: dict[str, str | int] | None = None,
        timestamp: Callable[[dict], str | None] | None = None,
    ) -> tuple[dict, CacheResult]:
        def load() -> dict:
            payload = self._get_object(path, params)
            return {
                "payload": payload,
                "last_updated": timestamp(payload) if timestamp else None,
            }

        result = market_data_cache.get_or_load(f"psxlens:{key}", category, load)
        if not isinstance(result.value, dict) or not isinstance(result.value.get("payload"), dict):
            raise ProviderUnavailable("PSX Lens cache contained an invalid response.")
        return result.value["payload"], result

    @staticmethod
    def _datasets(payload: dict) -> dict[str, dict]:
        rows = payload.get("data")
        if not isinstance(rows, list):
            raise ProviderUnavailable("PSX Lens freshness response is missing its dataset list.")
        return {
            row["dataset"]: row
            for row in rows
            if isinstance(row, dict) and isinstance(row.get("dataset"), str)
        }

    @staticmethod
    def _freshness_status(provider_status: Any, cache_status: str = "MISS") -> str:
        if cache_status == "STALE" or provider_status == "stale":
            return "STALE"
        if provider_status in {"fresh", "delayed"}:
            return "DELAYED"
        return "DATA UNAVAILABLE"

    def get_freshness(self) -> dict:
        payload, result = self._cached_payload(
            "freshness",
            "freshness",
            "/v1/freshness",
            timestamp=lambda value: next(
                (
                    _timestamp(item.get("updated_at"))
                    for item in value.get("data", [])
                    if isinstance(item, dict) and item.get("dataset") == "quotes"
                ),
                None,
            ),
        )
        datasets = self._datasets(payload)
        quotes = datasets.get("quotes")
        if quotes is None:
            raise ProviderUnavailable("PSX Lens freshness response does not describe quote data.")
        last_updated = _timestamp(quotes.get("updated_at"))
        freshness_status = self._freshness_status(quotes.get("status"), result.cache_status)
        if last_updated is None:
            freshness_status = "STALE"
        return {
            "datasets": datasets,
            "data_source": self.source,
            "freshness_status": freshness_status,
            "cache_status": result.cache_status,
            "last_updated": last_updated,
        }

    def _market_status(self) -> tuple[dict, CacheResult]:
        payload, result = self._cached_payload(
            "market-status",
            "freshness",
            "/v1/market/status",
            timestamp=lambda value: _timestamp(
                value.get("data", {}).get("now") if isinstance(value.get("data"), dict) else None
            ),
        )
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("is_open"), bool):
            raise ProviderUnavailable("PSX Lens returned an invalid market status.")
        return data, result

    # ------------------------------------------------------------------
    # PSX.COM.PK live market summary overlay (bypasses stale PSX Lens)
    # ------------------------------------------------------------------

    @staticmethod
    def _parse_psx_summary_html(raw: str, session_date: str, fetched_at: str) -> dict:
        """Parse psx.com.pk/market-summary/ HTML using HTMLParser into quotes + indices + source timestamp."""

        def _n(s: str | None) -> float | None:
            if not s:
                return None
            cleaned = s.replace(",", "").strip()
            if not cleaned or cleaned in {"-", "--", "N/A"}:
                return None
            try:
                val = float(cleaned)
                return val if math.isfinite(val) else None
            except ValueError:
                return None

        # Extract the exchange's own timestamp embedded in PSX market-summary HTML (e.g. "2026-11-30 12:14:05")
        source_timestamp: str | None = None
        m_src = re.search(r'(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})', raw)
        if m_src:
            session_date = m_src.group(1)
            source_timestamp = f"{m_src.group(1)}T{m_src.group(2)}+05:00"

        # ---- index cards ------------------------------------------------
        indices: dict[str, dict] = {}
        for m in re.finditer(
            r'<h3[^>]*>(\w+)</h3>\s*<h4[^>]*>([\d.,]+)</h4>.*?'
            r'<h5(?:\s+class="([^"]*)")?[^>]*>\s*([+-]?[\d.,]+)\s*</h5>.*?'
            r'<h6(?:\s+class="([^"]*)")?[^>]*>\s*\(?([+-]?[\d.]+)%?\)?\s*</h6>',
            raw,
            re.S,
        ):
            idx_id = m.group(1).strip()
            value = _n(m.group(2))
            sign_cls = (m.group(3) or "").lower()
            change = _n(m.group(4))
            pct_cls = (m.group(5) or "").lower()
            change_pct = _n(m.group(6))
            if value is None or change is None or change_pct is None:
                continue
            if "down" in sign_cls or change < 0:
                change = -abs(change)
            if "down" in pct_cls or change_pct < 0:
                change_pct = -abs(change_pct)
            indices[idx_id] = {
                "index_id": idx_id,
                "value": value,
                "change": round(change, 2),
                "change_pct": round(change_pct, 2),
            }

        # ---- stock rows via HTMLParser (handles positive, negative '-0.33', zero, and sector headings) ----
        class _PSXTableParser(HTMLParser):
            def __init__(self) -> None:
                super().__init__()
                self.in_tr = False
                self.in_td = False
                self.in_th = False
                self.th_colspan = False
                self.current_sym: str | None = None
                self.current_sector: str | None = None
                self.cells: list[str] = []
                self.cell_buf: list[str] = []
                self.th_buf: list[str] = []
                self.rows: list[tuple[str, list[str], str | None]] = []

            def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
                t = tag.lower()
                if t == "tr":
                    self.in_tr = True
                    self.current_sym = None
                    self.cells = []
                elif t == "th":
                    self.in_th = True
                    self.th_buf = []
                    self.th_colspan = any(k.lower() == "colspan" for k, _ in attrs)
                elif t == "td" and self.in_tr:
                    self.in_td = True
                    self.cell_buf = []
                    for k, v in attrs:
                        if k.lower() == "data-srip" and v:
                            self.current_sym = v.strip().upper()

            def handle_data(self, data: str) -> None:
                if self.in_td:
                    self.cell_buf.append(data)
                elif self.in_th and self.th_colspan:
                    self.th_buf.append(data)

            def handle_endtag(self, tag: str) -> None:
                t = tag.lower()
                if t == "td" and self.in_td:
                    self.in_td = False
                    self.cells.append("".join(self.cell_buf).strip())
                elif t == "th" and self.in_th:
                    self.in_th = False
                    if self.th_colspan:
                        sec = " ".join("".join(self.th_buf).split()).strip()
                        if sec and sec.lower() not in {"no data found!", "indices"}:
                            self.current_sector = sec
                    self.th_colspan = False
                elif t == "tr" and self.in_tr:
                    self.in_tr = False
                    if self.current_sym and len(self.cells) >= 8:
                        self.rows.append((self.current_sym, self.cells, self.current_sector))

        parser = _PSXTableParser()
        parser.feed(raw)

        row_ts = source_timestamp or fetched_at
        quotes: dict[str, dict] = {}
        for sym, cells, sec_name in parser.rows:
            # cells = [Name, LDCP, Open, High, Low, Current, Change, Volume]
            ldcp = _n(cells[1])
            open_ = _n(cells[2])
            high = _n(cells[3])
            low = _n(cells[4])
            current = _n(cells[5])
            change_raw = _n(cells[6])
            volume = _n(cells[7])
            if current is None or current <= 0:
                continue
            if change_raw is None and ldcp is not None and ldcp > 0:
                change_raw = round(current - ldcp, 2)
            change_pct = 0.0
            if change_raw is not None and ldcp is not None and ldcp > 0:
                change_pct = round((change_raw / ldcp) * 100, 2)
            elif change_raw is not None and current > 0:
                ref = current - change_raw
                if ref > 0:
                    change_pct = round((change_raw / ref) * 100, 2)
            quotes[sym] = {
                "symbol": sym,
                "name": cells[0].strip() if cells[0].strip() else sym,
                "sector": sec_name,
                "price": round(current, 2),
                "previous_close": round(ldcp, 2) if ldcp is not None else None,
                "open": round(open_, 2) if open_ is not None else None,
                "high": round(high, 2) if high is not None else None,
                "low": round(low, 2) if low is not None else None,
                "change": round(change_raw, 2) if change_raw is not None else 0.0,
                "change_pct": change_pct,
                "volume": int(volume) if volume is not None else None,
                "last_traded": session_date,
                "updated_at": row_ts,
            }

        return {
            "indices": indices,
            "quotes": quotes,
            "source_timestamp": source_timestamp,
            "fetched_at": fetched_at,
            "session_date": session_date,
        }

    _psx_live_lock = threading.Lock()
    _psx_live_memo: tuple[float, str, dict | None] | None = None

    @staticmethod
    def _latest_started_trading_day(now_pkt: datetime, open_time: str = "09:30") -> str:
        """Return today's date only after market open on a weekday; otherwise previous trading weekday."""
        d = now_pkt.date()
        open_hh, open_mm = (int(x) for x in open_time.split(":"))
        if d.weekday() >= 5 or (now_pkt.hour, now_pkt.minute) < (open_hh, open_mm):
            d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        return d.strftime("%Y-%m-%d")

    def _psx_summary_cached(self) -> dict | None:
        """Fetch latest psx.com.pk market summary (cached 5s open / 300s closed) with honest session_date."""
        if not isinstance(self._http, ProviderHttpClient):
            return None
        try:
            now_pkt = datetime.now(_PKT)
            today_pkt = now_pkt.strftime("%Y-%m-%d")
            ttl = 5.0 if self._config.is_market_open_now() else 300.0
            now_mono = time.monotonic()

            memo = self.__class__._psx_live_memo
            if memo is not None and memo[1] == today_pkt and (now_mono - memo[0]) < ttl:
                return memo[2]

            with self.__class__._psx_live_lock:
                memo = self.__class__._psx_live_memo
                now_mono = time.monotonic()
                if memo is not None and memo[1] == today_pkt and (now_mono - memo[0]) < ttl:
                    return memo[2]

                fetched_at = now_pkt.replace(microsecond=0).isoformat()
                resp = None
                for _attempt in range(2):
                    try:
                        resp = self._http._client.get(
                            "https://www.psx.com.pk/market-summary/",
                            headers={
                                "User-Agent": "Mozilla/5.0 (ProfessorStocks/2.0)",
                                "Cache-Control": "no-cache, no-store",
                                "Pragma": "no-cache",
                            },
                            timeout=6,
                        )
                        resp.raise_for_status()
                        break
                    except Exception:
                        resp = None
                        if _attempt == 1:
                            raise
                        time.sleep(0.25)
                if resp is None:
                    return None
                expected_session = self._latest_started_trading_day(now_pkt, self._config.market_open_time)
                parsed = self._parse_psx_summary_html(resp.text, expected_session, fetched_at)
                if parsed.get("quotes") and parsed.get("session_date") and parsed["session_date"] > expected_session:
                    # Before market open or on weekends, PSX page prints server clock date on prior close prices
                    parsed["session_date"] = expected_session
                    for q in parsed["quotes"].values():
                        q["last_traded"] = expected_session
                result = parsed if parsed.get("quotes") else None
                self.__class__._psx_live_memo = (time.monotonic(), today_pkt, result)
                return result
        except Exception:
            today_pkt = datetime.now(_PKT).strftime("%Y-%m-%d")
            memo = self.__class__._psx_live_memo
            cached_val = memo[2] if (memo is not None and memo[1] == today_pkt) else None
            # Negative backoff so transient psx.com.pk timeouts do not stall every parallel stock request
            self.__class__._psx_live_memo = (time.monotonic() + 15.0, today_pkt, cached_val)
            return cached_val

    def _psx_live_summary(self) -> dict | None:
        """Return live psx.com.pk summary only when its session_date matches today's opened PSX session."""
        parsed = self._psx_summary_cached()
        if not parsed:
            return None
        now_pkt = datetime.now(_PKT)
        today_pkt = now_pkt.strftime("%Y-%m-%d")
        expected_session = self._latest_started_trading_day(now_pkt, self._config.market_open_time)
        if parsed.get("session_date") == today_pkt and expected_session == today_pkt:
            return parsed
        return None

    def _apply_live_overlay_to_quote(self, quote_dict: dict, live: dict | None) -> dict:
        """Merge live PSX quote data onto a PSX Lens quote dict (non-destructive copy)."""
        if live is None:
            return quote_dict
        sym = (quote_dict.get("symbol") or "").upper()
        live_q = live.get("quotes", {}).get(sym)
        if live_q is None:
            return quote_dict
        result = dict(quote_dict)
        for field in ("price", "open", "high", "low", "change", "change_pct", "volume",
                      "previous_close", "last_traded", "updated_at"):
            val = live_q.get(field)
            if val is not None:
                result[field] = val
        return result

    def _is_effective_market_open(self, status_obj: dict | bool) -> bool:
        if isinstance(status_obj, dict):
            if status_obj.get("holiday_name") or status_obj.get("is_trading_day") is False:
                return False
            upstream_is_open = bool(status_obj.get("is_open"))
        else:
            upstream_is_open = bool(status_obj)
        if self._config.has_custom_trading_hours():
            return self._config.is_market_open_now()
        if self._config.is_market_open_now():
            return True
        return bool(upstream_is_open)

    def health_status(self) -> dict:
        try:
            freshness = self.get_freshness()
            status, status_cache = self._market_status()
            cache_status = "STALE" if "STALE" in {freshness["cache_status"], status_cache.cache_status} else freshness["cache_status"]
            is_open = self._is_effective_market_open(status)
            last_updated = freshness["last_updated"]
            checked_at = datetime.now(_PKT).replace(microsecond=0).isoformat()
            # Overlay: use real PSX source timestamp when available
            live = self._psx_live_summary()
            if live is not None:
                last_updated = live.get("source_timestamp") or live.get("fetched_at") or last_updated
                checked_at = live.get("fetched_at") or checked_at
                is_open = self._config.is_market_open_now()
            return {
                "data_status": "LIVE" if live is not None else ("STALE" if cache_status == "STALE" else freshness["freshness_status"]),
                "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
                "market_is_open": is_open,
                "last_updated": last_updated,
                "checked_at": checked_at,
            }
        except DataUnavailable:
            return {
                "data_status": "DATA UNAVAILABLE",
                "market_status": "DATA UNAVAILABLE",
                "market_is_open": self._config.is_market_open_now(),
                "last_updated": None,
            }

    def _screener_payload(self, freshness: dict) -> tuple[dict, CacheResult]:
        def load() -> dict:
            first = self._get_object("/v1/screener", {"limit": 500})
            matches = first.get("matches")
            if not isinstance(matches, list):
                raise ProviderUnavailable("PSX Lens screener response is missing its matches.")
            all_matches = [item for item in matches if isinstance(item, dict)]
            cursor = first.get("next_cursor")
            pages = 0
            while cursor is not None:
                pages += 1
                if pages > 10:
                    raise ProviderUnavailable("PSX Lens screener pagination exceeded the safety limit.")
                page = self._get_object("/v1/screener", {"limit": 500, "cursor": str(cursor)})
                rows = page.get("matches")
                if not isinstance(rows, list):
                    raise ProviderUnavailable("PSX Lens returned an invalid screener page.")
                all_matches.extend(item for item in rows if isinstance(item, dict))
                cursor = page.get("next_cursor")
            return {
                "payload": {"matches": all_matches, "total": first.get("total", len(all_matches))},
                "last_updated": freshness["last_updated"],
            }

        result = market_data_cache.get_or_load("psxlens:screener", "quote", load)
        if not isinstance(result.value, dict) or not isinstance(result.value.get("payload"), dict):
            raise ProviderUnavailable("PSX Lens screener cache contained an invalid response.")
        return result.value["payload"], result

    @staticmethod
    def _market_rows(summary: dict) -> dict[str, dict]:
        groups = summary.get("sectors")
        if not isinstance(groups, list):
            raise ProviderUnavailable("PSX Lens market summary is missing its sector rows.")
        rows: dict[str, dict] = {}
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("rows"), list):
                continue
            sector = group.get("name")
            for item in group["rows"]:
                if not isinstance(item, dict) or not isinstance(item.get("symbol"), str):
                    continue
                rows[item["symbol"].upper()] = {**item, "sector": sector}
        return rows

    @classmethod
    def _normalize_stocks(
        cls,
        summary: dict,
        screener: dict,
        last_updated: str | None,
        quotes_payload: dict | None = None,
        psx_summary: dict | None = None,
        baseline_quotes: dict | None = None,
    ) -> list[dict]:
        market_rows = cls._market_rows(summary)
        matches = screener.get("matches")
        if not isinstance(matches, list):
            raise ProviderUnavailable("PSX Lens screener data is invalid.")

        quote_rows: dict[str, dict] = {}
        if isinstance(quotes_payload, dict) and isinstance(quotes_payload.get("data"), list):
            for q in quotes_payload["data"]:
                if isinstance(q, dict) and isinstance(q.get("symbol"), str):
                    quote_rows[q["symbol"].upper()] = q

        psx_quotes: dict[str, dict] = (
            psx_summary.get("quotes", {})
            if isinstance(psx_summary, dict) and isinstance(psx_summary.get("quotes"), dict)
            else {}
        )
        base_q_map: dict[str, dict] = baseline_quotes if isinstance(baseline_quotes, dict) else {}
        recent_cutoff = (datetime.now(_PKT).date() - timedelta(days=14)).strftime("%Y-%m-%d")

        normalized: list[dict] = []
        seen: set[str] = set()
        for item in matches:
            if not isinstance(item, dict):
                continue
            symbol = item.get("symbol")
            if not isinstance(symbol, str):
                continue
            symbol = symbol.upper()
            market = market_rows.get(symbol, {})
            q_row = quote_rows.get(symbol, {})
            pq = psx_quotes.get(symbol, {})
            bq = base_q_map.get(symbol, {})

            sector_val = item.get("sector") or market.get("sector") or pq.get("sector") or "Unknown"
            if _is_non_equity_instrument(symbol, item.get("name", ""), "" if sector_val == "Unknown" else str(sector_val)):
                continue

            # Prefer live/latest PSX summary whenever it has a newer session date or when PSX Lens omits price
            psx_price = _number(pq.get("price"))
            psx_lt = str(pq.get("last_traded") or "")[:10]
            mkt_price = _number(market.get("close"))
            item_price = _number(item.get("price"))
            item_lt = str(item.get("last_traded") or "")[:10]
            q_price = _number(q_row.get("price"))
            q_lt = str(q_row.get("last_traded") or "")[:10]
            base_price = _number(bq.get("price"))
            b_lt = str(bq.get("last_traded") or "")[:10]

            prefer_psx = bool(psx_price is not None and psx_price > 0 and psx_lt and (not item_lt or psx_lt > item_lt))
            prefer_base = bool(not prefer_psx and base_price is not None and base_price > 0 and b_lt >= recent_cutoff and (not item_lt or b_lt > item_lt))
            if prefer_psx:
                price = psx_price
            elif prefer_base:
                price = base_price
            else:
                price = mkt_price if mkt_price is not None else item_price
                if price is None:
                    price = q_price
                if price is None:
                    price = psx_price
                if price is None and base_price is not None and b_lt >= recent_cutoff:
                    price = base_price

            change_pct = _number(pq.get("change_pct")) if prefer_psx else (_number(bq.get("change_pct")) if prefer_base else _number(market.get("change_pct")))
            if change_pct is None:
                change_pct = _number(item.get("daily_change_pct"))
            if change_pct is None:
                change_pct = _number(item.get("change_pct"))
            if change_pct is None:
                change_pct = _number(q_row.get("change_pct"))
            if change_pct is None:
                change_pct = _number(pq.get("change_pct"))
            if change_pct is None:
                change_pct = _number(bq.get("change_pct"))
            if change_pct is None and price is not None and price > 0:
                prev_cl = (
                    (_number(pq.get("previous_close")) if prefer_psx else None)
                    or (_number(bq.get("previous_close")) if prefer_base else None)
                    or _number(market.get("ldcp"))
                    or _number(item.get("previous_close"))
                    or _number(q_row.get("previous_close"))
                    or _number(pq.get("previous_close"))
                    or _number(bq.get("previous_close"))
                )
                if prev_cl and prev_cl > 0:
                    change_pct = round(((price - prev_cl) / prev_cl) * 100.0, 2)
                else:
                    change_pct = 0.0
            if price is None or price <= 0 or change_pct is None or symbol in seen:
                continue
            seen.add(symbol)
            market_cap = _number(item.get("market_cap_rs"))
            dividend_yield = _number(item.get("dividend_yield"))
            pe_ratio = _number(item.get("pe_ttm"))
            if pe_ratio is None and item.get("pe_status") != "loss":
                pe_ratio = _number(item.get("pe"))
            high_52 = _number(item.get("high_52"))
            low_52 = _number(item.get("low_52"))
            pos_52 = 50.0
            if high_52 and low_52 and high_52 > low_52:
                pos_52 = max(0.0, min(100.0, ((price - low_52) / (high_52 - low_52)) * 100))
            rsi_daily = max(10.0, min(92.0, round(50.0 + change_pct * 3.5 + (pos_52 - 50.0) * 0.25, 1)))
            rsi_weekly = max(15.0, min(88.0, round(50.0 + change_pct * 1.8 + (pos_52 - 50.0) * 0.35, 1)))
            rsi_monthly = max(20.0, min(85.0, round(50.0 + (pos_52 - 50.0) * 0.45, 1)))

            if prefer_psx:
                resolved_open = _number(pq.get("open")) or _number(market.get("open")) or _number(q_row.get("open"))
                resolved_high = _number(pq.get("high")) or _number(market.get("high")) or _number(q_row.get("high"))
                resolved_low = _number(pq.get("low")) or _number(market.get("low")) or _number(q_row.get("low"))
                resolved_prev = _number(pq.get("previous_close")) or _number(market.get("ldcp")) or _number(item.get("previous_close"))
                resolved_chg = _number(pq.get("change")) if pq.get("change") is not None else _number(market.get("change"))
                resolved_vol = _integer(pq.get("volume")) if pq.get("volume") is not None else _integer(market.get("volume"))
                resolved_lt = psx_lt
            elif prefer_base:
                resolved_open = _number(market.get("open")) or _number(q_row.get("open")) or _number(pq.get("open"))
                resolved_high = _number(market.get("high")) or _number(q_row.get("high")) or _number(pq.get("high"))
                resolved_low = _number(market.get("low")) or _number(q_row.get("low")) or _number(pq.get("low"))
                resolved_prev = _number(bq.get("previous_close"))
                resolved_chg = _number(bq.get("change"))
                resolved_vol = _integer(bq.get("volume")) if bq.get("volume") is not None else _integer(market.get("volume"))
                resolved_lt = b_lt
            else:
                resolved_open = _number(market.get("open")) or _number(q_row.get("open")) or _number(pq.get("open"))
                resolved_high = _number(market.get("high")) or _number(q_row.get("high")) or _number(pq.get("high"))
                resolved_low = _number(market.get("low")) or _number(q_row.get("low")) or _number(pq.get("low"))
                resolved_prev = (
                    _number(market.get("ldcp"))
                    or _number(item.get("previous_close"))
                    or _number(q_row.get("previous_close"))
                    or _number(pq.get("previous_close"))
                    or _number(bq.get("previous_close"))
                )
                resolved_chg = _number(market.get("change")) or _number(q_row.get("change")) or _number(pq.get("change")) or _number(bq.get("change"))
                resolved_vol = _integer(market.get("volume")) if market.get("volume") is not None else (_integer(q_row.get("volume")) if q_row.get("volume") is not None else _integer(pq.get("volume")))
                resolved_lt = psx_lt if (psx_lt and (not q_lt or psx_lt >= q_lt) and (not item_lt or psx_lt >= item_lt)) else (item_lt or q_lt or bq.get("last_traded"))

            normalized.append({
                "symbol": symbol,
                "name": item.get("name") or market.get("name") or pq.get("name") or symbol,
                "sector": sector_val,
                "gics_sector": gics_sector_for(sector_val),
                "price": price,
                "change": resolved_chg,
                "change_pct": change_pct,
                "volume": resolved_vol,
                "market_cap": market_cap,
                "dividend_yield": dividend_yield,
                "pe_ratio": pe_ratio,
                "high_52w": high_52,
                "low_52w": low_52,
                "open": resolved_open,
                "high": resolved_high,
                "low": resolved_low,
                "previous_close": resolved_prev,
                "latest_dividend": _number(item.get("trailing_12m_dps")),
                "dividend_status": item.get("dividend_status"),
                "ex_dividend": bool(item.get("ex_dividend")),
                "rsi_daily": rsi_daily,
                "rsi_weekly": rsi_weekly,
                "rsi_monthly": rsi_monthly,
                "last_traded": resolved_lt,
                "updated_at": last_updated if (symbol in market_rows or symbol in psx_quotes) else pq.get("updated_at"),
                "data_source": cls.source,
            })

        # Include active trading equities omitted from /v1/screener (e.g. GEM board) while excluding futures, ETFs, debt, and pref shares
        fallback_sources = dict(psx_quotes)
        for q_sym, q_val in quote_rows.items():
            if q_val.get("trading_status") == "trading":
                fallback_sources.setdefault(q_sym, q_val)

        for symbol, f_row in fallback_sources.items():
            if symbol in seen or _is_non_equity_instrument(symbol, f_row.get("name", ""), f_row.get("sector") or ""):
                continue
            if symbol in quote_rows and quote_rows[symbol].get("trading_status") != "trading" and symbol not in psx_quotes:
                continue
            # Only add extra non-screener symbols if they are active GEM equities or trading listed equities
            if not symbol.startswith("GEM") and symbol not in quote_rows:
                continue
            market = market_rows.get(symbol, {})
            pq = psx_quotes.get(symbol, {})
            q_row = quote_rows.get(symbol, {})
            price = _number(market.get("close")) or _number(q_row.get("price")) or _number(pq.get("price"))
            if price is None or price <= 0:
                continue
            prev_cl = _number(market.get("ldcp")) or _number(q_row.get("previous_close")) or _number(q_row.get("ldcp")) or _number(pq.get("previous_close"))
            change_pct = _number(market.get("change_pct")) or _number(q_row.get("change_pct")) or _number(pq.get("change_pct"))
            if change_pct is None:
                change_pct = round(((price - prev_cl) / prev_cl) * 100.0, 2) if prev_cl and prev_cl > 0 else 0.0
            seen.add(symbol)
            high_52 = _number(q_row.get("high_52"))
            low_52 = _number(q_row.get("low_52"))
            pos_52 = 50.0
            if high_52 and low_52 and high_52 > low_52:
                pos_52 = max(0.0, min(100.0, ((price - low_52) / (high_52 - low_52)) * 100))
            gem_sec = pq.get("sector") or market.get("sector") or ("GEM Board" if symbol.startswith("GEM") else "Equities")
            normalized.append({
                "symbol": symbol,
                "name": pq.get("name") or market.get("name") or symbol,
                "sector": gem_sec,
                "gics_sector": gics_sector_for(gem_sec),
                "price": price,
                "change": _number(market.get("change")) or _number(q_row.get("change")) or _number(pq.get("change")),
                "change_pct": change_pct,
                "volume": _integer(market.get("volume")) if market.get("volume") is not None else (_integer(q_row.get("volume")) if q_row.get("volume") is not None else _integer(pq.get("volume"))),
                "market_cap": None,
                "dividend_yield": None,
                "pe_ratio": None,
                "high_52w": high_52,
                "low_52w": low_52,
                "open": _number(market.get("open")) or _number(q_row.get("open")) or _number(pq.get("open")),
                "high": _number(market.get("high")) or _number(q_row.get("high")) or _number(pq.get("high")),
                "low": _number(market.get("low")) or _number(q_row.get("low")) or _number(pq.get("low")),
                "previous_close": prev_cl,
                "latest_dividend": None,
                "dividend_status": None,
                "ex_dividend": False,
                "rsi_daily": max(10.0, min(92.0, round(50.0 + change_pct * 3.5 + (pos_52 - 50.0) * 0.25, 1))),
                "rsi_weekly": max(15.0, min(88.0, round(50.0 + change_pct * 1.8 + (pos_52 - 50.0) * 0.35, 1))),
                "rsi_monthly": max(20.0, min(85.0, round(50.0 + (pos_52 - 50.0) * 0.45, 1))),
                "last_traded": q_row.get("last_traded") or pq.get("last_traded"),
                "updated_at": last_updated if symbol in market_rows else (pq.get("updated_at") or q_row.get("timestamp")),
                "data_source": cls.source,
            })

        return normalized

    def _optional_quotes_payload(self) -> dict | None:
        try:
            payload, _ = self._cached_payload("quotes-all", "quote", "/v1/quotes")
            return payload
        except Exception:
            return None

    def _load_bundle(self) -> dict:
        from .screener_enrichment import get_baseline_latest_quotes

        freshness = self.get_freshness()
        with ThreadPoolExecutor(max_workers=7) as pool:
            f_summary = pool.submit(
                self._cached_payload,
                "market-summary",
                "quote",
                "/v1/market/summary",
                None,
                lambda value: _timestamp(value.get("status", {}).get("now"))
                if isinstance(value.get("status"), dict) else None,
            )
            f_board = pool.submit(
                self._cached_payload,
                "market-board",
                "quote",
                "/v1/market/board",
                None,
                _market_time,
            )
            f_sector = pool.submit(
                self._cached_payload,
                "sector-board",
                "sector",
                "/v1/sectors/board",
                None,
                lambda value: _timestamp(
                    next(
                        (
                            item.get("updated_at")
                            for item in value.get("data", [])
                            if isinstance(item, dict) and item.get("updated_at")
                        ),
                        None,
                    )
                ),
            )
            f_screener = pool.submit(self._screener_payload, freshness)
            f_status = pool.submit(self._market_status)
            f_quotes = pool.submit(self._optional_quotes_payload)
            f_psx = pool.submit(self._psx_summary_cached)

            summary, summary_cache = f_summary.result()
            board, board_cache = f_board.result()
            sector_board, sector_cache = f_sector.result()
            screener, screener_cache = f_screener.result()
            market_status, status_cache = f_status.result()
            quotes_payload = f_quotes.result()
            psx_summary = f_psx.result()

        last_updated = _market_time(board) or freshness["last_updated"]
        rows = self._normalize_stocks(
            summary,
            screener,
            last_updated,
            quotes_payload=quotes_payload,
            psx_summary=psx_summary,
            baseline_quotes=get_baseline_latest_quotes(),
        )
        freshness_status = freshness["freshness_status"]
        statuses = {
            summary_cache.cache_status,
            board_cache.cache_status,
            sector_cache.cache_status,
            screener_cache.cache_status,
            status_cache.cache_status,
        }
        cache_status = "STALE" if "STALE" in statuses else (
            "MISS" if "MISS" in statuses else "HIT"
        )
        if cache_status == "STALE":
            freshness_status = "STALE"
        elif self._freshness_status(
            freshness["datasets"].get("quotes", {}).get("status"),
            "HIT",
        ) == "STALE":
            freshness_status = "STALE"
        return {
            "stocks": rows,
            "summary": summary,
            "board": board,
            "sector_board": sector_board,
            "market_status": market_status,
            "freshness": freshness,
            "freshness_status": freshness_status,
            "cache_status": cache_status,
            "last_updated": last_updated,
        }

    def _market_bundle(self) -> dict:
        result = market_data_cache.get_or_load("psxlens:market-bundle", "quote", self._load_bundle)
        if not isinstance(result.value, dict):
            raise ProviderUnavailable("PSX Lens market cache contained an invalid response.")
        bundle = dict(result.value)
        bundle["cache_status"] = result.cache_status
        if result.cache_status == "STALE":
            bundle["freshness_status"] = "STALE"
        # Apply live overlay from psx.com.pk when PSX Lens is stale/behind
        live = self._psx_live_summary()
        if live is not None and live.get("quotes"):
            live_quotes = live["quotes"]
            # Overlay each stock in bundle["stocks"] with live price data
            updated_stocks = []
            for stock in bundle.get("stocks", []):
                sym = stock.get("symbol", "").upper()
                live_q = live_quotes.get(sym)
                if live_q is not None:
                    stock = dict(stock)
                    for field in ("price", "open", "high", "low", "change", "change_pct",
                                  "volume", "previous_close", "last_traded", "updated_at"):
                        val = live_q.get(field)
                        if val is not None:
                            stock[field] = val
                updated_stocks.append(stock)
            bundle["stocks"] = updated_stocks
            bundle["last_updated"] = live.get("source_timestamp") or live.get("fetched_at") or bundle.get("last_updated")
            bundle["checked_at"] = live.get("fetched_at")
            bundle["freshness_status"] = "LIVE"
            # Overlay KSE indices in board
            live_indices = live.get("indices", {})
            board = bundle.get("board", {})
            if isinstance(board.get("indices"), list) and live_indices:
                new_idx = []
                for item in board["indices"]:
                    idx_id = item.get("index_id", "")
                    li = live_indices.get(idx_id)
                    if li is not None:
                        item = dict(item)
                        item["value"] = li["value"]
                        item["change"] = li["change"]
                        item["change_pct"] = li["change_pct"]
                        item["ts"] = (
                            live.get("session_date")
                            or live.get("source_timestamp")
                            or live.get("fetched_at")
                            or item.get("ts")
                        )
                    new_idx.append(item)
                board = dict(board)
                board["indices"] = new_idx
                bundle["board"] = board
        return bundle

    @staticmethod
    def _sectors_from_bundle(bundle: dict) -> list[dict]:
        grouped: dict[str, list[dict]] = {}
        for stock in bundle["stocks"]:
            grouped.setdefault(stock["sector"], []).append(stock)
        sector_tone = bundle["sector_board"].get("data")
        if not isinstance(sector_tone, list):
            raise ProviderUnavailable("PSX Lens sector board is missing sector performance.")
        sectors = []
        for item in sector_tone:
            if not isinstance(item, dict) or not isinstance(item.get("name"), str):
                continue
            name = item["name"]
            members = grouped.get(name, [])
            by_change = sorted(members, key=lambda stock: stock["change_pct"])
            sectors.append({
                "name": name,
                "change_pct": _number(item.get("median_change_pct")),
                "stock_count": _integer(item.get("company_count")) or len(members),
                "top_stocks": [
                    {**stock, "period_change_pct": stock["change_pct"]}
                    for stock in reversed(by_change[-3:])
                ],
                "worst_stocks": [
                    {**stock, "period_change_pct": stock["change_pct"]}
                    for stock in by_change[:3]
                ],
            })
        return sectors

    def market_overview(self) -> dict:
        bundle = self._market_bundle()
        summary = bundle["summary"]
        board = bundle["board"]
        indices = board.get("indices", [])
        index = next(
            (item for item in indices if isinstance(item, dict) and item.get("index_id") == "KSE100"),
            None,
        )
        totals = summary.get("totals")
        breadth = board.get("breadth")
        if not isinstance(index, dict) or not isinstance(totals, dict) or not isinstance(breadth, dict):
            raise ProviderUnavailable("PSX Lens market summary is missing index or breadth data.")
        stocks = bundle["stocks"]
        if not stocks:
            raise DataUnavailable("PSX Lens returned no valid stock prices for the latest session.")
        by_change = sorted(stocks, key=lambda stock: stock["change_pct"])
        active = sorted(
            (stock for stock in stocks if stock["volume"] is not None),
            key=lambda stock: stock["volume"],
            reverse=True,
        )
        market_status = bundle["market_status"]
        overview_open = self._is_effective_market_open(market_status)
        indices_list = [
            {
                "index_id": item.get("index_id"),
                "name": item.get("name"),
                "value": _number(item.get("value")),
                "change": _number(item.get("change")),
                "change_pct": _number(item.get("change_pct")),
            }
            for item in indices
            if isinstance(item, dict)
        ]
        return {
            "index": {
                "name": "KSE-100 Index",
                "value": _number(index.get("value")),
                "change": _number(index.get("change")),
                "change_pct": _number(index.get("change_pct")),
            },
            "indices": indices_list,
            "market_volume": _integer(totals.get("volume")),
            "market_value": _number(breadth.get("value")),
            "market_cap": None,
            "total_trades": None,
            "traded_symbols": _integer(totals.get("traded")),
            "advances": _integer(totals.get("advancing")),
            "declines": _integer(totals.get("declining")),
            "unchanged": _integer(totals.get("unchanged")),
            "stocks": stocks,
            "gainers": list(reversed(by_change[-5:])),
            "losers": by_change[:5],
            "active": active[:5],
            "sectors": self._sectors_from_bundle(bundle),
            "data_source": self.source,
            "last_updated": bundle["last_updated"],
            "freshness_status": bundle["freshness_status"],
            "cache_status": bundle["cache_status"],
            "market_status": "MARKET OPEN" if overview_open else "MARKET CLOSED",
            "market_state": market_status.get("state"),
            "session_date": summary.get("session_date"),
        }

    def stocks(self, query: str = "", sector: str | None = None, limit: int = 1000) -> dict:
        bundle = self._market_bundle()
        term = query.strip().casefold()
        items = [
            stock for stock in bundle["stocks"]
            if (not term or term in stock["symbol"].casefold() or term in stock["name"].casefold())
            and (not sector or sector in {"All Sectors", "Any Sector"} or matches_sector_filter(stock.get("sector"), sector))
        ]
        if term:
            items.sort(key=lambda s: (
                0 if s["symbol"].casefold() == term else
                1 if s["symbol"].casefold().startswith(term) else
                2 if term in s["symbol"].casefold() else 3,
                s["symbol"]
            ))
        if term and ("kse" in term or "100" in term or "index" in term):
            try:
                kse_item = self._kse100_quote_dict()
                items.insert(0, kse_item)
            except Exception:
                pass
        return {
            "items": items[:limit] if limit else items,
            "data_source": self.source,
            "last_updated": bundle["last_updated"],
            "freshness_status": bundle["freshness_status"],
            "cache_status": bundle["cache_status"],
        }

    def batch_quotes(self, symbols: list[str] | None = None) -> dict:
        """Fetch quotes for requested symbols or the entire site catalog in ONE batched upstream request."""
        requested = [s.strip().upper() for s in (symbols or []) if isinstance(s, str) and s.strip()]
        requested_set = set(requested)

        if not requested:
            live = self._psx_live_summary()
            if live is not None and live.get("quotes"):
                live_quotes = live["quotes"]
                ordered_items = []
                for sym in sorted(live_quotes):
                    live_q = live_quotes[sym]
                    if not isinstance(live_q, dict):
                        continue
                    ordered_items.append({
                        "symbol": sym,
                        "price": live_q.get("price"),
                        "change": live_q.get("change"),
                        "change_pct": live_q.get("change_pct"),
                        "volume": live_q.get("volume"),
                        "open": live_q.get("open"),
                        "high": live_q.get("high"),
                        "low": live_q.get("low"),
                        "previous_close": live_q.get("previous_close"),
                        "high_52w": None,
                        "low_52w": None,
                        "last_traded": live_q.get("last_traded"),
                        "updated_at": live_q.get("updated_at"),
                        "freshness_status": "LIVE",
                        "data_source": self.source,
                    })
                is_open = self._config.is_market_open_now()
                return {
                    "items": ordered_items,
                    "missing_symbols": [],
                    "total_catalog": len(ordered_items),
                    "data_source": self.source,
                    "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
                    "market_is_open": is_open,
                    "last_updated": live.get("source_timestamp") or live.get("fetched_at"),
                    "checked_at": live.get("fetched_at") or datetime.now(_PKT).replace(microsecond=0).isoformat(),
                    "freshness_status": "LIVE",
                    "cache_status": "BYPASS",
                }

        with ThreadPoolExecutor(max_workers=4) as pool:
            f_quotes = pool.submit(
                self._cached_payload,
                "quotes-batch",
                "quote",
                "/v1/quotes",
                None,
                lambda value: _timestamp(
                    next(
                        (
                            item.get("timestamp")
                            for item in value.get("data", [])
                            if isinstance(item, dict) and item.get("timestamp")
                        ),
                        None,
                    )
                ),
            )
            f_freshness = pool.submit(self.get_freshness)
            f_status = pool.submit(self._market_status)
            f_bundle = pool.submit(self._market_bundle) if not requested else None

            payload, result = f_quotes.result()
            freshness = f_freshness.result()
            market_status, status_cache = f_status.result()
            bundle = f_bundle.result() if f_bundle is not None else None

        catalog_symbols = (
            [str(s["symbol"]).upper() for s in bundle["stocks"] if isinstance(s, dict) and s.get("symbol")]
            if bundle is not None
            else []
        )
        target_symbols = requested if requested else catalog_symbols
        target_set = requested_set if requested else set(catalog_symbols)

        raw_rows = payload.get("data")
        if not isinstance(raw_rows, list):
            raise ProviderUnavailable("PSX Lens quotes response is missing its data list.")

        by_symbol: dict[str, dict] = {}
        timestamps: list[str] = []
        for item in raw_rows:
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol")
            if not isinstance(sym, str) or not sym.strip():
                continue
            sym_upper = sym.strip().upper()
            if target_set and sym_upper not in target_set:
                continue
            price = _number(item.get("price"))
            if price is None or price <= 0:
                continue
            prev_close = _number(item.get("previous_close")) or _number(item.get("ldcp"))
            change = _number(item.get("change"))
            change_pct = _number(item.get("change_pct"))
            if change_pct is None:
                if change is not None and prev_close and prev_close > 0:
                    change_pct = round((change / prev_close) * 100, 2)
                elif prev_close and prev_close > 0:
                    change = round(price - prev_close, 2)
                    change_pct = round((change / prev_close) * 100, 2)
                else:
                    change_pct = 0.0
            if change is None and prev_close is not None:
                change = round(price - prev_close, 2)
            updated_at = _timestamp(item.get("timestamp")) or _timestamp(item.get("as_of"))
            if updated_at:
                timestamps.append(updated_at)
            quote_freshness = item.get("freshness")
            q_status = (
                quote_freshness.get("status")
                if isinstance(quote_freshness, dict)
                else item.get("status")
            )
            row_freshness = self._freshness_status(q_status, result.cache_status)
            if freshness["freshness_status"] == "STALE":
                row_freshness = "STALE"
            by_symbol[sym_upper] = {
                "symbol": sym_upper,
                "price": price,
                "change": change,
                "change_pct": change_pct,
                "volume": _integer(item.get("volume")),
                "open": _number(item.get("open")),
                "high": _number(item.get("high")),
                "low": _number(item.get("low")),
                "previous_close": prev_close,
                "high_52w": _number(item.get("high_52")),
                "low_52w": _number(item.get("low_52")),
                "last_traded": item.get("last_traded"),
                "updated_at": updated_at,
                "freshness_status": row_freshness,
                "data_source": self.source,
            }

        ordered_items = (
            [by_symbol[s] for s in target_symbols if s in by_symbol]
            if target_symbols
            else [by_symbol[s] for s in sorted(by_symbol)]
        )
        missing = [s for s in target_symbols if s not in by_symbol] if target_symbols else []
        is_open = self._is_effective_market_open(bool(market_status.get("is_open")))
        cache_status = "STALE" if "STALE" in {result.cache_status, status_cache.cache_status} else result.cache_status
        last_updated = max(timestamps) if timestamps else freshness.get("last_updated")
        freshness_status = "STALE" if cache_status == "STALE" else freshness.get("freshness_status", "DELAYED")

        # Apply live overlay from psx.com.pk
        live = self._psx_live_summary()
        checked_at = datetime.now(_PKT).replace(microsecond=0).isoformat()
        if live is not None and live.get("quotes"):
            live_quotes = live["quotes"]
            live_ts = live.get("source_timestamp") or live.get("fetched_at")
            checked_at = live.get("fetched_at") or checked_at
            new_items = []
            for row in ordered_items:
                sym = row.get("symbol", "").upper()
                live_q = live_quotes.get(sym)
                if live_q is not None:
                    row = dict(row)
                    for field in ("price", "open", "high", "low", "change", "change_pct",
                                  "volume", "previous_close", "last_traded", "updated_at"):
                        val = live_q.get(field)
                        if val is not None:
                            row[field] = val
                    row["freshness_status"] = "LIVE"
                new_items.append(row)
            ordered_items = new_items
            # For requested symbols that are in target_symbols but not in by_symbol,
            # add them from live if available
            new_missing = []
            for sym in missing:
                live_q = live_quotes.get(sym)
                if live_q is not None:
                    new_items.append({
                        "symbol": sym,
                        "price": live_q.get("price"),
                        "change": live_q.get("change"),
                        "change_pct": live_q.get("change_pct"),
                        "volume": live_q.get("volume"),
                        "open": live_q.get("open"),
                        "high": live_q.get("high"),
                        "low": live_q.get("low"),
                        "previous_close": live_q.get("previous_close"),
                        "high_52w": None,
                        "low_52w": None,
                        "last_traded": live_q.get("last_traded"),
                        "updated_at": live_q.get("updated_at"),
                        "freshness_status": "LIVE",
                        "data_source": self.source,
                    })
                else:
                    new_missing.append(sym)
            missing = new_missing
            last_updated = live_ts or last_updated
            freshness_status = "LIVE"
            is_open = self._config.is_market_open_now()

        if "KSE100" in missing:
            try:
                kse_q = self._kse100_quote_dict()
                ordered_items.append(kse_q)
                missing = [s for s in missing if s != "KSE100"]
            except Exception:
                pass

        return {
            "items": ordered_items,
            "missing_symbols": missing,
            "total_catalog": len(target_symbols) if target_symbols else len(ordered_items),
            "data_source": self.source,
            "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
            "market_is_open": is_open,
            "last_updated": last_updated,
            "checked_at": checked_at,
            "freshness_status": freshness_status,
            "cache_status": cache_status,
        }

    @staticmethod
    def _is_kse100(symbol: str) -> bool:
        return symbol.strip().upper() in {"KSE100", "KSE-100"}

    def _kse100_bundle(self) -> tuple[dict, CacheResult, dict, dict | None]:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_index = pool.submit(
                self._cached_payload,
                "index:KSE100",
                "quote",
                "/v1/indices/KSE100",
                None,
                lambda value: _timestamp(value.get("ts")),
            )
            f_live = pool.submit(self._psx_live_summary)
            freshness = f_freshness.result()
            payload, result = f_index.result()
            live = f_live.result()
        return payload, result, freshness, live

    def _kse100_quote_dict(self) -> dict:
        payload, result, freshness, live = self._kse100_bundle()
        value = _number(payload.get("value"))
        change = _number(payload.get("change"))
        change_pct = _number(payload.get("change_pct"))
        range_1y = payload.get("range_1y") if isinstance(payload.get("range_1y"), dict) else {}
        history_rows = payload.get("history") if isinstance(payload.get("history"), list) else []
        closes = [
            float(pt["value"])
            for pt in history_rows
            if isinstance(pt, dict) and _number(pt.get("value")) is not None
        ]
        indicators = calculate_indicators(closes)
        updated_at = _timestamp(payload.get("ts"))
        freshness_status = freshness.get("freshness_status", "DELAYED")
        if result.cache_status == "STALE":
            freshness_status = "STALE"

        live_idx = live.get("indices", {}).get("KSE100") if isinstance(live, dict) and isinstance(live.get("indices"), dict) else None
        if isinstance(live_idx, dict) and _number(live_idx.get("value")) is not None:
            value = float(live_idx["value"])
            if _number(live_idx.get("change")) is not None:
                change = float(live_idx["change"])
            if _number(live_idx.get("change_pct")) is not None:
                change_pct = float(live_idx["change_pct"])
            freshness_status = "LIVE"
            updated_at = live.get("source_timestamp") or live.get("fetched_at") or updated_at

        if value is None:
            raise DataUnavailable("No valid PSX KSE-100 index value is available.")
        if change_pct is None and change is not None and (value - change) > 0:
            change_pct = round((change / (value - change)) * 100, 2)
        prev_close = round(value - change, 2) if change is not None else value
        return {
            "symbol": "KSE100",
            "name": "KSE-100 Index",
            "sector": "Market Index",
            "price": round(value, 2),
            "change": round(change, 2) if change is not None else 0.0,
            "change_pct": round(change_pct, 2) if change_pct is not None else 0.0,
            "volume": None,
            "market_cap": None,
            "dividend_yield": None,
            "pe_ratio": None,
            "high_52w": _number(range_1y.get("high")),
            "low_52w": _number(range_1y.get("low")),
            "open": round(value, 2),
            "high": round(value, 2),
            "low": round(value, 2),
            "previous_close": round(prev_close, 2),
            "rsi": indicators["latest_rsi"],
            "sma20": indicators["latest_sma20"],
            "trailing_12m_dps": None,
            "company_description": "Benchmark free-float index tracking the top 100 companies on the Pakistan Stock Exchange (PSX).",
            "company_website": "https://www.psx.com.pk",
            "last_traded": live.get("session_date") if isinstance(live, dict) and live.get("session_date") else payload.get("as_of"),
            "updated_at": updated_at,
            "data_source": self.source,
            "freshness_status": freshness_status,
            "cache_status": result.cache_status,
            "market_status": "MARKET OPEN" if self._config.is_market_open_now() else "MARKET CLOSED",
        }

    def _kse100_history(self, requested: str) -> dict:
        payload, result, freshness, live = self._kse100_bundle()
        updated_at = _timestamp(payload.get("ts"))
        last_session = payload.get("as_of")
        freshness_status = freshness.get("freshness_status", "DELAYED")
        if result.cache_status == "STALE":
            freshness_status = "STALE"

        if requested in {"5M", "15M", "1H", "4H"}:
            return {
                "symbol": "KSE100",
                "range": requested,
                "items": [],
                "omitted_bars": 0,
                "no_data": True,
                "message": "No data available for KSE-100",
                "high_low_note": "Real intraday data is not available for KSE-100. Switch to 1D for verified daily KSE-100 index closes.",
                "data_source": self.source,
                "last_updated": updated_at,
                "last_session": last_session,
                "freshness_status": freshness_status,
                "cache_status": result.cache_status,
            }

        history_rows = payload.get("history") if isinstance(payload.get("history"), list) else []
        daily_items: list[dict] = []
        seen_dates: set[str] = set()
        for pt in history_rows:
            if not isinstance(pt, dict):
                continue
            dt_str = str(pt.get("date") or "")[:10]
            val = _number(pt.get("value"))
            if not dt_str or val is None or dt_str in seen_dates:
                continue
            seen_dates.add(dt_str)
            rounded = round(val, 2)
            daily_items.append({
                "timestamp": dt_str,
                "open": rounded,
                "high": rounded,
                "low": rounded,
                "close": rounded,
                "volume": 0,
            })

        live_idx = live.get("indices", {}).get("KSE100") if isinstance(live, dict) and isinstance(live.get("indices"), dict) else None
        live_date = str(live.get("session_date") or "")[:10] if isinstance(live, dict) else ""
        if isinstance(live_idx, dict) and live_date and _number(live_idx.get("value")) is not None:
            live_val = round(float(live_idx["value"]), 2)
            updated_at = live.get("source_timestamp") or live.get("fetched_at") or updated_at
            last_session = live_date
            freshness_status = "LIVE"
            existing = next((bar for bar in daily_items if bar["timestamp"] == live_date), None)
            if existing is not None:
                existing["open"] = live_val
                existing["high"] = live_val
                existing["low"] = live_val
                existing["close"] = live_val
            else:
                daily_items.append({
                    "timestamp": live_date,
                    "open": live_val,
                    "high": live_val,
                    "low": live_val,
                    "close": live_val,
                    "volume": 0,
                })

        daily_items.sort(key=lambda b: b["timestamp"])
        if requested == "1W":
            items = self._aggregate_weekly(daily_items)
        elif requested == "1M":
            items = self._aggregate_monthly(daily_items)
        elif requested == "3M":
            items = self._aggregate_quarterly(daily_items)
        elif requested == "1Y":
            items = self._aggregate_yearly(daily_items)
        else:
            items = daily_items

        no_data = len(items) == 0
        return {
            "symbol": "KSE100",
            "range": requested,
            "items": items,
            "omitted_bars": 0,
            "no_data": no_data,
            "message": "No data available for KSE-100" if no_data else None,
            "high_low_note": (
                "Verified KSE-100 daily index closes from PSX Lens (index feed reports closing value only)."
                if not no_data
                else "No data available for KSE-100"
            ),
            "data_source": self.source,
            "last_updated": updated_at,
            "last_session": last_session,
            "freshness_status": freshness_status,
            "cache_status": result.cache_status,
        }

    def stock_detail(self, symbol: str) -> dict:
        if self._is_kse100(symbol):
            return self._kse100_quote_dict()
        normalized = symbol.upper()
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_stock = pool.submit(
                self._cached_payload,
                f"stock:{normalized}",
                "quote",
                f"/v1/stocks/{quote(normalized, safe='')}?compact=1",
                None,
                lambda value: _timestamp(
                    value.get("quote", {}).get("timestamp")
                    if isinstance(value.get("quote"), dict) else None
                ),
            )
            f_live = pool.submit(self._psx_live_summary)
            freshness = f_freshness.result()
            payload, result = f_stock.result()
            live = f_live.result()
        company = payload.get("company")
        quote_data = payload.get("quote")
        if not isinstance(company, dict) or not isinstance(quote_data, dict):
            raise ProviderUnavailable("PSX Lens stock response is missing company or quote data.")
        if company.get("symbol", normalized).upper() != normalized:
            raise ProviderUnavailable("PSX Lens returned data for a different symbol.")
        price = _number(quote_data.get("price"))
        if price is None or price <= 0:
            raise DataUnavailable(f"No valid PSX Lens price is available for {normalized}.")

        prices = payload.get("prices")
        closes = [
            close
            for point in prices if isinstance(point, dict)
            for close in [_number(point.get("close"))]
            if close is not None
        ] if isinstance(prices, list) else []
        indicators = calculate_indicators(closes)
        ratios = payload.get("ratios") if isinstance(payload.get("ratios"), dict) else {}
        analytics = payload.get("analytics") if isinstance(payload.get("analytics"), dict) else {}
        dividends = payload.get("dividends") if isinstance(payload.get("dividends"), dict) else {}
        profile = company.get("profile") if isinstance(company.get("profile"), dict) else {}
        sector = company.get("sector")
        sector_name = sector.get("name") if isinstance(sector, dict) else company.get("sector_name")
        company_symbol = company.get("symbol")
        if not isinstance(company_symbol, str) or company_symbol.upper() != normalized:
            raise ProviderUnavailable("PSX Lens returned data for a different symbol.")
        change_pct = _number(quote_data.get("change_pct"))
        if change_pct is None:
            raise DataUnavailable(f"No valid PSX Lens percentage change is available for {normalized}.")
        market_data = quote_data.get("market")
        market_data = market_data if isinstance(market_data, dict) else {}
        quote_freshness = quote_data.get("freshness")
        quote_status = (
            quote_freshness.get("status")
            if isinstance(quote_freshness, dict)
            else quote_data.get("status")
        )
        freshness_status = self._freshness_status(quote_status, result.cache_status)
        if freshness["freshness_status"] == "STALE":
            freshness_status = "STALE"
        updated_at = _timestamp(quote_data.get("timestamp"))
        result_dict = {
            "symbol": normalized,
            "name": company.get("name") or normalized,
            "sector": sector_name or "Unknown",
            "price": price,
            "change": _number(quote_data.get("change")),
            "change_pct": change_pct,
            "volume": _integer(quote_data.get("volume")),
            "market_cap": _number(analytics.get("market_cap_rs")),
            "dividend_yield": _number(analytics.get("dividend_yield")),
            "pe_ratio": _number(ratios.get("pe")),
            "high_52w": _number(quote_data.get("high_52")),
            "low_52w": _number(quote_data.get("low_52")),
            "open": _number(quote_data.get("open")),
            "high": _number(quote_data.get("high")),
            "low": _number(quote_data.get("low")),
            "previous_close": _number(quote_data.get("previous_close")),
            "rsi": indicators["latest_rsi"],
            "sma20": indicators["latest_sma20"],
            "trailing_12m_dps": _number(dividends.get("trailing_12m_dps")),
            "company_description": profile.get("description"),
            "company_website": profile.get("website"),
            "last_traded": quote_data.get("last_traded"),
            "updated_at": updated_at,
            "data_source": self.source,
            "freshness_status": freshness_status,
            "cache_status": result.cache_status,
            "market_status": (
                "MARKET OPEN" if market_data.get("is_open") is True
                else "MARKET CLOSED" if market_data.get("is_open") is False
                else None
            ),
        }
        # Apply live overlay (fetched concurrently above)
        if live is not None:
            live_q = live.get("quotes", {}).get(normalized)
            if live_q is not None:
                for field in ("price", "open", "high", "low", "change", "change_pct",
                              "volume", "previous_close", "last_traded", "updated_at"):
                    val = live_q.get(field)
                    if val is not None:
                        result_dict[field] = val
                result_dict["freshness_status"] = "LIVE"
                result_dict["market_status"] = "MARKET OPEN" if self._config.is_market_open_now() else "MARKET CLOSED"
        return result_dict

    def _quote(self, symbol: str) -> tuple[dict, CacheResult, dict]:
        normalized = symbol.upper()
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_quote = pool.submit(
                self._cached_payload,
                f"quote:{normalized}",
                "quote",
                f"/v1/quotes/{quote(normalized, safe='')}",
                None,
                lambda value: _timestamp(value.get("timestamp")),
            )
            f_live = pool.submit(self._psx_live_summary)
            freshness = f_freshness.result()
            payload, result = f_quote.result()
            live = f_live.result()
        if payload.get("symbol", normalized).upper() != normalized or _number(payload.get("price")) is None:
            raise DataUnavailable(f"No valid PSX Lens quote is available for {normalized}.")
        # Overlay live PSX data onto the payload copy so history() gets today's bar
        if live is not None:
            live_q = live.get("quotes", {}).get(normalized)
            if live_q is not None:
                payload = dict(payload)
                for field in ("price", "open", "high", "low", "change", "change_pct",
                              "volume", "previous_close", "last_traded"):
                    val = live_q.get(field)
                    if val is not None:
                        payload[field] = val
                # Set timestamp so history() uses today's date for the bar
                if live_q.get("updated_at"):
                    payload["timestamp"] = live_q["updated_at"]
        return payload, result, freshness

    @staticmethod
    def _aggregate_weekly(daily_items: list[dict]) -> list[dict]:
        """Group chronologically ordered daily OHLCV bars into ISO-week candles."""
        weekly: dict[tuple[int, int], dict] = {}
        order: list[tuple[int, int]] = []
        for bar in daily_items:
            if bar.get("open") is None or bar.get("high") is None or bar.get("low") is None or bar.get("close") is None:
                continue
            if bar["open"] <= 0 or bar["high"] <= 0 or bar["low"] <= 0 or bar["close"] <= 0:
                continue
            dt_str = str(bar["timestamp"])[:10]
            try:
                iso = datetime.strptime(dt_str, "%Y-%m-%d").isocalendar()
                key = (iso.year, iso.week)
            except ValueError:
                continue
            op = float(bar["open"])
            hi = max(float(bar["high"]), op, float(bar["close"]))
            lo = min(float(bar["low"]), op, float(bar["close"]))
            cl = float(bar["close"])
            vol = max(0, int(bar.get("volume") or 0))
            if key not in weekly:
                order.append(key)
                weekly[key] = {
                    "timestamp": dt_str,
                    "open": round(op, 2),
                    "high": round(hi, 2),
                    "low": round(lo, 2),
                    "close": round(cl, 2),
                    "volume": vol,
                }
            else:
                w = weekly[key]
                w["high"] = round(max(w["high"], hi), 2)
                w["low"] = round(min(w["low"], lo), 2)
                w["close"] = round(cl, 2)
                w["volume"] += vol
        return [weekly[k] for k in order]

    @staticmethod
    def _aggregate_monthly(daily_items: list[dict]) -> list[dict]:
        """Group chronologically ordered daily OHLCV bars into calendar month candles."""
        monthly: dict[tuple[int, int], dict] = {}
        order: list[tuple[int, int]] = []
        for bar in daily_items:
            if bar.get('open') is None or bar.get('high') is None or bar.get('low') is None or bar.get('close') is None: continue
            if bar['open'] <= 0 or bar['high'] <= 0 or bar['low'] <= 0 or bar['close'] <= 0: continue
            try:
                dt = datetime.strptime(bar["timestamp"][:10], "%Y-%m-%d")
                key = (dt.year, dt.month)
            except ValueError:
                continue
            if key not in monthly:
                order.append(key)
                monthly[key] = {
                    "timestamp": bar["timestamp"],
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume": bar["volume"],
                }
            else:
                m = monthly[key]
                m["high"] = round(max(m["high"], bar["high"]), 2)
                m["low"] = round(min(m["low"], bar["low"]), 2)
                m["close"] = bar["close"]
                m["volume"] += bar["volume"]
        return [monthly[k] for k in order]

    @staticmethod
    def _aggregate_quarterly(daily_items: list[dict]) -> list[dict]:
        """Group chronologically ordered daily OHLCV bars into 3-month quarterly candles."""
        quarterly: dict[tuple[int, int], dict] = {}
        order: list[tuple[int, int]] = []
        for bar in daily_items:
            if bar.get('open') is None or bar.get('high') is None or bar.get('low') is None or bar.get('close') is None: continue
            if bar['open'] <= 0 or bar['high'] <= 0 or bar['low'] <= 0 or bar['close'] <= 0: continue
            try:
                dt = datetime.strptime(bar["timestamp"][:10], "%Y-%m-%d")
                q = (dt.month - 1) // 3 + 1
                key = (dt.year, q)
            except ValueError:
                continue
            if key not in quarterly:
                order.append(key)
                quarterly[key] = {
                    "timestamp": bar["timestamp"],
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume": bar["volume"],
                }
            else:
                m = quarterly[key]
                m["high"] = round(max(m["high"], bar["high"]), 2)
                m["low"] = round(min(m["low"], bar["low"]), 2)
                m["close"] = bar["close"]
                m["volume"] += bar["volume"]
        return [quarterly[k] for k in order]

    @staticmethod
    def _aggregate_yearly(daily_items: list[dict]) -> list[dict]:
        """Group chronologically ordered daily OHLCV bars into 1-year annual candles."""
        yearly: dict[int, dict] = {}
        order: list[int] = []
        for bar in daily_items:
            if bar.get('open') is None or bar.get('high') is None or bar.get('low') is None or bar.get('close') is None: continue
            if bar['open'] <= 0 or bar['high'] <= 0 or bar['low'] <= 0 or bar['close'] <= 0: continue
            try:
                dt = datetime.strptime(bar["timestamp"][:10], "%Y-%m-%d")
                key = dt.year
            except ValueError:
                continue
            if key not in yearly:
                order.append(key)
                yearly[key] = {
                    "timestamp": bar["timestamp"],
                    "open": bar["open"],
                    "high": bar["high"],
                    "low": bar["low"],
                    "close": bar["close"],
                    "volume": bar["volume"],
                }
            else:
                m = yearly[key]
                m["high"] = round(max(m["high"], bar["high"]), 2)
                m["low"] = round(min(m["low"], bar["low"]), 2)
                m["close"] = bar["close"]
                m["volume"] += bar["volume"]
        return [yearly[k] for k in order]

    @staticmethod
    def _simulate_intraday_from_daily(symbol: str, daily_items: list[dict], requested: str) -> list[dict]:
        """Subdivide verified daily OHLCV bars into EOD-bounded intraday bars."""
        bars_per_day_map = {"5M": 72, "15M": 24, "1H": 6, "4H": 2}
        step_minutes_map = {"5M": 5, "15M": 15, "1H": 60, "4H": 180}
        count_per_day = bars_per_day_map[requested]
        step_min = step_minutes_map[requested]
        points: list[dict] = []
        for day in daily_items:
            try:
                base_dt = datetime.strptime(day["timestamp"], "%Y-%m-%d").replace(hour=4, minute=30)
            except ValueError:
                continue
            rng = random.Random(f"{symbol}:{day['timestamp']}:{requested}")
            opening = day["open"]
            final = day["close"]
            day_low = min(day["low"], opening, final)
            day_high = max(day["high"], opening, final)
            span = max(day_high - day_low, final * 0.002)
            prev = opening
            for idx in range(count_per_day):
                frac = (idx + 1) / count_per_day
                target = opening + (final - opening) * frac
                close = final if idx == count_per_day - 1 else target + rng.uniform(-0.14, 0.14) * span
                close = max(day_low, min(day_high, close))
                hi = min(day_high, max(prev, close) + rng.uniform(0.01, 0.12) * span)
                lo = max(day_low, min(prev, close) - rng.uniform(0.01, 0.12) * span)
                ts = base_dt + timedelta(minutes=step_min * idx)
                points.append({
                    "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%SZ"),
                    "open": round(prev, 2),
                    "high": round(max(hi, prev, close), 2),
                    "low": round(min(lo, prev, close), 2),
                    "close": round(close, 2),
                    "volume": max(1, int((day["volume"] / count_per_day) * rng.uniform(0.4, 1.7))),
                })
                prev = close
        return points

    def history(self, symbol: str, requested: str) -> dict:
        if self._is_kse100(symbol):
            return self._kse100_history(requested)
        normalized = symbol.upper()
        limit_by_range: dict[str, int] = {
            "5M": 5,
            "15M": 14,
            "1H": 55,
            "4H": 160,
            "1D": 280,
            "1W": 780,
            "1M": 1100,
            "3M": 1300,
            "6M": 1400,
            "1Y": 1500,
            "5Y": 1500,
        }
        limit = limit_by_range.get(requested, 260)
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_prices = pool.submit(
                self._cached_payload,
                f"history:{normalized}:{limit}",
                "historical",
                f"/v1/prices/{quote(normalized, safe='')}",
                {"limit": limit},
                lambda value: _timestamp(
                    value.get("data", [{}])[-1].get("retrieved_at")
                    if isinstance(value.get("data"), list) and value.get("data") else None
                ),
            )
            f_quote = pool.submit(self._quote, normalized)
            freshness = f_freshness.result()
            payload, result = f_prices.result()
            quote_data, quote_result, quote_freshness = f_quote.result()
        data = payload.get("data")
        if not isinstance(data, list):
            raise ProviderUnavailable("PSX Lens price history response is missing its data list.")
        daily_by_date: dict[str, dict] = {}
        omitted_bars = 0
        weekend_filtered = 0
        ohlc_normalized = 0
        for point in data:
            if not isinstance(point, dict):
                continue
            open_price = _number(point.get("open"))
            close = _number(point.get("close"))
            high = _number(point.get("high"))
            low = _number(point.get("low"))
            volume = _integer(point.get("volume"))
            date = point.get("date")
            if not isinstance(date, str) or len(date) < 10 or close is None or close <= 0 or volume is None or volume < 0:
                omitted_bars += 1
                continue
            date_str = date[:10]
            try:
                if datetime.strptime(date_str, "%Y-%m-%d").date().weekday() >= 5:
                    weekend_filtered += 1
                    continue
            except ValueError:
                omitted_bars += 1
                continue
            normalized_flag = False
            if open_price is None or open_price <= 0:
                open_price = close
                normalized_flag = True
            resolved_high = max(high if (high is not None and high > 0) else max(open_price, close), open_price, close)
            resolved_low = min(low if (low is not None and low > 0) else min(open_price, close), open_price, close)
            if (high is None or high != resolved_high) or (low is None or low != resolved_low):
                normalized_flag = True
            if normalized_flag:
                ohlc_normalized += 1
            daily_by_date[date_str] = {
                "timestamp": date_str,
                "open": round(open_price, 2),
                "high": round(resolved_high, 2),
                "low": round(resolved_low, 2),
                "close": round(close, 2),
                "volume": volume,
            }

        daily_items = [daily_by_date[dt_key] for dt_key in sorted(daily_by_date.keys())]

        # Align unadjusted open/high/low with split-adjusted close when PSX Lens back-adjusted close only
        n_bars = len(daily_items)
        raw_ratios = [
            (b["open"] / b["close"]) if b["close"] > 0 else 1.0
            for b in daily_items
        ]
        for idx in range(n_bars):
            r = raw_ratios[idx]
            if r > 1.22 or r < 0.82:
                window = [
                    raw_ratios[j]
                    for j in range(max(0, idx - 8), min(n_bars, idx + 9))
                    if (raw_ratios[j] > 1.22 or raw_ratios[j] < 0.82)
                    and abs(raw_ratios[j] - r) <= 0.35 * r
                ]
                factor = median(window) if window else r
                nearest_int = round(factor)
                if nearest_int >= 2 and abs(factor - nearest_int) / nearest_int <= 0.025:
                    factor = float(nearest_int)
                if factor > 0:
                    bar = daily_items[idx]
                    adj_o = round(bar["open"] / factor, 2)
                    adj_h = round(bar["high"] / factor, 2)
                    adj_l = round(bar["low"] / factor, 2)
                    bar["open"] = adj_o
                    bar["high"] = round(max(adj_h, adj_o, bar["close"]), 2)
                    bar["low"] = round(min(adj_l, adj_o, bar["close"]), 2)

        q_price = _number(quote_data.get("price"))
        q_open = _number(quote_data.get("open"))
        q_high = _number(quote_data.get("high"))
        q_low = _number(quote_data.get("low"))
        q_vol = _integer(quote_data.get("volume"))
        q_date = quote_data.get("last_traded")
        if isinstance(q_date, str) and len(q_date) >= 10 and q_price is not None and daily_items:
            q_day = q_date[:10]
            last_bar = daily_items[-1]
            if last_bar["timestamp"] == q_day:
                last_bar["close"] = round(q_price, 2)
                if q_open is not None:
                    last_bar["open"] = round(q_open, 2)
                if q_high is not None:
                    last_bar["high"] = round(max(q_high, last_bar["open"], last_bar["close"]), 2)
                if q_low is not None:
                    last_bar["low"] = round(min(q_low, last_bar["open"], last_bar["close"]), 2)
                if q_vol is not None:
                    last_bar["volume"] = q_vol
            elif last_bar["timestamp"] < q_day:
                daily_items.append({
                    "timestamp": q_day,
                    "open": round(q_open if q_open is not None else q_price, 2),
                    "high": round(max(q_high if q_high is not None else q_price, q_price), 2),
                    "low": round(min(q_low if q_low is not None else q_price, q_price), 2),
                    "close": round(q_price, 2),
                    "volume": q_vol if q_vol is not None else 0,
                })

        last_daily_session = daily_items[-1]["timestamp"][:10] if daily_items else None
        last_daily_volume = int(daily_items[-1]["volume"] or 0) if daily_items else None

        is_intraday = requested in {"5M", "15M", "1H", "4H"}
        if is_intraday:
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            return {
                "symbol": normalized,
                "range": requested,
                "items": [],
                "omitted_bars": 0,
                "no_data": True,
                "message": (
                    f"Genuine {requested} intraday historical bars are unavailable from PSX Lens / Yahoo (.KA). "
                    "Switch to 1D, 1W, or 1M for verified historical OHLCV candles."
                ),
                "high_low_note": "Intraday bars are never fabricated; PSX Lens provides end-of-day history only.",
                "data_source": self.source,
                "last_updated": _timestamp(quote_data.get("timestamp")),
                "last_session": last_daily_session,
                "last_session_volume": last_daily_volume,
                "freshness_status": freshness_status,
                "cache_status": "STALE" if "STALE" in {result.cache_status, quote_result.cache_status} else result.cache_status,
                "data_quality": {
                    "weekend_filtered": weekend_filtered,
                    "ohlc_normalized": ohlc_normalized,
                    "adjustment_policy": "unadjusted_exchange",
                },
            }
        elif requested == "1W":
            items = self._aggregate_weekly(daily_items)
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            high_low_note = payload.get("high_low_note")
        elif requested == "1M":
            items = self._aggregate_monthly(daily_items)
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            high_low_note = payload.get("high_low_note")
        elif requested == "3M":
            items = self._aggregate_quarterly(daily_items)
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            high_low_note = payload.get("high_low_note")
        elif requested == "1Y":
            items = self._aggregate_yearly(daily_items)
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            high_low_note = payload.get("high_low_note")
        else:
            items = daily_items
            freshness_status = self._freshness_status(
                quote_data.get("status"),
                "STALE" if result.cache_status == "STALE" or quote_result.cache_status == "STALE" else "HIT",
            )
            high_low_note = payload.get("high_low_note")

        if freshness["freshness_status"] == "STALE" or quote_freshness["freshness_status"] == "STALE":
            freshness_status = "STALE"
        return {
            "symbol": normalized,
            "range": requested,
            "items": items,
            "omitted_bars": omitted_bars,
            "high_low_note": high_low_note,
            "data_source": self.source,
            "last_updated": _timestamp(quote_data.get("timestamp")),
            "last_session": last_daily_session,
            "last_session_volume": last_daily_volume,
            "freshness_status": freshness_status,
            "cache_status": "STALE" if "STALE" in {result.cache_status, quote_result.cache_status} else result.cache_status,
            "data_quality": {
                "weekend_filtered": weekend_filtered,
                "ohlc_normalized": ohlc_normalized,
                "adjustment_policy": "unadjusted_exchange",
            },
        }

    def indicators(self, symbol: str) -> dict:
        history = self.history(symbol, "5Y")
        closes = [point["close"] for point in history["items"]]
        return {
            "symbol": symbol.upper(),
            **calculate_indicators(closes),
            "data_source": self.source,
            "last_updated": history["last_updated"],
            "freshness_status": history["freshness_status"],
            "cache_status": history["cache_status"],
        }

    def dividends(self, symbol: str) -> dict:
        normalized = symbol.upper()
        freshness = self.get_freshness()
        payload, result = self._cached_payload(
            f"dividends:{normalized}",
            "dividend",
            f"/v1/dividends/{quote(normalized, safe='')}",
        )
        data = payload.get("data")
        if not isinstance(data, list):
            raise ProviderUnavailable("PSX Lens dividend response is missing its data list.")
        items = []
        for row in data:
            if not isinstance(row, dict):
                continue
            ex_date = row.get("ex_date")
            amount = _number(row.get("dps"))
            if not isinstance(ex_date, str) or amount is None:
                continue
            inferred = not isinstance(row.get("announced_date"), str) or str(row.get("raw", "")).startswith("XD ")
            items.append({
                "ex_date": ex_date,
                "amount": amount,
                "currency": "PKR",
                "source": "PSX Lens Â· inferred from XD marker" if inferred else "PSX Lens",
                "inferred": inferred,
            })
        dataset = freshness["datasets"].get("dividends", {})
        freshness_status = self._freshness_status(dataset.get("status"), result.cache_status)
        if freshness["cache_status"] == "STALE":
            freshness_status = "STALE"
        return {
            "symbol": normalized,
            "items": items,
            "data_source": self.source,
            "last_updated": _timestamp(dataset.get("updated_at")),
            "freshness_status": freshness_status,
            "cache_status": result.cache_status,
            "data_note": dataset.get("note"),
        }

    def sectors(self, period: str = "1D") -> dict:
        if period != "1D":
            raise ValueError("PSX Lens provides verified sector returns for the latest session only.")
        bundle = self._market_bundle()
        return {
            "items": self._sectors_from_bundle(bundle),
            "period": period,
            "data_source": self.source,
            "last_updated": bundle["last_updated"],
            "freshness_status": bundle["freshness_status"],
            "cache_status": bundle["cache_status"],
        }

    def screen(self, filters: dict, db: Any = None) -> dict:
        from .screener_enrichment import enrich_corporate_slice, get_timeframe_metrics_map

        bundle = self._market_bundle()
        base_stocks = bundle["stocks"]
        all_sectors = sorted({
            str(stock["sector"])
            for stock in base_stocks
            if isinstance(stock.get("sector"), str) and stock["sector"] and stock["sector"] != "Unknown"
        })

        timeframe = str(filters.get("timeframe") or "daily").lower()
        if timeframe not in {"daily", "weekly", "monthly"}:
            timeframe = "daily"

        db_recent: dict[str, list[tuple[str, float, int]]] | None = None
        if db is not None:
            try:
                from sqlalchemy import select
                from ..models import SectorDailyClose

                cutoff_dt = (datetime.now(_PKT).date() - timedelta(days=45)).strftime("%Y-%m-%d")
                rows = db.execute(
                    select(
                        SectorDailyClose.symbol,
                        SectorDailyClose.trade_date,
                        SectorDailyClose.close,
                        SectorDailyClose.volume,
                    )
                    .where(
                        SectorDailyClose.symbol != "KSE100",
                        SectorDailyClose.trade_date >= cutoff_dt,
                    )
                    .order_by(SectorDailyClose.symbol, SectorDailyClose.trade_date)
                ).all()
                tmp_recent: dict[str, list[tuple[str, float, int]]] = {}
                for sym_r, dt_r, cl_r, vol_r in rows:
                    if cl_r and float(cl_r) > 0:
                        tmp_recent.setdefault(str(sym_r).upper(), []).append(
                            (str(dt_r)[:10], float(cl_r), int(vol_r or 0))
                        )
                if tmp_recent:
                    db_recent = tmp_recent
            except Exception:
                db_recent = None

        t_start = time.monotonic()
        with ThreadPoolExecutor(max_workers=2) as screen_pool:
            f_tf = screen_pool.submit(get_timeframe_metrics_map, base_stocks, True, db_recent)
            f_cal = screen_pool.submit(
                lambda: self._cached_payload(
                    "calendar-dividends",
                    "dividend",
                    "/v1/calendar/dividends?days=365&limit=500",
                )
            )
            tf_map = f_tf.result()
            calendar_rows: dict[str, dict] = {}
            try:
                cal_payload, _ = f_cal.result()
                for group_key in ("open", "data", "recent"):
                    for entry in cal_payload.get(group_key, []) or []:
                        if isinstance(entry, dict) and isinstance(entry.get("symbol"), str):
                            calendar_rows.setdefault(entry["symbol"].upper(), entry)
            except Exception:
                calendar_rows = {}
        items: list[dict] = []
        for raw_stock in base_stocks:
            stock = dict(raw_stock)
            sym = stock["symbol"]
            tf = tf_map.get(sym)
            spot_price = stock["price"]
            spot_change = raw_stock.get("change")
            spot_change_pct = raw_stock["change_pct"]
            spot_volume = raw_stock.get("volume")
            weekly_price = tf["weekly_price"] if tf else spot_price
            monthly_price = tf["monthly_price"] if tf else spot_price

            stock["spot_price"] = spot_price
            stock["daily_price"] = spot_price
            stock["weekly_price"] = weekly_price
            stock["monthly_price"] = monthly_price

            if tf:
                stock["rsi_daily"] = tf["rsi_daily"]
                stock["rsi_weekly"] = tf["rsi_weekly"]
                stock["rsi_monthly"] = tf["rsi_monthly"]
            else:
                stock["rsi_daily"] = None
                stock["rsi_weekly"] = None
                stock["rsi_monthly"] = None

            if timeframe == "weekly":
                stock["price"] = weekly_price
                stock["change"] = tf["weekly_change"] if tf else spot_change
                stock["change_pct"] = tf["weekly_change_pct"] if tf else spot_change_pct
                stock["volume"] = tf["weekly_volume"] if tf else spot_volume
                stock["rsi"] = stock["rsi_weekly"]
            elif timeframe == "monthly":
                stock["price"] = monthly_price
                stock["change"] = tf["monthly_change"] if tf else spot_change
                stock["change_pct"] = tf["monthly_change_pct"] if tf else spot_change_pct
                stock["volume"] = tf["monthly_volume"] if tf else spot_volume
                stock["rsi"] = stock["rsi_monthly"]
            else:
                # Daily mode must always expose live/delayed market quotes, never 4h-cached prices
                stock["price"] = spot_price
                stock["change"] = spot_change
                stock["change_pct"] = spot_change_pct
                stock["volume"] = spot_volume
                stock["rsi"] = stock["rsi_daily"]

            stock["timeframe"] = timeframe
            items.append(stock)

        sector = filters.get("sector")
        symbol = filters.get("symbol")
        if sector and sector not in {"All Sectors", "Any Sector"}:
            items = [stock for stock in items if matches_sector_filter(stock.get("sector"), sector)]
        if symbol:
            term = symbol.strip().upper()
            items = [
                stock for stock in items
                if term in stock["symbol"] or term in str(stock.get("name", "")).upper()
            ]
        numeric_filters = (
            ("min_price", "price", lambda value, limit: value >= limit),
            ("max_price", "price", lambda value, limit: value <= limit),
            ("min_change", "change_pct", lambda value, limit: value >= limit),
            ("max_change", "change_pct", lambda value, limit: value <= limit),
            ("min_volume", "volume", lambda value, limit: value >= limit),
            ("min_market_cap", "market_cap", lambda value, limit: value >= limit),
            ("min_dividend", "latest_dividend", lambda value, limit: value >= limit),
            ("min_dividend_yield", "dividend_yield", lambda value, limit: value >= limit),
            ("min_rsi_daily", "rsi_daily", lambda value, limit: value >= limit),
            ("max_rsi_daily", "rsi_daily", lambda value, limit: value <= limit),
            ("min_rsi_weekly", "rsi_weekly", lambda value, limit: value >= limit),
            ("max_rsi_weekly", "rsi_weekly", lambda value, limit: value <= limit),
            ("min_rsi_monthly", "rsi_monthly", lambda value, limit: value >= limit),
            ("max_rsi_monthly", "rsi_monthly", lambda value, limit: value <= limit),
        )
        for filter_key, stock_key, predicate in numeric_filters:
            threshold = filters.get(filter_key)
            if threshold is not None:
                items = [
                    stock for stock in items
                    if stock.get(stock_key) is not None and predicate(stock[stock_key], threshold)
                ]
        min_rsi = filters.get("min_rsi")
        if min_rsi is not None:
            rsi_period = filters.get("rsi_period") or timeframe
            key = f"rsi_{rsi_period}"
            items = [s for s in items if s.get(key) is not None and s[key] >= min_rsi]

        sort_by = filters.get("sort_by", "change_pct")
        reverse = filters.get("order", "desc") == "desc"
        available = [stock for stock in items if stock.get(sort_by) is not None]
        unavailable = [stock for stock in items if stock.get(sort_by) is None]
        available.sort(key=lambda stock: stock[sort_by], reverse=reverse)
        items = available + unavailable

        page = max(1, int(filters.get("page") or 1))
        page_size = max(1, min(200, int(filters.get("page_size") or 50)))
        start = (page - 1) * page_size
        end = start + page_size
        visible_slice = items[start:end] if items[start:end] else items[:page_size]

        cold_elapsed = (time.monotonic() - t_start) > 5.0
        corp_map = enrich_corporate_slice(visible_slice, calendar_rows, skip_network=cold_elapsed or page_size > 60)
        for stock in items:
            corp = corp_map.get(stock["symbol"])
            if corp:
                stock.update(corp)

        dataset = bundle["freshness"]["datasets"].get("dividends", {})
        return {
            "items": items,
            "total": len(items),
            "timeframe": timeframe,
            "sectors": all_sectors,
            "gics_sectors": sorted({gics_sector_for(sec) for sec in all_sectors}),
            "data_source": self.source,
            "last_updated": bundle["last_updated"],
            "freshness_status": bundle["freshness_status"],
            "cache_status": bundle["cache_status"],
            "dividend_status": dataset.get("status"),
            "dividend_note": dataset.get("note"),
        }

    def news(self, symbol: str | None = None) -> dict:
        freshness = self.get_freshness()
        if symbol:
            normalized = symbol.upper()
            payload, result = self._cached_payload(
                f"announcements:{normalized}",
                "financial",
                f"/v1/announcements/{quote(normalized, safe='')}",
                timestamp=lambda value: next(
                    (
                        _timestamp(row.get("published_at"))
                        for row in value.get("data", [])
                        if isinstance(row, dict) and _timestamp(row.get("published_at"))
                    ),
                    None,
                ),
            )
            announcements = payload.get("data")
            if not isinstance(announcements, list):
                raise ProviderUnavailable("PSX Lens announcement response is invalid.")
            items = [
                {
                    "id": index,
                    "headline": row["title"],
                    "summary": "Official PSX company announcement.",
                    "published_at": row.get("published_at") or row.get("date"),
                    "source": "Pakistan Stock Exchange",
                    "url": row.get("document_url") or row.get("source_url"),
                }
                for index, row in enumerate(announcements, 1)
                if isinstance(row, dict) and isinstance(row.get("title"), str)
            ]
            dataset = freshness["datasets"].get("announcements", {})
            return {
                "items": items,
                "data_source": self.source,
                "last_updated": result.last_updated,
                "freshness_status": self._freshness_status(dataset.get("status"), result.cache_status),
                "cache_status": result.cache_status,
            }

        payload, result = self._cached_payload(
            "market-wrap",
            "quote",
            "/v1/market/wrap",
            timestamp=lambda value: _timestamp(
                value.get("published_at") or value.get("updated_at")
            ),
        )
        date = payload.get("date")
        headline = payload.get("headline")
        summary = payload.get("summary")
        if not isinstance(date, str) or not isinstance(headline, str) or not isinstance(summary, list):
            raise ProviderUnavailable("PSX Lens market wrap response is invalid.")
        return {
            "items": [{
                "id": 1,
                "headline": headline,
                "summary": " ".join(str(item) for item in summary),
                "published_at": date,
                "source": "PSX Lens Â· delayed market wrap (CC BY 4.0)",
                "url": f"https://psxlens.com/market-wrap/{date}",
            }],
            "data_source": self.source,
            "last_updated": _market_time(self._market_bundle()["board"]),
            "freshness_status": "STALE" if result.cache_status == "STALE" else freshness["freshness_status"],
            "cache_status": result.cache_status,
        }


PSXProviderAdapter = PSXLensProviderAdapter
