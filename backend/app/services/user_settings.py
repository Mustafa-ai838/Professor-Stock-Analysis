"""Versioned, non-destructive persistence helpers for user settings and schema evolution."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import inspect, text
from sqlalchemy.orm import Session

from ..database.base import utc_now
from ..models import ScreenerSetting, UserPreference
from .config import market_data_config

CURRENT_SETTINGS_VERSION = 2

DEFAULT_APP_SETTINGS: dict[str, Any] = {
    "settingsVersion": CURRENT_SETTINGS_VERSION,
    "openChartWith": "kse100",
    "lastViewedSymbol": market_data_config.default_chart_symbol,
    "lastSector": "Any Sector",
}

DEFAULT_SECTOR_RETURNS_SETTINGS: dict[str, Any] = {
    "settingsVersion": CURRENT_SETTINGS_VERSION,
    "kingsOnly": True,
    "topN": "all",
}


def safe_json_loads(raw: str | None, fallback: Any) -> Any:
    if not raw or not isinstance(raw, str):
        return fallback
    try:
        parsed = json.loads(raw)
        if type(parsed) is type(fallback) or isinstance(fallback, dict) and isinstance(parsed, dict) or isinstance(fallback, list) and isinstance(parsed, list):
            return parsed
    except Exception:
        pass
    return fallback


def migrate_fill_missing(saved: dict[str, Any] | None, defaults: dict[str, Any]) -> dict[str, Any]:
    """Preserve every saved key/value while adding only missing keys from defaults."""
    result: dict[str, Any] = dict(saved) if isinstance(saved, dict) else {}
    for key, default_val in defaults.items():
        if key not in result or result[key] is None:
            result[key] = dict(default_val) if isinstance(default_val, dict) else (list(default_val) if isinstance(default_val, list) else default_val)
        elif isinstance(result[key], dict) and isinstance(default_val, dict):
            result[key] = migrate_fill_missing(result[key], default_val)
    result["settingsVersion"] = max(int(result.get("settingsVersion") or 1), CURRENT_SETTINGS_VERSION)
    return result


def normalize_symbol_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            clean = item.strip().upper()
            if clean and clean not in seen:
                seen.add(clean)
                out.append(clean)
    return out


def normalize_string_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if isinstance(item, str):
            clean = item.strip()
            if clean and clean not in seen:
                seen.add(clean)
                out.append(clean)
    return out


def get_or_create_preference(db: Session, user_id: int) -> UserPreference:
    from sqlalchemy import select

    pref = db.scalar(select(UserPreference).where(UserPreference.user_id == user_id))
    if pref is None:
        pref = UserPreference(
            user_id=user_id,
            currency="PKR",
            email_alerts=False,
            chart_settings="{}",
            favorite_sectors_json="[]",
            favorite_stocks_json="[]",
            sector_returns_json=json.dumps(DEFAULT_SECTOR_RETURNS_SETTINGS),
            app_settings_json=json.dumps({
                **DEFAULT_APP_SETTINGS,
                "lastViewedSymbol": market_data_config.default_chart_symbol,
            }),
            screener_results_json=None,
            settings_version=CURRENT_SETTINGS_VERSION,
            watchlist_seeded=False,
            updated_at=utc_now(),
        )
        db.add(pref)
        db.flush()
    return pref


def get_or_create_screener_setting(db: Session, user_id: int) -> ScreenerSetting:
    from sqlalchemy import select

    record = db.scalar(select(ScreenerSetting).where(ScreenerSetting.user_id == user_id))
    if record is None:
        record = ScreenerSetting(
            user_id=user_id,
            settings_json=json.dumps({"settingsVersion": CURRENT_SETTINGS_VERSION}),
            updated_at=utc_now(),
        )
        db.add(record)
        db.flush()
    return record


def build_migrated_preference_payload(pref: UserPreference, db_favorite_stocks: list[str] | None = None) -> dict[str, Any]:
    """Assemble full version-migrated preference payload without overwriting existing saved data."""
    chart_dict = safe_json_loads(pref.chart_settings, {})
    raw_fav_col = getattr(pref, "favorite_sectors_json", "[]")
    fav_sectors_col = normalize_string_list(safe_json_loads(raw_fav_col, []))
    fav_sectors_chart = (
        normalize_string_list(chart_dict.get("favoriteSectors"))
        if isinstance(chart_dict, dict) and not fav_sectors_col and (not raw_fav_col or raw_fav_col.strip() == "[]")
        else []
    )
    merged_sectors = normalize_string_list([*fav_sectors_col, *fav_sectors_chart])

    fav_stocks_col = normalize_symbol_list(safe_json_loads(getattr(pref, "favorite_stocks_json", "[]"), []))
    merged_stocks = normalize_symbol_list([*fav_stocks_col, *(db_favorite_stocks or [])])

    raw_sr = safe_json_loads(getattr(pref, "sector_returns_json", "{}"), {})
    sector_returns = migrate_fill_missing(raw_sr, DEFAULT_SECTOR_RETURNS_SETTINGS)
    if sector_returns.get("topN") not in {"3", "5", "all"}:
        sector_returns["topN"] = "all"

    raw_app = safe_json_loads(getattr(pref, "app_settings_json", "{}"), {})
    app_defaults = {
        **DEFAULT_APP_SETTINGS,
        "lastViewedSymbol": market_data_config.default_chart_symbol,
    }
    if isinstance(chart_dict, dict) and isinstance(chart_dict.get("lastSector"), str):
        raw_app.setdefault("lastSector", chart_dict["lastSector"])
    app_settings = migrate_fill_missing(raw_app, app_defaults)

    # Keep chart_settings non-destructively hydrated without mixing favoriteSectors
    if isinstance(chart_dict, dict):
        chart_dict["settingsVersion"] = max(int(chart_dict.get("settingsVersion") or 1), CURRENT_SETTINGS_VERSION)

    return {
        "settings_version": max(int(getattr(pref, "settings_version", 2) or 2), CURRENT_SETTINGS_VERSION),
        "currency": pref.currency or "PKR",
        "email_alerts": bool(pref.email_alerts),
        "chart_settings": json.dumps(chart_dict) if isinstance(chart_dict, dict) else (pref.chart_settings or "{}"),
        "favorite_sectors": merged_sectors,
        "favorite_stocks": merged_stocks,
        "sector_returns_settings": sector_returns,
        "app_settings": app_settings,
        "screener_results": safe_json_loads(getattr(pref, "screener_results_json", None), None),
        "watchlist_seeded": bool(getattr(pref, "watchlist_seeded", False)),
        "updated_at": pref.updated_at.isoformat() if getattr(pref, "updated_at", None) else None,
    }


def ensure_schema_columns(db: Session) -> None:
    """Safely add missing columns/constraints across SQLite and PostgreSQL without resetting data."""
    bind = db.get_bind()
    if bind is None:
        return
    dialect = bind.dialect.name
    inspector = inspect(bind)

    def has_table(table_name: str) -> bool:
        return inspector.has_table(table_name)

    def cols_of(table_name: str) -> set[str]:
        if not has_table(table_name):
            return set()
        return {c["name"] for c in inspector.get_columns(table_name)}

    def add_col(table_name: str, col_sql: str) -> None:
        db.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {col_sql}"))

    def col_is_text(table_name: str, col_name: str) -> bool:
        for col in inspector.get_columns(table_name):
            if col["name"] == col_name:
                return "text" in str(col.get("type") or "").lower()
        return True

    bool_false = "FALSE" if dialect == "postgresql" else "0"
    ts_col_sql = "updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP" if dialect == "postgresql" else "updated_at TIMESTAMP NULL"

    wl_cols = cols_of("watchlist_stocks")
    if wl_cols and "is_favorite" not in wl_cols:
        add_col("watchlist_stocks", f"is_favorite BOOLEAN NOT NULL DEFAULT {bool_false}")

    pref_cols = cols_of("user_preferences")
    if pref_cols:
        if "favorite_sectors_json" not in pref_cols:
            add_col("user_preferences", "favorite_sectors_json TEXT NOT NULL DEFAULT '[]'")
        if "favorite_stocks_json" not in pref_cols:
            add_col("user_preferences", "favorite_stocks_json TEXT NOT NULL DEFAULT '[]'")
        if "sector_returns_json" not in pref_cols:
            add_col("user_preferences", "sector_returns_json TEXT NOT NULL DEFAULT '{\"kingsOnly\": true, \"topN\": \"all\"}'")
        if "app_settings_json" not in pref_cols:
            add_col("user_preferences", "app_settings_json TEXT NOT NULL DEFAULT '{\"settingsVersion\": 2, \"openChartWith\": \"kse100\", \"lastViewedSymbol\": \"KSE100\", \"lastSector\": \"Any Sector\"}'")
        if "screener_results_json" not in pref_cols:
            add_col("user_preferences", "screener_results_json TEXT NULL")
        if "settings_version" not in pref_cols:
            add_col("user_preferences", "settings_version INTEGER NOT NULL DEFAULT 2")
        if "watchlist_seeded" not in pref_cols:
            add_col("user_preferences", f"watchlist_seeded BOOLEAN NOT NULL DEFAULT {bool_false}")
        if "updated_at" not in pref_cols:
            add_col("user_preferences", ts_col_sql)
        if dialect == "postgresql" and not col_is_text("user_preferences", "chart_settings"):
            db.execute(text("ALTER TABLE user_preferences ALTER COLUMN chart_settings TYPE TEXT"))

    scr_cols = cols_of("screener_settings")
    if scr_cols:
        if "updated_at" not in scr_cols:
            add_col("screener_settings", ts_col_sql)
        if dialect == "postgresql" and not col_is_text("screener_settings", "settings_json"):
            db.execute(text("ALTER TABLE screener_settings ALTER COLUMN settings_json TYPE TEXT"))

    hp_cols = cols_of("historical_prices")
    if hp_cols:
        if "flag" not in hp_cols:
            add_col("historical_prices", "flag INTEGER NOT NULL DEFAULT 0")
        if "source" not in hp_cols:
            add_col("historical_prices", "source VARCHAR(32) NULL" if dialect == "postgresql" else "source TEXT NULL")

    db.commit()
