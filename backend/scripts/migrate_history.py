"""Migration: add flag/source columns + unique index to historical_prices. Reversible via --rollback."""
from __future__ import annotations
import argparse, os, sys
from pathlib import Path
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
from app.services.eod_history import load_local_env_files
load_local_env_files(BACKEND_DIR.parent)
from app.database.session import engine
from sqlalchemy import text

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rollback", action="store_true")
    args = ap.parse_args()
    with engine.begin() as conn:
        if args.rollback:
            conn.execute(text("DROP INDEX IF EXISTS ux_hist_symbol_date"))
            # SQLite cannot drop columns easily; leave columns but harmless
            print("Rolled back index (columns left in place)")
            return
        cols = [r[1] for r in conn.execute(text("PRAGMA table_info(historical_prices)")).fetchall()]
        if "flag" not in cols:
            conn.execute(text("ALTER TABLE historical_prices ADD COLUMN flag INTEGER NOT NULL DEFAULT 0"))
        if "source" not in cols:
            conn.execute(text("ALTER TABLE historical_prices ADD COLUMN source TEXT"))
        conn.execute(text("CREATE UNIQUE INDEX IF NOT EXISTS ux_hist_symbol_date ON historical_prices(stock_id, timestamp)"))
        print("Migration done: flag, source columns + unique index")

if __name__ == "__main__":
    main()