"""Idempotent historical_prices cleanup, reconciliation, and parity diagnostic tool.

By default runs in read-only dry-run audit mode against the local SQLite database
(`backend/professor_stocks.db`) without touching external .env secrets or Kaggle archival data.
Pass `--apply` to remove duplicate same-date shadows, weekend artifacts, and synthetic
non-trading holiday rows, normalize SQLAlchemy SQLite datetime strings, and catch up missing
closed EOD sessions across all tracked stocks.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_PATH = BACKEND_DIR / "professor_stocks.db"


def _source_rank(source: str | None) -> int:
    return {"PSX_LENS": 5, "psxdata": 4, "backfill": 3, "kaggle": 2}.get(source or "", 1 if source else 0)


def _is_weekend(date_str: str) -> bool:
    return datetime.strptime(date_str[:10], "%Y-%m-%d").date().weekday() >= 5


def audit_sqlite_history(conn: sqlite3.Connection) -> dict:
    """Inspect historical_prices without mutating any records."""
    cur = conn.cursor()
    total_rows = cur.execute("SELECT COUNT(*) FROM historical_prices").fetchone()[0]
    by_source = cur.execute(
        "SELECT COALESCE(source, 'NULL'), COUNT(*), MIN(substr(timestamp,1,10)), MAX(substr(timestamp,1,10)) "
        "FROM historical_prices GROUP BY COALESCE(source, 'NULL')"
    ).fetchall()

    psxdata_dates = {
        row[0]
        for row in cur.execute(
            "SELECT DISTINCT substr(timestamp, 1, 10) FROM historical_prices WHERE source = 'psxdata'"
        ).fetchall()
    }
    min_psxdata_date = min(psxdata_dates) if psxdata_dates else "9999-12-31"

    rows = cur.execute(
        "SELECT id, stock_id, timestamp, open, high, low, close, volume, flag, source "
        "FROM historical_prices ORDER BY stock_id ASC, id ASC"
    ).fetchall()

    grouped: dict[tuple[int, str], list[tuple]] = defaultdict(list)
    weekend_ids: list[int] = []
    weekend_samples: list[tuple] = []
    synthetic_holiday_ids: list[int] = []
    synthetic_holiday_dates: set[str] = set()
    invalid_close_ids: list[int] = []

    for row in rows:
        row_id, stock_id, ts, op, hi, lo, cl, vol, flag, src = row
        dt_str = str(ts)[:10]
        try:
            if _is_weekend(dt_str):
                weekend_ids.append(row_id)
                if len(weekend_samples) < 10:
                    weekend_samples.append((row_id, stock_id, dt_str, cl, src))
                continue
        except ValueError:
            invalid_close_ids.append(row_id)
            continue
        if cl is None or cl <= 0 or (vol is not None and vol < 0):
            invalid_close_ids.append(row_id)
            continue
        if src is None and dt_str >= min_psxdata_date and dt_str not in psxdata_dates:
            synthetic_holiday_ids.append(row_id)
            synthetic_holiday_dates.add(dt_str)
            continue
        grouped[(stock_id, dt_str)].append(row)

    duplicate_delete_ids: list[int] = []
    duplicate_groups = 0
    kaggle_unique_dates = 0
    kaggle_dup_deletes = 0
    mixed_null_vs_psxdata = 0
    normalize_ts_updates: list[tuple[str, int]] = []

    for (_stock_id, dt_str), candidates in grouped.items():
        if len(candidates) > 1:
            duplicate_groups += 1
        # Choose highest priority candidate
        best = max(
            candidates,
            key=lambda r: (
                _source_rank(r[9]),
                1 if (r[8] or 0) == 0 else 0,
                1 if (r[3] is not None and r[3] > 0) else 0,
                1 if len(str(r[2])) == 26 else 0,
                r[0],
            ),
        )
        canonical_ts = f"{dt_str} 00:00:00.000000"
        if str(best[2]) != canonical_ts:
            normalize_ts_updates.append((canonical_ts, best[0]))
        if best[9] == "kaggle":
            kaggle_unique_dates += 1
        has_psxdata = any(r[9] in {"psxdata", "PSX_LENS"} for r in candidates)
        for r in candidates:
            if r[0] == best[0]:
                continue
            duplicate_delete_ids.append(r[0])
            if r[9] == "kaggle":
                kaggle_dup_deletes += 1
            if r[9] is None and has_psxdata:
                mixed_null_vs_psxdata += 1

    return {
        "total_rows": total_rows,
        "by_source": by_source,
        "unique_surviving_sessions": len(grouped),
        "kaggle_unique_sessions": kaggle_unique_dates,
        "duplicate_groups": duplicate_groups,
        "duplicate_delete_ids": duplicate_delete_ids,
        "mixed_null_vs_psxdata_deletes": mixed_null_vs_psxdata,
        "kaggle_duplicate_deletes": kaggle_dup_deletes,
        "weekend_delete_ids": weekend_ids,
        "weekend_samples": weekend_samples,
        "synthetic_holiday_delete_ids": synthetic_holiday_ids,
        "synthetic_holiday_dates_sample": sorted(synthetic_holiday_dates)[:15],
        "invalid_close_ids": invalid_close_ids,
        "normalize_ts_updates": normalize_ts_updates,
    }


def apply_sqlite_cleanup(conn: sqlite3.Connection, audit: dict) -> dict[str, int]:
    """Delete duplicate/weekend/synthetic-holiday rows and standardize canonical ORM timestamps."""
    delete_ids = sorted(
        set(audit["duplicate_delete_ids"])
        | set(audit["weekend_delete_ids"])
        | set(audit["synthetic_holiday_delete_ids"])
        | set(audit["invalid_close_ids"])
    )
    cur = conn.cursor()
    cur.execute("PRAGMA busy_timeout = 10000")

    deleted = 0
    batch_size = 5000
    for start in range(0, len(delete_ids), batch_size):
        chunk = delete_ids[start : start + batch_size]
        placeholders = ",".join("?" for _ in chunk)
        cur.execute(f"DELETE FROM historical_prices WHERE id IN ({placeholders})", chunk)
        deleted += cur.rowcount or 0

    ts_updates = audit["normalize_ts_updates"]
    updated_ts = 0
    for start in range(0, len(ts_updates), batch_size):
        chunk = ts_updates[start : start + batch_size]
        cur.executemany("UPDATE historical_prices SET timestamp = ? WHERE id = ?", chunk)
        updated_ts += len(chunk)

    conn.commit()
    return {"deleted_rows": deleted, "normalized_timestamps": updated_ts}


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit and reconcile Professor Stocks historical_prices SQLite DB.")
    parser.add_argument("--db-path", type=Path, default=DEFAULT_SQLITE_PATH, help="Target SQLite DB file.")
    parser.add_argument("--apply", action="store_true", help="Apply cleanup & catchup edits (default is read-only dry-run).")
    parser.add_argument("--skip-catchup", action="store_true", help="Skip live PSX EOD catchup after cleanup.")
    args = parser.parse_args()

    db_path = args.db_path.resolve()
    if not db_path.is_file():
        print(f"ERROR: Database file not found: {db_path}", file=sys.stderr)
        return 1

    os.environ["DATABASE_URL"] = f"sqlite:///{db_path.as_posix()}"
    if str(BACKEND_DIR) not in sys.path:
        sys.path.insert(0, str(BACKEND_DIR))

    conn = sqlite3.connect(str(db_path))
    try:
        audit = audit_sqlite_history(conn)
        print("=== HISTORICAL_PRICES AUDIT REPORT ===")
        print(f"DB file: {db_path}")
        print(f"Mode: {'APPLY' if args.apply else 'DRY-RUN (no mutations)'}")
        print(f"Total rows: {audit['total_rows']}")
        for src, cnt, mn, mx in audit["by_source"]:
            print(f"  source={src:<10} count={cnt:>8} range={mn}..{mx}")
        print(f"Unique (stock_id, date) sessions preserved: {audit['unique_surviving_sessions']}")
        print(f"  - Unique Kaggle sessions preserved: {audit['kaggle_unique_sessions']}")
        print(f"Duplicate groups: {audit['duplicate_groups']} (rows to delete: {len(audit['duplicate_delete_ids'])})")
        print(f"  - Conflicting NULL vs psxdata/PSX_LENS rows: {audit['mixed_null_vs_psxdata_deletes']}")
        print(f"  - Kaggle duplicate twins (26-char vs 19-char): {audit['kaggle_duplicate_deletes']}")
        print(f"Weekend rows to delete: {len(audit['weekend_delete_ids'])} sample={audit['weekend_samples'][:3]}")
        print(f"Synthetic PSX holiday rows (source IS NULL on 0-trade PSX dates) to delete: {len(audit['synthetic_holiday_delete_ids'])}")
        print(f"  - Sample holiday dates: {audit['synthetic_holiday_dates_sample']}")
        print(f"Invalid close/negative vol rows to delete: {len(audit['invalid_close_ids'])}")
        print(f"Canonical timestamps to normalize to ORM format: {len(audit['normalize_ts_updates'])}")

        if not args.apply:
            return 0

        cleanup_res = apply_sqlite_cleanup(conn, audit)
        print(f"=== CLEANUP APPLIED === deleted={cleanup_res['deleted_rows']} normalized_ts={cleanup_res['normalized_timestamps']}")
    finally:
        conn.close()

    if args.apply and not args.skip_catchup:
        from app.database import SessionLocal
        from app.services.eod_history import run_eod_catchup

        with SessionLocal() as db:
            catchup = run_eod_catchup(
                db,
                include_seed_if_empty=False,
                time_budget_seconds=None,
                sync_legacy_stocks=True,
            )
        print("=== EOD CATCHUP RESULT ===")
        for k in (
            "status",
            "stocks_updated",
            "kse100_updated",
            "rows_inserted",
            "rows_updated",
            "legacy_rows_inserted",
            "history_last_date_before",
            "history_last_date",
            "max_closed_session_date",
            "market_is_open",
            "errors",
            "duration_seconds",
        ):
            print(f"  {k}: {catchup.get(k)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
