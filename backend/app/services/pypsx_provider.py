"""Backend-only adapter for the pyPSX paper/market data API.

This provider is completely independent of the PSX Lens provider and the
Kaggle dataset. It uses its own credentials, base URL, cache namespace, and
source identifier ("PYPSX"). No Kaggle data is read, written, or modified.
"""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from urllib.parse import quote

from .cache import CacheResult, market_data_cache
from .config import MarketDataConfig, market_data_config
from .indicators import calculate_indicators
from .provider_errors import DataUnavailable, ProviderNotFound, ProviderUnavailable
from .provider_http import ProviderHttpClient

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    _PKT = ZoneInfo("Asia/Karachi")
except ZoneInfoNotFoundError:
    from datetime import timedelta

    _PKT = timezone(timedelta(hours=5))


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if result == result and abs(result) != float("inf") else None


def _integer(value):
    result = _number(value)
    return int(result) if result is not None else None


def _timestamp(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.isoformat() if parsed.tzinfo is not None else None


class PyPSXProviderAdapter:
    """Fetch and normalize market data through the pyPSX API.

    Source identity: every response includes "data_source": "PYPSX".
    Cache namespace: "pypsx:*" (separate from "psxlens:*").
    """

    source = "PYPSX"

    def __init__(self, http_client: ProviderHttpClient | None = None, config: MarketDataConfig = market_data_config):
        self.base_url = os.getenv("PYPSX_API_BASE_URL", "https://paper-api.pypsx.com").strip().rstrip("/")
        if not self.base_url.startswith("https://"):
            raise RuntimeError("PYPSX_API_BASE_URL must use HTTPS.")
        self.api_key_id = os.getenv("PYPSX_API_KEY_ID", "").strip()
        self.api_secret_key = os.getenv("PYPSX_API_SECRET_KEY", "").strip()
        if not self.api_key_id or not self.api_secret_key:
            raise RuntimeError("PYPSX_API_KEY_ID and PYPSX_API_SECRET_KEY must be configured.")
        self._http = http_client or ProviderHttpClient()
        self._config = config

    def _auth_headers(self) -> dict[str, str]:
        return {
            "PYPSX-API-KEY-ID": self.api_key_id,
            "PYPSX-API-SECRET-KEY": self.api_secret_key,
            "Accept": "application/json",
        }

    def _url(self, path: str, params: dict | None = None) -> str:
        from urllib.parse import urlencode, urljoin

        url = urljoin(self.base_url + "/", path.lstrip("/"))
        if params:
            url = f"{url}?{urlencode(params)}"
        return url

    def _get_object(self, path: str, params: dict | None = None) -> dict:
        payload = self._http.get_json(self._url(path, params), headers=self._auth_headers())
        if not isinstance(payload, dict):
            raise ProviderUnavailable("pyPSX returned an invalid JSON object.")
        return payload

    def _cached_payload(self, key, category, path, params=None, timestamp=None):
        def load() -> dict:
            payload = self._get_object(path, params)
            return {
                "payload": payload,
                "last_updated": timestamp(payload) if timestamp else None,
            }

        result = market_data_cache.get_or_load(f"pypsx:{key}", category, load)
        if not isinstance(result.value, dict) or not isinstance(result.value.get("payload"), dict):
            raise ProviderUnavailable("pyPSX cache contained an invalid response.")
        return result.value["payload"], result

    @staticmethod
    def _freshness_status(provider_status, cache_status="MISS"):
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
            timestamp=lambda value: _timestamp(value.get("updated_at")),
        )
        return {
            "payload": payload,
            "data_source": self.source,
            "freshness_status": self._freshness_status(payload.get("status"), result.cache_status),
            "cache_status": result.cache_status,
            "last_updated": _timestamp(payload.get("updated_at")),
        }

    def _market_status(self):
        payload, result = self._cached_payload(
            "market-status",
            "freshness",
            "/v1/market/status",
            timestamp=lambda value: _timestamp(value.get("now")) if isinstance(value.get("data"), dict) else None,
        )
        data = payload.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("is_open"), bool):
            raise ProviderUnavailable("pyPSX returned an invalid market status.")
        return data, result

    def health_status(self) -> dict:
        try:
            freshness = self.get_freshness()
            status, status_cache = self._market_status()
            cache_status = (
                "STALE"
                if "STALE" in {freshness["cache_status"], status_cache.cache_status}
                else freshness["cache_status"]
            )
            is_open = self._config.is_market_open_now()
            last_updated = freshness["last_updated"]
            checked_at = datetime.now(_PKT).replace(microsecond=0).isoformat()
            return {
                "data_status": "LIVE" if cache_status != "STALE" else "STALE",
                "market_status": "MARKET OPEN" if is_open else "MARKET CLOSED",
                "market_is_open": is_open,
                "last_updated": last_updated,
                "checked_at": checked_at,
                "data_source": self.source,
            }
        except DataUnavailable:
            return {
                "data_status": "DATA UNAVAILABLE",
                "market_status": "DATA UNAVAILABLE",
                "market_is_open": self._config.is_market_open_now(),
                "last_updated": None,
                "data_source": self.source,
            }

    def _quote(self, symbol: str):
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
            freshness = f_freshness.result()
            payload, result = f_quote.result()
        if payload.get("symbol", normalized).upper() != normalized or _number(payload.get("price")) is None:
            raise DataUnavailable(f"No valid pyPSX quote is available for {normalized}.")
        return payload, result, freshness

    INTRADAY_TFS = {"5M": "5m", "15M": "15m", "1H": "1h", "4H": "4h"}

    def history(self, symbol: str, requested: str, days: int | None = None) -> dict:
        """Fetch historical OHLCV candles from pyPSX.

        Routes intraday timeframes (5M, 15M, 1H, 4H) to
        /api/v1/market/historical-intraday and daily+ timeframes to
        /v1/historical/{symbol}. Returns candles sorted chronologically.
        """
        normalized = symbol.upper()
        tf_upper = requested.upper()

        if tf_upper in self.INTRADAY_TFS:
            return self._history_intraday(normalized, tf_upper, days)

        return self._history_daily(normalized, tf_upper, days)

    def _history_daily(
        self, normalized: str, requested: str, days: int | None = None
    ) -> dict:
        """Fetch daily OHLCV candles from pyPSX /v1/historical/{symbol}."""
        from datetime import date, timedelta

        if days is None:
            days = 260

        end_date = date.today()
        start_date = end_date - timedelta(days=days + 10)

        items_by_date: dict[str, dict] = {}
        cursor: str | None = None
        total_count = 0

        while True:
            params: dict = {
                "start": start_date.isoformat(),
                "end": end_date.isoformat(),
            }
            if cursor:
                params["cursor"] = cursor

            payload, result = self._cached_payload(
                f"history:{normalized}:{start_date.isoformat()}:{end_date.isoformat()}:{cursor or 'first'}",
                "historical",
                f"/v1/historical/{quote(normalized, safe='')}",
                params,
                None,
            )

            data = payload.get("data")
            if not isinstance(data, list):
                break

            for point in data:
                if not isinstance(point, dict):
                    continue
                date_str = point.get("date")
                if not isinstance(date_str, str) or len(date_str) < 10:
                    continue
                date_str = date_str[:10]

                open_price = _number(point.get("open"))
                close = _number(point.get("close"))
                high = _number(point.get("high"))
                low = _number(point.get("low"))
                volume = _integer(point.get("volume"))

                if close is None or close <= 0:
                    continue
                if volume is None or volume < 0:
                    continue

                if open_price is None or open_price <= 0:
                    open_price = close
                resolved_high = max(
                    high if (high is not None and high > 0) else max(open_price, close),
                    open_price,
                    close,
                )
                resolved_low = min(
                    low if (low is not None and low > 0) else min(open_price, close),
                    open_price,
                    close,
                )
                if resolved_high < resolved_low:
                    continue

                items_by_date[date_str] = {
                    "timestamp": f"{date_str}T00:00:00+00:00",
                    "open": round(open_price, 2),
                    "high": round(resolved_high, 2),
                    "low": round(resolved_low, 2),
                    "close": round(close, 2),
                    "volume": volume,
                }

            total_count = payload.get("count", total_count)
            next_cursor = payload.get("next_cursor")
            if not next_cursor:
                break
            cursor = next_cursor

        daily_items = [items_by_date[k] for k in sorted(items_by_date.keys())]
        last_session = str(daily_items[-1]["timestamp"])[:10] if daily_items else None

        return {
            "symbol": normalized,
            "range": requested,
            "items": daily_items,
            "data_source": self.source,
            "last_session": last_session,
            "count": total_count,
        }

    def _history_intraday(
        self, normalized: str, tf_upper: str, days: int | None = None
    ) -> dict:
        """Fetch intraday OHLCV candles from pyPSX /api/v1/market/historical-intraday.

        interval maps 5M->5m, 15M->15m, 1H->1h, 4H->4h.
        Response candles are [timestamp, open, high, low, close, volume] arrays
        in Pakistan time (+05:00).
        """
        from datetime import datetime, timedelta, timezone

        interval = self.INTRADAY_TFS[tf_upper]
        if days is None:
            days = 3

        end_date = datetime.now(timezone(timedelta(hours=5))).date()
        start_date = end_date - timedelta(days=days)

        from_str = f"{start_date.isoformat()}T09:30:00+05:00"
        to_str = f"{end_date.isoformat()}T15:30:00+05:00"

        params = {
            "symbol": normalized,
            "from": from_str,
            "to": to_str,
            "interval": interval,
        }

        payload, result = self._cached_payload(
            f"intraday:{normalized}:{from_str}:{to_str}:{interval}",
            "historical",
            "/api/v1/market/historical-intraday",
            params,
            None,
        )

        results = payload.get("results")
        if not isinstance(results, list) or not results:
            return {
                "symbol": normalized,
                "range": tf_upper,
                "items": [],
                "data_source": self.source,
                "last_session": None,
                "count": 0,
            }

        result_entry = results[0]
        candles = result_entry.get("candles")
        if not isinstance(candles, list):
            return {
                "symbol": normalized,
                "range": tf_upper,
                "items": [],
                "data_source": self.source,
                "last_session": None,
                "count": 0,
            }

        items: list[dict] = []
        for candle in candles:
            if not isinstance(candle, list) or len(candle) < 6:
                continue
            ts_str = candle[0]
            open_price = _number(candle[1])
            high = _number(candle[2])
            low = _number(candle[3])
            close = _number(candle[4])
            volume = _integer(candle[5])

            if not isinstance(ts_str, str):
                continue
            if close is None or close <= 0:
                continue
            if volume is None or volume < 0:
                continue
            if open_price is None or open_price <= 0:
                open_price = close
            resolved_high = max(
                high if (high is not None and high > 0) else max(open_price, close),
                open_price,
                close,
            )
            resolved_low = min(
                low if (low is not None and low > 0) else min(open_price, close),
                open_price,
                close,
            )
            if resolved_high < resolved_low:
                continue

            items.append(
                {
                    "timestamp": ts_str,
                    "open": round(open_price, 2),
                    "high": round(resolved_high, 2),
                    "low": round(resolved_low, 2),
                    "close": round(close, 2),
                    "volume": volume,
                }
            )

        items.sort(key=lambda x: x["timestamp"])
        last_session = items[-1]["timestamp"] if items else None

        return {
            "symbol": normalized,
            "range": tf_upper,
            "items": items,
            "data_source": self.source,
            "last_session": last_session,
            "count": len(items),
        }

    def stock_detail(self, symbol: str) -> dict:
        normalized = symbol.upper()
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_stock = pool.submit(
                self._cached_payload,
                f"stock:{normalized}",
                "quote",
                f"/v1/stocks/{quote(normalized, safe='')}?compact=1",
                None,
                lambda value: _timestamp(value.get("quote", {}).get("timestamp"))
                if isinstance(value.get("quote"), dict)
                else None,
            )
            freshness = f_freshness.result()
            payload, result = f_stock.result()
        company = payload.get("company")
        quote_data = payload.get("quote")
        if not isinstance(company, dict) or not isinstance(quote_data, dict):
            raise ProviderUnavailable("pyPSX stock response is missing company or quote data.")
        if company.get("symbol", normalized).upper() != normalized:
            raise ProviderUnavailable("pyPSX returned data for a different symbol.")
        price = _number(quote_data.get("price"))
        if price is None or price <= 0:
            raise DataUnavailable(f"No valid pyPSX price is available for {normalized}.")
        prices = payload.get("prices")
        closes = [
            close
            for point in prices
            if isinstance(point, dict)
            for close in [_number(point.get("close"))]
            if close is not None
        ] if isinstance(prices, list) else []
        indicators = calculate_indicators(closes)
        return {
            "symbol": normalized,
            "company": company,
            "quote": quote_data,
            "prices": prices,
            "indicators": indicators,
            "data_source": self.source,
            "freshness_status": freshness.get("freshness_status"),
            "cache_status": result.cache_status,
        }

    def indicators(self, symbol: str, days: int | None = None) -> dict:
        normalized = symbol.upper()
        # Compute indicators from daily historical data since /v1/stocks/{symbol} is not available on pyPSX.
        history = self._history_daily(normalized, "1D", days=days if days is not None else 260)
        closes = [
            point["close"]
            for point in history.get("items", [])
            if point.get("close") is not None
        ]
        indicators = calculate_indicators(closes)
        return {
            "symbol": normalized,
            "indicators": indicators,
            "data_source": self.source,
        }

    def dividends(self, symbol: str) -> dict:
        normalized = symbol.upper()
        payload, result = self._cached_payload(
            f"dividends:{normalized}",
            "dividend",
            f"/v1/stocks/{quote(normalized, safe='')}/dividends",
            None,
            None,
        )
        return {
            "symbol": normalized,
            "dividends": payload.get("dividends", []),
            "data_source": self.source,
            "cache_status": result.cache_status,
        }

    def sectors(self, period: str = "1D") -> dict:
        payload, result = self._cached_payload(
            f"sectors:{period}",
            "sector",
            "/v1/sectors",
            {"period": period},
            None,
        )
        return {
            "period": period,
            "sectors": payload.get("sectors", []),
            "data_source": self.source,
            "cache_status": result.cache_status,
        }

    def screen(self, filters: dict, db=None) -> dict:
        with ThreadPoolExecutor(max_workers=3) as pool:
            f_freshness = pool.submit(self.get_freshness)
            f_screener = pool.submit(
                self._cached_payload,
                "screener",
                "quote",
                "/v1/screener",
                {"limit": 500},
                None,
            )
            freshness = f_freshness.result()
            payload, result = f_screener.result()
        matches = payload.get("matches")
        if not isinstance(matches, list):
            raise ProviderUnavailable("pyPSX screener response is missing its matches.")
        return {
            "matches": [item for item in matches if isinstance(item, dict)],
            "total": payload.get("total", 0),
            "data_source": self.source,
            "freshness_status": freshness.get("freshness_status"),
            "cache_status": result.cache_status,
        }

    def market_overview(self) -> dict:
        payload, result = self._cached_payload(
            "market-overview",
            "quote",
            "/v1/market/overview",
            None,
            None,
        )
        summary = payload.get("summary", {}) if isinstance(payload.get("summary"), dict) else {}
        board = payload.get("board", {}) if isinstance(payload.get("board"), dict) else {}
        indices = board.get("indices", []) if isinstance(board.get("indices"), list) else []
        index = next((item for item in indices if isinstance(item, dict) and item.get("index_id") == "KSE100"), None)
        totals = summary.get("totals", {}) if isinstance(summary.get("totals"), dict) else {}
        breadth = board.get("breadth", {}) if isinstance(board.get("breadth"), dict) else {}
        return {
            "index": {
                "name": "KSE-100 Index",
                "value": _number(index.get("value")) if isinstance(index, dict) else None,
                "change": _number(index.get("change")) if isinstance(index, dict) else None,
                "change_pct": _number(index.get("change_pct")) if isinstance(index, dict) else None,
            },
            "market_volume": _integer(totals.get("volume")),
            "market_value": _number(breadth.get("value")),
            "traded_symbols": _integer(totals.get("traded")),
            "advances": _integer(totals.get("advancing")),
            "declines": _integer(totals.get("declining")),
            "data_source": self.source,
            "freshness_status": self._freshness_status(payload.get("status"), result.cache_status),
            "cache_status": result.cache_status,
        }

    def batch_quotes(self, symbols: list | None = None) -> dict:
        params = {"symbols": ",".join(symbols)} if symbols else None
        payload, result = self._cached_payload(
            "batch-quotes",
            "quote",
            "/v1/quotes",
            params,
            None,
        )
        quotes = payload.get("quotes", []) if isinstance(payload.get("quotes"), list) else []
        return {
            "quotes": [q for q in quotes if isinstance(q, dict)],
            "data_source": self.source,
            "cache_status": result.cache_status,
        }

    def news(self, symbol: str | None = None) -> dict:
        params = {"symbol": symbol} if symbol else None
        payload, result = self._cached_payload(
            f"news:{symbol or 'all'}",
            "quote",
            "/v1/news",
            params,
            None,
        )
        articles = payload.get("articles", []) if isinstance(payload.get("articles"), list) else []
        return {
            "articles": [a for a in articles if isinstance(a, dict)],
            "data_source": self.source,
            "cache_status": result.cache_status,
        }
