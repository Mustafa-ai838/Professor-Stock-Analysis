"""On-demand catch-up script to append missing PSX daily EOD closes & KSE-100 to DATABASE_URL.

Reuses app.services.eod_history (and run_full_backfill when --full is passed) without duplicating logic.
Never prints or logs DATABASE_URL or credentials.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.eod_history import load_local_env_files  # noqa: E402


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Catch up missing PSX sector stocks + KSE-100 daily EOD history in DATABASE_URL."
    )
    parser.add_argument(
        "--full",
        action="store_true",
        help="Run a full 12-year backfill (re-fetches all Yahoo + PSX Lens bars and updates JSON).",
    )
    parser.add_argument(
        "--no-seed",
        action="store_true",
        help="Skip seeding baseline bars from sector_history_eod.json if the database is already seeded.",
    )
    return parser.parse_args()


def main() -> int:
    load_local_env_files(ROOT_DIR)
    os.environ.setdefault("DISABLE_INTRADAY_COLLECTOR", "1")
    args = _parse_args()

    from app.database.base import Base  # noqa: E402
    from app.database.session import SessionLocal, engine, storage_backend_label  # noqa: E402
    from app.services.eod_history import (  # noqa: E402
        get_db_history_last_date,
        run_eod_catchup,
        run_full_backfill,
    )
    from app.services.market_state import JOB_DAILY_UPDATE, record_job_status, utc_now_iso  # noqa: E402

    Base.metadata.create_all(bind=engine, checkfirst=True)
    backend_label = storage_backend_label()
    print(f"Database target: {backend_label} (credentials redacted)", flush=True)

    if args.full:
        res = run_full_backfill(write_json=True)
        doc = res["doc"]
        print(f"Full backfill complete: {doc['stock_count']} stocks, last date stored: {doc['last_date']}", flush=True)
        print(f"Rows inserted: {res['rows_inserted']}, updated: {res['rows_updated']}", flush=True)
        return 0

    with SessionLocal() as db:
        before_date = get_db_history_last_date(db)
        print(f"history_last_date before: {before_date or 'none'}", flush=True)
        result = run_eod_catchup(
            db,
            include_seed_if_empty=not args.no_seed,
            sync_legacy_stocks=True,
        )
        ok = result["status"] in {"ok", "degraded"} and not result["errors"]
        record_job_status(
            db,
            JOB_DAILY_UPDATE,
            status="ok" if not result["errors"] else ("degraded" if result["stocks_updated"] > 0 else "error"),
            success=(result["status"] != "error"),
            as_of=result.get("history_last_date"),
            detail="CLI catch-up completed" if not result["errors"] else "; ".join(result["errors"])[:450],
        )

    print(f"Status: {result['status']} ({result.get('schedule_note') or 'completed'}) in {result['duration_seconds']}s")
    print(f"Stocks updated: {result['stocks_updated']} (KSE-100 updated: {'yes' if result['kse100_updated'] else 'no'})")
    print(
        f"Rows inserted: {result['rows_inserted']} | updated: {result['rows_updated']} | "
        f"seeded: {result['seeded_rows']} | unchanged: {result['rows_unchanged']}"
    )
    print(f"history_last_date after: {result['history_last_date'] or 'none'} (at {utc_now_iso()})")
    if result["split_events"]:
        print(f"Split events (>=38% 1-day drop): {len(result['split_events'])}")
        for ev in result["split_events"]:
            print(f"  - {ev['symbol']} {ev['date']}: {ev['prev_close']} -> {ev['close']} ({ev['drop_pct']}%, factor {ev['factor']}x)")
    if result["errors"]:
        print("Errors:")
        for err in result["errors"]:
            print(f"  - {err}")
        return 1 if not ok and result["status"] == "error" else 0
    print("Errors: none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
