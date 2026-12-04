"""Idempotent SQLite -> PostgreSQL migration for Professor Stock Analysis.

Safely copies permanent user and catalog data from a local SQLite database
(`backend/professor_stocks.db`) into PostgreSQL (or another target DB) without
dropping tables or duplicating rows on repeated runs. Connection strings and
credentials are never printed or logged.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sqlite3
import ssl
import sys
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session, sessionmaker

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.database.base import Base  # noqa: E402
from app.models import (  # noqa: E402
    DividendRecord,
    HistoricalPrice,
    IntradayTick,
    PortfolioHolding,
    PriceAlert,
    ScreenerSetting,
    Sector,
    Stock,
    StockNote,
    User,
    UserPreference,
    WatchlistGroup,
    WatchlistGroupItem,
    WatchlistStock,
)
from app.models.chart_drawing import ChartDrawingDocument  # noqa: E402
from app.services.user_settings import (  # noqa: E402
    CURRENT_SETTINGS_VERSION,
    ensure_schema_columns,
    normalize_string_list,
    normalize_symbol_list,
    safe_json_loads,
)

SEQUENCE_TABLES = [
    "sectors",
    "stocks",
    "dividend_records",
    "users",
    "watchlist_stocks",
    "watchlist_groups",
    "watchlist_group_items",
    "price_alerts",
    "stock_notes",
    "portfolio_holdings",
    "user_preferences",
    "screener_settings",
    "chart_drawing_documents",
    "historical_prices",
    "intraday_ticks",
]


def redact_url(raw_url: str) -> str:
    parsed = urlparse(raw_url.strip().strip('"').strip("'"))
    host = parsed.hostname or "unknown-host"
    db_name = (parsed.path or "/").lstrip("/") or "default"
    return f"{parsed.scheme}://***@{host}/{db_name}"


def normalize_target_url(raw_url: str) -> tuple[str, dict[str, Any]]:
    url = raw_url.strip()
    if url.lower().startswith("psql "):
        url = url[5:].strip()
    if len(url) >= 2 and url[0] == url[-1] and url[0] in {"'", '"'}:
        url = url[1:-1].strip()
    if url.startswith("sqlite"):
        return url, {"check_same_thread": False}
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)

    parsed = urlparse(url)
    scheme = parsed.scheme
    connect_args: dict[str, Any] = {}
    if scheme == "postgresql":
        has_psycopg2 = importlib.util.find_spec("psycopg2") is not None
        scheme = "postgresql+psycopg2" if has_psycopg2 else "postgresql+pg8000"
    elif scheme.startswith("postgresql+"):
        driver = scheme.split("+", 1)[1]
        if importlib.util.find_spec(driver) is None and importlib.util.find_spec("pg8000") is not None:
            scheme = "postgresql+pg8000"

    if scheme.endswith("+pg8000"):
        query_items = dict(parse_qsl(parsed.query, keep_blank_values=True))
        sslmode = (query_items.pop("sslmode", "") or "").lower()
        for unsupported in (
            "pgbouncer",
            "supa",
            "channel_binding",
            "connect_timeout",
            "schema",
            "application_name",
            "target_session_attrs",
            "gssencmode",
            "requiressl",
            "options",
        ):
            query_items.pop(unsupported, None)
        host_lower = (parsed.hostname or "").lower()
        needs_ssl = sslmode in {"require", "verify-ca", "verify-full"} or any(
            marker in host_lower for marker in ("supabase", "neon", "pooler", "vercel", "aws.")
        )
        if needs_ssl:
            ctx = ssl.create_default_context()
            if sslmode == "require" or "pooler.supabase.com" in host_lower:
                ctx.check_hostname = True
            connect_args["ssl_context"] = ctx
        connect_args["timeout"] = 15
        parsed = parsed._replace(scheme=scheme, query=urlencode(query_items))
        return urlunparse(parsed), connect_args

    return urlunparse(parsed._replace(scheme=scheme)), connect_args


def _merge_json_dicts(target_raw: str | None, source_raw: str | None) -> str:
    target_dict = safe_json_loads(target_raw, {})
    source_dict = safe_json_loads(source_raw, {})
    merged = {**source_dict, **target_dict}
    if "savedStrategies" in source_dict or "savedStrategies" in target_dict:
        by_name: dict[str, dict[str, Any]] = {}
        for item in source_dict.get("savedStrategies") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                by_name[item["name"].strip().lower()] = item
        for item in target_dict.get("savedStrategies") or []:
            if isinstance(item, dict) and isinstance(item.get("name"), str):
                by_name[item["name"].strip().lower()] = item
        merged["savedStrategies"] = list(by_name.values())
    if merged:
        merged["settingsVersion"] = max(int(merged.get("settingsVersion") or 1), CURRENT_SETTINGS_VERSION)
    return json.dumps(merged)


def _sqlite_rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    cur = conn.execute(f'SELECT name FROM sqlite_master WHERE type="table" AND name=?', (table,))
    if cur.fetchone() is None:
        return []
    conn.row_factory = sqlite3.Row
    return [dict(row) for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY id ASC').fetchall()]


def _parse_dt(value: Any):
    from datetime import datetime

    if value is None or isinstance(value, datetime):
        return value
    if isinstance(value, str):
        clean = value.strip()
        if clean.endswith("Z"):
            clean = clean[:-1] + "+00:00"
        return datetime.fromisoformat(clean).replace(tzinfo=None)
    return None


def migrate_sqlite_to_target(
    sqlite_path: Path,
    target_url: str,
    *,
    include_history: bool = False,
) -> dict[str, dict[str, int]]:
    if not sqlite_path.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {sqlite_path}")

    resolved_url, connect_args = normalize_target_url(target_url)
    target_engine = create_engine(resolved_url, connect_args=connect_args, pool_pre_ping=True)
    Base.metadata.create_all(bind=target_engine, checkfirst=True)
    TargetSession = sessionmaker(bind=target_engine, autoflush=False, autocommit=False)

    src = sqlite3.connect(sqlite_path)
    src.row_factory = sqlite3.Row
    stats: dict[str, dict[str, int]] = {}

    def bump(table: str, key: str, count: int = 1) -> None:
        bucket = stats.setdefault(table, {"inserted": 0, "merged": 0, "skipped": 0})
        bucket[key] += count

    try:
        with TargetSession() as db:
            ensure_schema_columns(db)

            # 1. Sectors (preserve natural unique key: name)
            sector_id_map: dict[int, int] = {}
            for row in _sqlite_rows(src, "sectors"):
                existing = db.scalar(select(Sector).where(Sector.name == row["name"]))
                if existing is None:
                    existing = Sector(name=row["name"])
                    db.add(existing)
                    db.flush()
                    bump("sectors", "inserted")
                else:
                    bump("sectors", "skipped")
                sector_id_map[int(row["id"])] = int(existing.id)

            # 2. Stocks (unique key: symbol)
            stock_id_map: dict[int, int] = {}
            for row in _sqlite_rows(src, "stocks"):
                sym = str(row["symbol"]).strip().upper()
                existing = db.scalar(select(Stock).where(Stock.symbol == sym))
                mapped_sector_id = sector_id_map.get(int(row["sector_id"]))
                if existing is None:
                    if mapped_sector_id is None:
                        continue
                    existing = Stock(
                        symbol=sym,
                        name=row["name"],
                        sector_id=mapped_sector_id,
                        price=float(row["price"]),
                        change_pct=float(row["change_pct"]),
                        volume=int(row["volume"] or 0),
                        market_cap=float(row["market_cap"] or 0),
                        dividend_yield=float(row["dividend_yield"] or 0),
                        updated_at=_parse_dt(row.get("updated_at")),
                    )
                    db.add(existing)
                    db.flush()
                    bump("stocks", "inserted")
                else:
                    bump("stocks", "skipped")
                stock_id_map[int(row["id"])] = int(existing.id)

            # 3. Dividend records (natural key: stock_id, ex_date, amount)
            for row in _sqlite_rows(src, "dividend_records"):
                mapped_stock_id = stock_id_map.get(int(row["stock_id"]))
                if mapped_stock_id is None:
                    continue
                ex_dt = _parse_dt(row["ex_date"])
                amount = float(row["amount"])
                existing = db.scalar(
                    select(DividendRecord).where(
                        DividendRecord.stock_id == mapped_stock_id,
                        DividendRecord.ex_date == ex_dt,
                        DividendRecord.amount == amount,
                    )
                )
                if existing is None:
                    db.add(
                        DividendRecord(
                            stock_id=mapped_stock_id,
                            ex_date=ex_dt,
                            amount=amount,
                            currency=row.get("currency") or "PKR",
                        )
                    )
                    bump("dividend_records", "inserted")
                else:
                    bump("dividend_records", "skipped")

            # 4. Users (natural key: email; preserve id=1 guest@demo.invalid when target DB matches)
            user_id_map: dict[int, int] = {}
            for row in _sqlite_rows(src, "users"):
                email = str(row["email"]).strip().lower()
                existing = db.scalar(select(User).where(User.email == email))
                if existing is None:
                    if int(row["id"]) == 1:
                        id1 = db.get(User, 1)
                        if id1 is not None:
                            id1.email = email
                            id1.password_hash = row["password_hash"]
                            existing = id1
                            bump("users", "merged")
                    if existing is None:
                        existing = User(
                            email=email,
                            password_hash=row["password_hash"],
                            created_at=_parse_dt(row.get("created_at")),
                        )
                        db.add(existing)
                        db.flush()
                        bump("users", "inserted")
                else:
                    bump("users", "skipped")
                user_id_map[int(row["id"])] = int(existing.id)

            # 5. User preferences (unique key: user_id)
            for row in _sqlite_rows(src, "user_preferences"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                existing = db.scalar(select(UserPreference).where(UserPreference.user_id == mapped_uid))
                if existing is None:
                    db.add(
                        UserPreference(
                            user_id=mapped_uid,
                            currency=row.get("currency") or "PKR",
                            email_alerts=bool(row.get("email_alerts")),
                            chart_settings=row.get("chart_settings") or "{}",
                            favorite_sectors_json=row.get("favorite_sectors_json") or "[]",
                            favorite_stocks_json=row.get("favorite_stocks_json") or "[]",
                            sector_returns_json=row.get("sector_returns_json") or '{"kingsOnly": true, "topN": "all"}',
                            app_settings_json=row.get("app_settings_json") or '{"settingsVersion": 2, "openChartWith": "kse100", "lastViewedSymbol": "KSE100", "lastSector": "Any Sector"}',
                            settings_version=max(int(row.get("settings_version") or 2), CURRENT_SETTINGS_VERSION),
                            watchlist_seeded=bool(row.get("watchlist_seeded")),
                            updated_at=_parse_dt(row.get("updated_at")),
                        )
                    )
                    bump("user_preferences", "inserted")
                else:
                    merged_sectors = normalize_string_list([
                        *safe_json_loads(row.get("favorite_sectors_json"), []),
                        *safe_json_loads(existing.favorite_sectors_json, []),
                    ])
                    merged_stocks = normalize_symbol_list([
                        *safe_json_loads(row.get("favorite_stocks_json"), []),
                        *safe_json_loads(existing.favorite_stocks_json, []),
                    ])
                    new_chart = _merge_json_dicts(existing.chart_settings, row.get("chart_settings"))
                    new_sr = _merge_json_dicts(existing.sector_returns_json, row.get("sector_returns_json"))
                    new_app = _merge_json_dicts(existing.app_settings_json, row.get("app_settings_json"))
                    new_sec_json = json.dumps(merged_sectors)
                    new_stk_json = json.dumps(merged_stocks)
                    new_seeded = bool(existing.watchlist_seeded) or bool(row.get("watchlist_seeded"))
                    changed = (
                        existing.favorite_sectors_json != new_sec_json
                        or existing.favorite_stocks_json != new_stk_json
                        or existing.chart_settings != new_chart
                        or existing.sector_returns_json != new_sr
                        or existing.app_settings_json != new_app
                        or bool(existing.watchlist_seeded) != new_seeded
                    )
                    if changed:
                        existing.favorite_sectors_json = new_sec_json
                        existing.favorite_stocks_json = new_stk_json
                        existing.chart_settings = new_chart
                        existing.sector_returns_json = new_sr
                        existing.app_settings_json = new_app
                        existing.watchlist_seeded = new_seeded
                        bump("user_preferences", "merged")
                    else:
                        bump("user_preferences", "skipped")

            # 6. Screener settings (unique key: user_id)
            for row in _sqlite_rows(src, "screener_settings"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                existing = db.scalar(select(ScreenerSetting).where(ScreenerSetting.user_id == mapped_uid))
                if existing is None:
                    db.add(
                        ScreenerSetting(
                            user_id=mapped_uid,
                            settings_json=row.get("settings_json") or "{}",
                            updated_at=_parse_dt(row.get("updated_at")),
                        )
                    )
                    bump("screener_settings", "inserted")
                else:
                    merged_scr = _merge_json_dicts(existing.settings_json, row.get("settings_json"))
                    if existing.settings_json != merged_scr:
                        existing.settings_json = merged_scr
                        bump("screener_settings", "merged")
                    else:
                        bump("screener_settings", "skipped")

            # 7. Watchlist stocks (unique key: user_id, stock_id)
            for row in _sqlite_rows(src, "watchlist_stocks"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                mapped_sid = stock_id_map.get(int(row["stock_id"]))
                if mapped_uid is None or mapped_sid is None:
                    continue
                existing = db.scalar(
                    select(WatchlistStock).where(
                        WatchlistStock.user_id == mapped_uid,
                        WatchlistStock.stock_id == mapped_sid,
                    )
                )
                src_fav = bool(row.get("is_favorite"))
                if existing is None:
                    db.add(
                        WatchlistStock(
                            user_id=mapped_uid,
                            stock_id=mapped_sid,
                            is_favorite=src_fav,
                            added_at=_parse_dt(row.get("added_at")),
                        )
                    )
                    bump("watchlist_stocks", "inserted")
                elif src_fav and not existing.is_favorite:
                    existing.is_favorite = True
                    bump("watchlist_stocks", "merged")
                else:
                    bump("watchlist_stocks", "skipped")

            # 8. Watchlist groups (unique key: user_id, name)
            group_id_map: dict[int, int] = {}
            for row in _sqlite_rows(src, "watchlist_groups"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                existing = db.scalar(
                    select(WatchlistGroup).where(
                        WatchlistGroup.user_id == mapped_uid,
                        WatchlistGroup.name == row["name"],
                    )
                )
                if existing is None:
                    existing = WatchlistGroup(
                        user_id=mapped_uid,
                        name=row["name"],
                        sort_order=int(row.get("sort_order") or 0),
                        created_at=_parse_dt(row.get("created_at")),
                    )
                    db.add(existing)
                    db.flush()
                    bump("watchlist_groups", "inserted")
                else:
                    bump("watchlist_groups", "skipped")
                group_id_map[int(row["id"])] = int(existing.id)

            # 9. Watchlist group items (unique key: group_id, symbol)
            for row in _sqlite_rows(src, "watchlist_group_items"):
                mapped_gid = group_id_map.get(int(row["group_id"]))
                if mapped_gid is None:
                    continue
                sym = str(row["symbol"]).strip().upper()
                existing = db.scalar(
                    select(WatchlistGroupItem).where(
                        WatchlistGroupItem.group_id == mapped_gid,
                        WatchlistGroupItem.symbol == sym,
                    )
                )
                if existing is None:
                    db.add(
                        WatchlistGroupItem(
                            group_id=mapped_gid,
                            symbol=sym,
                            added_at=_parse_dt(row.get("added_at")),
                        )
                    )
                    bump("watchlist_group_items", "inserted")
                else:
                    bump("watchlist_group_items", "skipped")

            # 10. Price alerts
            for row in _sqlite_rows(src, "price_alerts"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                sym = str(row["symbol"]).strip().upper()
                cond = row["condition"]
                target_price = float(row["target_price"])
                note = row.get("note")
                existing = db.scalar(
                    select(PriceAlert).where(
                        PriceAlert.user_id == mapped_uid,
                        PriceAlert.symbol == sym,
                        PriceAlert.condition == cond,
                        PriceAlert.target_price == target_price,
                        PriceAlert.note == note,
                    )
                )
                if existing is None:
                    db.add(
                        PriceAlert(
                            user_id=mapped_uid,
                            symbol=sym,
                            condition=cond,
                            target_price=target_price,
                            note=note,
                            is_active=bool(row.get("is_active")),
                            created_at=_parse_dt(row.get("created_at")),
                        )
                    )
                    bump("price_alerts", "inserted")
                else:
                    bump("price_alerts", "skipped")

            # 11. Portfolio holdings (unique key: user_id, stock_id)
            for row in _sqlite_rows(src, "portfolio_holdings"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                mapped_sid = stock_id_map.get(int(row["stock_id"]))
                if mapped_uid is None or mapped_sid is None:
                    continue
                existing = db.scalar(
                    select(PortfolioHolding).where(
                        PortfolioHolding.user_id == mapped_uid,
                        PortfolioHolding.stock_id == mapped_sid,
                    )
                )
                if existing is None:
                    db.add(
                        PortfolioHolding(
                            user_id=mapped_uid,
                            stock_id=mapped_sid,
                            shares=float(row["shares"]),
                            average_cost=float(row["average_cost"]),
                        )
                    )
                    bump("portfolio_holdings", "inserted")
                else:
                    bump("portfolio_holdings", "skipped")

            # 12. Stock notes (unique key: user_id, symbol)
            for row in _sqlite_rows(src, "stock_notes"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                sym = str(row["symbol"]).strip().upper()
                existing = db.scalar(
                    select(StockNote).where(StockNote.user_id == mapped_uid, StockNote.symbol == sym)
                )
                if existing is None:
                    db.add(
                        StockNote(
                            user_id=mapped_uid,
                            symbol=sym,
                            text=row.get("text") or "",
                            updated_at=_parse_dt(row.get("updated_at")),
                        )
                    )
                    bump("stock_notes", "inserted")
                else:
                    bump("stock_notes", "skipped")

            # 13. Chart drawing documents (unique key: user_id, symbol)
            for row in _sqlite_rows(src, "chart_drawing_documents"):
                mapped_uid = user_id_map.get(int(row["user_id"]))
                if mapped_uid is None:
                    continue
                sym = str(row["symbol"]).strip().upper()
                existing = db.scalar(
                    select(ChartDrawingDocument).where(
                        ChartDrawingDocument.user_id == mapped_uid,
                        ChartDrawingDocument.symbol == sym,
                    )
                )
                if existing is None:
                    db.add(
                        ChartDrawingDocument(
                            user_id=mapped_uid,
                            symbol=sym,
                            document_json=row.get("document_json") or '{"drawings":[],"hidden":false}',
                            updated_at=_parse_dt(row.get("updated_at")),
                        )
                    )
                    bump("chart_drawing_documents", "inserted")
                else:
                    bump("chart_drawing_documents", "skipped")

            # 14. Optional historical candles / intraday ticks
            if include_history:
                for row in _sqlite_rows(src, "historical_prices"):
                    mapped_sid = stock_id_map.get(int(row["stock_id"]))
                    if mapped_sid is None:
                        continue
                    ts = _parse_dt(row["timestamp"])
                    exists = db.scalar(
                        select(HistoricalPrice.id).where(
                            HistoricalPrice.stock_id == mapped_sid,
                            HistoricalPrice.timestamp == ts,
                        )
                    )
                    if exists is None:
                        db.add(
                            HistoricalPrice(
                                stock_id=mapped_sid,
                                timestamp=ts,
                                open=float(row["open"]),
                                high=float(row["high"]),
                                low=float(row["low"]),
                                close=float(row["close"]),
                                volume=int(row["volume"] or 0),
                            )
                        )
                        bump("historical_prices", "inserted")
                    else:
                        bump("historical_prices", "skipped")

                for row in _sqlite_rows(src, "intraday_ticks"):
                    sym = str(row["symbol"]).strip().upper()
                    rec = _parse_dt(row["recorded_at"])
                    exists = db.scalar(
                        select(IntradayTick.id).where(
                            IntradayTick.symbol == sym,
                            IntradayTick.recorded_at == rec,
                        )
                    )
                    if exists is None:
                        db.add(
                            IntradayTick(
                                symbol=sym,
                                price=float(row["price"]),
                                volume=int(row["volume"] or 0),
                                recorded_at=rec,
                            )
                        )
                        bump("intraday_ticks", "inserted")
                    else:
                        bump("intraday_ticks", "skipped")

            db.commit()

            if target_engine.dialect.name == "postgresql":
                for tbl in SEQUENCE_TABLES:
                    db.execute(
                        text(
                            f"SELECT setval(pg_get_serial_sequence('{tbl}', 'id'), "
                            f"COALESCE((SELECT MAX(id) FROM {tbl}), 1), "
                            f"(SELECT COUNT(*) > 0 FROM {tbl}))"
                        )
                    )
                db.commit()

        return stats
    finally:
        src.close()
        target_engine.dispose()


def main() -> int:
    from dotenv import load_dotenv

    repo_root = BACKEND_DIR.parent
    for env_file in (repo_root / ".env.local", BACKEND_DIR / ".env.local"):
        if env_file.is_file():
            load_dotenv(env_file, override=True)

    parser = argparse.ArgumentParser(description="Safely migrate local SQLite data to PostgreSQL without duplicates.")
    parser.add_argument(
        "--sqlite-path",
        default=str(BACKEND_DIR / "professor_stocks.db"),
        help="Path to source SQLite DB (default: backend/professor_stocks.db)",
    )
    parser.add_argument(
        "--target-url",
        default="",
        help="Target database URL (defaults to DATABASE_URL / NEON_DATABASE_URL / POSTGRES_URL env var).",
    )
    parser.add_argument(
        "--include-history",
        action="store_true",
        help="Also migrate historical_prices and intraday_ticks tables.",
    )
    args = parser.parse_args()

    target_url = (
        args.target_url
        or os.getenv("DATABASE_URL")
        or os.getenv("POSTGRES_URL")
        or os.getenv("DATABASE_URL_UNPOOLED")
        or os.getenv("NEON_DATABASE_URL")
        or os.getenv("SUPABASE_DB_URL")
        or ""
    ).strip()
    if not target_url or target_url.lower().startswith("sqlite"):
        print(
            "ERROR: No PostgreSQL target URL found. Paste DATABASE_URL=postgresql://... into .env.local (without printing it) or pass --target-url.",
            file=sys.stderr,
        )
        return 1

    print(f"Source SQLite: {args.sqlite_path}")
    print(f"Target DB: {redact_url(target_url)}")
    stats = migrate_sqlite_to_target(
        Path(args.sqlite_path),
        target_url,
        include_history=bool(args.include_history),
    )
    print(json.dumps(stats, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
