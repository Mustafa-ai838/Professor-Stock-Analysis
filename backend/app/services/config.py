import os
from dataclasses import dataclass
from datetime import datetime, time as dt_time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _positive_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as error:
        raise RuntimeError(f"{name} must be a positive integer.") from error
    if value < 1:
        raise RuntimeError(f"{name} must be a positive integer.")
    return value


def _nonnegative_int(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError as error:
        raise RuntimeError(f"{name} must be a non-negative integer.") from error
    if value < 0:
        raise RuntimeError(f"{name} must be a non-negative integer.")
    return value


def _positive_float(name: str, default: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError as error:
        raise RuntimeError(f"{name} must be a positive number.") from error
    if value <= 0:
        raise RuntimeError(f"{name} must be a positive number.")
    return value


def _parse_hhmm(name: str, default: str) -> str:
    raw = os.getenv(name, default).strip()
    parts = raw.split(":")
    if len(parts) != 2:
        raise RuntimeError(f"{name} must be formatted as HH:MM.")
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError as error:
        raise RuntimeError(f"{name} must be formatted as HH:MM.") from error
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise RuntimeError(f"{name} must be a valid 24-hour time.")
    return f"{hour:02d}:{minute:02d}"


def _parse_trading_days(name: str, default: str) -> tuple[int, ...]:
    raw = os.getenv(name, default).strip()
    if not raw:
        return (0, 1, 2, 3, 4)
    days: list[int] = []
    for part in raw.split(","):
        token = part.strip()
        if not token:
            continue
        try:
            day = int(token)
        except ValueError as error:
            raise RuntimeError(f"{name} must be comma-separated weekday integers (0-6).") from error
        if not (0 <= day <= 6):
            raise RuntimeError(f"{name} weekday integers must be between 0 and 6.")
        if day not in days:
            days.append(day)
    return tuple(days) or (0, 1, 2, 3, 4)


@dataclass(frozen=True)
class MarketDataConfig:
    frontend_poll_interval: int
    quote_cache_ttl: int
    freshness_cache_ttl: int
    historical_cache_ttl: int
    dividend_cache_ttl: int
    financial_cache_ttl: int
    sector_cache_ttl: int
    api_timeout: float
    max_retries: int
    market_timezone: str = "Asia/Karachi"
    market_open_time: str = "09:30"
    market_close_time: str = "15:30"
    market_trading_days: tuple[int, ...] = (0, 1, 2, 3, 4)
    default_chart_symbol: str = "KSE100"

    @classmethod
    def from_environment(cls) -> "MarketDataConfig":
        tz_name = os.getenv("MARKET_TIMEZONE", "Asia/Karachi").strip() or "Asia/Karachi"
        try:
            ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as error:
            raise RuntimeError(f"Unknown MARKET_TIMEZONE: {tz_name}") from error
        default_sym = os.getenv("DEFAULT_CHART_SYMBOL", "KSE100").strip().upper() or "KSE100"
        return cls(
            frontend_poll_interval=_positive_int("FRONTEND_POLL_INTERVAL", 60),
            quote_cache_ttl=_positive_int("QUOTE_CACHE_TTL", 15),
            freshness_cache_ttl=_positive_int("FRESHNESS_CACHE_TTL", 15),
            historical_cache_ttl=_positive_int("HISTORICAL_CACHE_TTL", 15),
            dividend_cache_ttl=_positive_int("DIVIDEND_CACHE_TTL", 86400),
            financial_cache_ttl=_positive_int("FINANCIAL_CACHE_TTL", 86400),
            sector_cache_ttl=_positive_int("SECTOR_CACHE_TTL", 300),
            api_timeout=_positive_float("API_TIMEOUT", 15),
            max_retries=_nonnegative_int("MAX_RETRIES", 2),
            market_timezone=tz_name,
            market_open_time=_parse_hhmm("MARKET_OPEN_TIME", "09:30"),
            market_close_time=_parse_hhmm("MARKET_CLOSE_TIME", "15:30"),
            market_trading_days=_parse_trading_days("MARKET_TRADING_DAYS", "0,1,2,3,4"),
            default_chart_symbol=default_sym,
        )

    def is_market_open_now(self, now_utc: datetime | None = None) -> bool:
        """Check whether PSX trading hours are active according to configured market hours."""
        current = (now_utc or datetime.now(timezone.utc)).astimezone(ZoneInfo(self.market_timezone))
        if current.weekday() not in self.market_trading_days:
            return False
        oh, om = (int(x) for x in self.market_open_time.split(":"))
        ch, cm = (int(x) for x in self.market_close_time.split(":"))
        open_t = dt_time(oh, om)
        close_t = dt_time(ch, cm)
        now_t = current.time().replace(second=0, microsecond=0)
        return open_t <= now_t <= close_t

    def market_hours_dict(self) -> dict:
        return {
            "timezone": self.market_timezone,
            "open": self.market_open_time,
            "close": self.market_close_time,
            "trading_days": list(self.market_trading_days),
        }

    def ttl_for(self, category: str) -> int:
        values = {
            "quote": self.quote_cache_ttl,
            "freshness": self.freshness_cache_ttl,
            "historical": self.historical_cache_ttl,
            "dividend": self.dividend_cache_ttl,
            "financial": self.financial_cache_ttl,
            "sector": self.sector_cache_ttl,
        }
        try:
            return values[category]
        except KeyError as error:
            raise ValueError(f"Unknown market cache category: {category}") from error


market_data_config = MarketDataConfig.from_environment()
