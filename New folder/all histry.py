"""
PSX ki poori daily history download karta hai (Open, High, Low, Close, Volume).
Database ko haath nahi lagata. Sirf history_data folder mein CSV banata hai.

Chalane ka tareeqa (CMD, project folder mein):
  python download_history.py        <- test: BOK, HBL, LUCK
  python download_history.py all    <- tamam companies
"""
import os
import sys
import time
from datetime import date

import pandas as pd
import psxdata

FETCH_FROM = "2000-01-01"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history_data")


def all_symbols():
    t = psxdata.tickers()
    if isinstance(t, pd.DataFrame):
        cols = {str(c).lower(): c for c in t.columns}
        t = t[cols.get("symbol", t.columns[0])]
    return sorted({str(s).strip() for s in t if str(s).strip()})


def check(df):
    """Data badalta nahi, sirf ginta hai."""
    cols = {str(c).lower().strip(): c for c in df.columns}
    need = ["date", "open", "high", "low", "close"]
    if any(n not in cols for n in need):
        return None, None, "columns missing: " + str(list(df.columns))
    d = pd.to_datetime(df[cols["date"]], errors="coerce")
    o, h, l, c = (pd.to_numeric(df[cols[n]], errors="coerce") for n in need[1:])
    bad = (o.isna() | h.isna() | l.isna() | c.isna() | (l <= 0)
           | (h < o) | (h < c) | (h < l) | (l > o) | (l > c))
    flat = (o == h) & (h == l) & (l == c)
    note = f"bad_rows={int(bad.sum())} flat_rows={int(flat.sum())} duplicate_dates={int(d.duplicated().sum())}"
    return d.min(), d.max(), note


def main():
    everything = len(sys.argv) > 1 and sys.argv[1].lower() == "all"
    symbols = all_symbols() if everything else ["BOK", "HBL", "LUCK"]
    os.makedirs(OUT, exist_ok=True)
    report = []
    for i, sym in enumerate(symbols, 1):
        path = os.path.join(OUT, f"{sym}.csv")
        try:
            if os.path.exists(path):
                df = pd.read_csv(path)
            else:
                df = psxdata.stocks(sym, start=FETCH_FROM, end=date.today().isoformat())
                time.sleep(1)
            if df is None or len(df) == 0:
                raise ValueError("koi data nahi")
            if "date" not in [str(c).lower() for c in df.columns]:
                df = df.reset_index()
            if not os.path.exists(path):
                df.to_csv(path + ".tmp", index=False)
                os.replace(path + ".tmp", path)
            first, last, note = check(df)
            line = {"symbol": sym, "rows": len(df), "first": str(first)[:10], "last": str(last)[:10], "note": note}
        except Exception as e:
            line = {"symbol": sym, "rows": 0, "first": "", "last": "", "note": "FAIL: " + str(e)[:150]}
        report.append(line)
        print(f"[{i}/{len(symbols)}] {sym}: rows={line['rows']} {line['first']} -> {line['last']} | {line['note']}")
    pd.DataFrame(report).to_csv(os.path.join(OUT, "_report.csv"), index=False)
    print("\nHo gaya. history_data folder aur _report.csv dekhein.")


if __name__ == "__main__":
    main()
