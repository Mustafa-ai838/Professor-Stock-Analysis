from __future__ import annotations
import argparse, csv, os, sys
from datetime import datetime
from pathlib import Path
BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
from app.services.eod_history import load_local_env_files
load_local_env_files(BACKEND_DIR.parent)
from app.database.session import SessionLocal
from app.models import Stock
from sqlalchemy import select

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", default=str(BACKEND_DIR.parent / "data_import" / "psx_history_master.csv"))
    ap.add_argument("--log", default=str(BACKEND_DIR.parent / "data_import" / "import_local.log"))
    args = ap.parse_args()
    import sqlite3
    conn = sqlite3.connect(str(BACKEND_DIR / "professor_stocks.db"))
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=OFF")
    with SessionLocal() as db:
        stocks = {s.symbol.upper(): s.id for s in db.scalars(select(Stock)).all()}
    cur = conn.cursor()
    total_ins = 0
    by_source = {}
    chunk = []
    with open(args.csv, newline="") as f:
        reader = csv.DictReader(f)
        for row in reader:
            sym = row["symbol"].upper()
            sid = stocks.get(sym)
            if sid is None:
                continue
            chunk.append((sid, row["date"], float(row["open"]), float(row["high"]), float(row["low"]), float(row["close"]), int(float(row["volume"])), int(float(row["flag"])), row["source"]))
            by_source[row["source"]] = by_source.get(row["source"], 0) + 1
            if len(chunk) >= 50000:
                n = _upsert(conn, chunk)
                total_ins += n
                chunk = []
                with open(args.log, "a") as lf:
                    lf.write("processed %d inserted/updated so far\n" % total_ins)
    if chunk:
        n = _upsert(conn, chunk)
        total_ins += n
    conn.commit()
    conn.execute("PRAGMA synchronous=ON")
    conn.close()
    with open(args.log, "a") as lf:
        lf.write("DONE inserted/updated=%d by_source=%s\n" % (total_ins, by_source))
    print("DONE", total_ins, by_source)

def _upsert(conn, chunk):
    sql = "INSERT INTO historical_prices (stock_id, timestamp, open, high, low, close, volume, flag, source) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(stock_id, timestamp) DO UPDATE SET open=excluded.open, high=excluded.high, low=excluded.low, close=excluded.close, volume=excluded.volume, flag=excluded.flag, source=excluded.source"
    rows = [(sid, ts, o, h, l, c, v, fl, src) for (sid, ts, o, h, l, c, v, fl, src) in chunk]
    conn.executemany(sql, rows)
    return len(rows)

if __name__ == "__main__":
    main()