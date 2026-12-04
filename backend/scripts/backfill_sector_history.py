"""One-time, idempotent backfill script for 10+ year daily PSX sector stock closes & KSE-100 index.

Delegates to app.services.eod_history so backfill, daily cron, and incremental updates share one code path.
"""

from __future__ import annotations

import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
ROOT_DIR = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.services.eod_history import load_local_env_files, run_full_backfill  # noqa: E402


def run_backfill() -> dict:
    load_local_env_files(ROOT_DIR)
    res = run_full_backfill(write_json=True)
    out_doc = res["doc"]
    print("\n=== BACKFILL SUMMARY ===")
    print("Stocks loaded:", out_doc["stock_count"], "/", out_doc["stock_count"] + len(out_doc["missing_stocks"]))
    print("Missing stocks:", out_doc["missing_stocks"])
    print("First date:", out_doc["first_date"], "| Last date:", out_doc["last_date"])
    print("Sector daily DB rows inserted:", res["rows_inserted"], "| updated:", res["rows_updated"])
    print("Legacy historical_prices rows inserted:", res["legacy_rows_inserted"])
    print(
        "KSE-100 range:",
        out_doc["kse100"]["first_date"],
        "->",
        out_doc["kse100"]["last_date"],
        "| daily starts:",
        out_doc["kse100"]["daily_first"],
    )
    if res["split_events"]:
        print("Split adjustments (>=38% drop) detected:", len(res["split_events"]))
    return out_doc


if __name__ == "__main__":
    run_backfill()
