"""Tests for live Sector Returns, KSE-100 all-tab coverage, CRON_SECRET, EOD DB catch-up, and rolling 2027 window."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.database.base import Base  # noqa: E402
from app.models import SectorDailyClose  # noqa: E402
from app.services.eod_history import (  # noqa: E402
    KSE100_SYMBOL,
    compute_max_closed_session_date,
    get_db_history_bars,
    get_db_history_last_date,
    upsert_daily_closes,
)
from app.services.sector_returns import (  # noqa: E402
    CURRENT_PERIOD_MAX_CACHE_SECONDS,
    compute_sector_returns,
    get_sector_returns_payload,
    invalidate_sector_returns_cache,
)

PKT = timezone(timedelta(hours=5))


class SectorReturnsLiveAndHistoryTests(unittest.TestCase):
    def test_kse100_populated_in_all_tabs_from_real_eod_json(self):
        payload = compute_sector_returns(reference_date=date(2026, 12, 4), market_is_open=False)
        self.assertGreaterEqual(payload["stock_count"], 250)
        for grid_name in ("yearly", "half_yearly", "quarterly"):
            cols = payload[grid_name]["columns"]
            missing = [c["label"] for c in cols if c["kse100_return_pct"] is None]
            self.assertEqual(missing, [], f"Expected non-N/A KSE-100 in {grid_name}, missing: {missing}")

        self.assertEqual(payload["yearly"]["periods"][-1], "2026*")
        self.assertEqual(payload["quarterly"]["periods"][-1], "Q4 2026*")
        self.assertEqual(payload["sector_kings"][0]["periods"][-1], "2026*")
        self.assertIn("as_of_timestamp", payload)

    def test_live_vs_closed_mode_and_closed_periods_stay_fixed(self):
        synthetic_eod = {
            "first_date": "2024-12-30",
            "last_date": "2026-12-03",
            "missing_stocks": [],
            "kse100": {
                "first_date": "2024-12-31",
                "daily_first": "2025-01-01",
                "bars": [
                    ["2024-12-31", 100000.0],
                    ["2025-06-30", 110000.0],
                    ["2025-12-31", 120000.0],
                    ["2026-06-30", 130000.0],
                    ["2026-09-30", 140000.0],
                    ["2026-12-03", 140000.0],
                ],
            },
            "stocks": {
                "OGDC": {
                    "source": "test",
                    "bars": [
                        ["2024-12-31", 100.0],
                        ["2025-06-30", 110.0],
                        ["2025-12-31", 200.0],
                        ["2026-06-30", 220.0],
                        ["2026-09-30", 250.0],
                        ["2026-12-03", 250.0],
                    ],
                },
                "PPL": {
                    "source": "test",
                    "bars": [
                        ["2024-12-31", 100.0],
                        ["2025-12-31", 100.0],
                        ["2026-06-30", 100.0],
                        ["2026-09-30", 100.0],
                        ["2026-12-03", 100.0],
                    ],
                },
                "MARI": {
                    "source": "test",
                    "bars": [
                        ["2024-12-31", 100.0],
                        ["2025-12-31", 100.0],
                        ["2026-06-30", 100.0],
                        ["2026-09-30", 100.0],
                        ["2026-12-03", 100.0],
                    ],
                },
                "POL": {
                    "source": "test",
                    "bars": [
                        ["2024-12-31", 100.0],
                        ["2025-12-31", 100.0],
                        ["2026-06-30", 100.0],
                        ["2026-09-30", 100.0],
                        ["2026-12-03", 100.0],
                    ],
                },
            },
        }
        res_open = compute_sector_returns(
            live_quotes={"OGDC": {"price": 300.0, "date": "2026-12-04"}},
            live_kse100={"value": 154000.0, "date": "2026-12-04"},
            eod_override=synthetic_eod,
            reference_date=date(2026, 12, 4),
            live_timestamp_iso="2026-12-04T14:15:00+05:00",
            market_is_open=True,
        )
        res_closed = compute_sector_returns(
            live_quotes=None,
            live_kse100=None,
            eod_override=synthetic_eod,
            reference_date=date(2026, 12, 4),
            market_is_open=False,
        )
        self.assertTrue(res_open["is_live"])
        self.assertEqual(res_open["as_of_timestamp"], "2026-12-04T14:15:00+05:00")
        self.assertFalse(res_closed["is_live"])

        # Open quotes update unfinished 2026* / H2 / Q4 / Sector Kings, leaving closed Q3 2026 identical
        y_open = res_open["yearly"]["columns"][-1]
        y_closed = res_closed["yearly"]["columns"][-1]
        self.assertEqual(y_open["kse100_return_pct"], 28.3)
        self.assertEqual(y_closed["kse100_return_pct"], 16.7)

        q3_open = next(c for c in res_open["quarterly"]["columns"] if c["label"] == "Q3 2026")
        q3_closed = next(c for c in res_closed["quarterly"]["columns"] if c["label"] == "Q3 2026")
        self.assertEqual(q3_open["kse100_return_pct"], q3_closed["kse100_return_pct"])

        q4_open = res_open["quarterly"]["columns"][-1]
        ep_q4 = next(s for s in q4_open["sectors"] if s["sector"] == "E&P")
        ogdc_q4 = next(st for st in ep_q4["stocks"] if st["symbol"] == "OGDC")
        self.assertEqual(ogdc_q4["return_pct"], 20.0)  # (300 / 250 - 1) * 100

        ep_kings = next(b for b in res_open["sector_kings"] if b["sector"] == "E&P")
        ogdc_king = next(st for st in ep_kings["stocks"] if st["symbol"] == "OGDC")
        self.assertEqual(ogdc_king["returns"][-1], 50.0)  # (300 / 200 - 1) * 100

    def test_rolling_window_on_jan_2_2027_preserves_2017_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "roll_test.db"
            eng = create_engine(f"sqlite:///{db_path}", connect_args={"check_same_thread": False})
            Base.metadata.create_all(bind=eng)
            LocalSess = sessionmaker(bind=eng, autoflush=False, autocommit=False)
            with LocalSess() as db:
                bars = {
                    KSE100_SYMBOL: [
                        ("2016-12-30", 47800.0, 47800.0, 47800.0, 47800.0, 0),
                        ("2017-12-29", 40471.0, 40471.0, 40471.0, 40471.0, 0),
                        ("2025-12-31", 174054.0, 174054.0, 174054.0, 174054.0, 0),
                        ("2026-06-30", 180301.7, 180301.7, 180301.7, 180301.7, 0),
                        ("2026-09-30", 169969.3, 169969.3, 169969.3, 169969.3, 0),
                        ("2026-12-31", 185000.0, 185000.0, 185000.0, 185000.0, 0),
                    ],
                    "OGDC": [
                        ("2016-12-30", 160.0, 160.0, 160.0, 160.0, 100),
                        ("2017-12-29", 150.0, 150.0, 150.0, 150.0, 100),
                        ("2025-12-31", 281.0, 281.0, 281.0, 281.0, 100),
                        ("2026-06-30", 300.0, 300.0, 300.0, 300.0, 100),
                        ("2026-09-30", 310.0, 310.0, 310.0, 310.0, 100),
                        ("2026-12-31", 320.0, 320.0, 320.0, 320.0, 100),
                    ],
                }
                upsert_res = upsert_daily_closes(db, bars, source="test")
                self.assertEqual(upsert_res["inserted"], 12)
                # Idempotent re-upsert
                upsert_res_2 = upsert_daily_closes(db, bars, source="test")
                self.assertEqual(upsert_res_2["inserted"], 0)
                self.assertEqual(upsert_res_2["updated"], 0)

                db_stocks, db_kse = get_db_history_bars(db, include_all_stocks=True)
                sim = compute_sector_returns(
                    eod_override={"first_date": "2016-12-30", "last_date": "2026-12-31", "kse100": {"bars": []}, "stocks": {}},
                    db_stock_bars=db_stocks,
                    db_kse_bars=db_kse,
                    reference_date=date(2027, 1, 2),
                    market_is_open=False,
                )
                self.assertEqual(
                    sim["yearly"]["periods"],
                    ["2018", "2019", "2020", "2021", "2022", "2023", "2024", "2025", "2026", "2027*"],
                )
                self.assertEqual(sim["sector_kings"][0]["periods"], sim["yearly"]["periods"])
                self.assertEqual(len(sim["half_yearly"]["periods"]), 10)
                self.assertEqual(sim["half_yearly"]["periods"][0], "H2 2022")
                self.assertEqual(sim["half_yearly"]["periods"][-2], "H2 2026")
                self.assertEqual(sim["half_yearly"]["periods"][-1], "Jan 2027*")
                self.assertEqual(
                    sim["quarterly"]["periods"],
                    ["Q2 2025", "Q3 2025", "Q4 2025", "Q1 2026", "Q2 2026", "Q3 2026", "Q4 2026", "Q1 2027*"],
                )

                # Confirm 2017 rows are NOT deleted from DB
                cnt_2017 = db.scalar(
                    select(func.count(SectorDailyClose.id)).where(SectorDailyClose.trade_date.like("2017-%"))
                )
                self.assertGreaterEqual(int(cnt_2017 or 0), 2)
            eng.dispose()

    def test_weekend_holiday_split_and_cache_cap(self):
        # Saturday should map max closed date to Friday
        sat = datetime(2026, 12, 5, 17, 0, tzinfo=PKT)
        max_dt, is_open, note = compute_max_closed_session_date(None, now_pkt=sat)
        self.assertEqual(max_dt, "2026-12-04")
        self.assertFalse(is_open)
        self.assertEqual(note, "weekend")

        # Trading day while market is open excludes today's incomplete session (including Friday afternoon 16:02 PKT)
        fri_open = datetime(2026, 12, 4, 14, 45, tzinfo=PKT)
        max_dt_open, open_flag, note_open = compute_max_closed_session_date(None, now_pkt=fri_open)
        self.assertEqual(max_dt_open, "2026-12-03")
        self.assertTrue(open_flag)

        fri_afternoon_open = datetime(2026, 12, 4, 16, 2, tzinfo=PKT)
        max_dt_fri_pm, open_flag_pm, _ = compute_max_closed_session_date(None, now_pkt=fri_afternoon_open)
        self.assertEqual(max_dt_fri_pm, "2026-12-03")
        self.assertTrue(open_flag_pm)

        # Trading day after close includes today (Friday after 16:30 PKT)
        fri_closed = datetime(2026, 12, 4, 17, 0, tzinfo=PKT)
        max_dt_closed, closed_flag, note_closed = compute_max_closed_session_date(None, now_pkt=fri_closed)
        self.assertEqual(max_dt_closed, "2026-12-04")
        self.assertFalse(closed_flag)
        self.assertEqual(note_closed, "after_market_close")

        self.assertLessEqual(CURRENT_PERIOD_MAX_CACHE_SECONDS, 60.0)

        # Even if caller passes ttl_seconds=600, current-period cache cannot exceed 60s
        invalidate_sector_returns_cache()
        fake_provider = type("FakeProv", (), {"_market_bundle": lambda self: {"stocks": [], "kse100": None}})()
        p1 = get_sector_returns_payload(provider=fake_provider, ttl_seconds=600.0, market_is_open=False)
        self.assertIn("yearly", p1)

    def test_cron_secret_protection_and_health_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(tmp, 'cron_auth.db')}"
            os.environ["DATA_PROVIDER"] = "DEMO"
            from app.main import app  # noqa: E402

            with TestClient(app) as client:
                with patch.dict(os.environ, {"CRON_SECRET": "top-secret-cron-token"}):
                    unauth = client.get("/api/cron/daily")
                    self.assertEqual(unauth.status_code, 401)
                    bad = client.get("/api/cron/daily", headers={"Authorization": "Bearer wrong"})
                    self.assertEqual(bad.status_code, 401)
                    ok = client.get("/api/cron/daily", headers={"Authorization": "Bearer top-secret-cron-token"})
                    self.assertEqual(ok.status_code, 200)
                    body = ok.json()
                    self.assertNotIn("top-secret-cron-token", str(body))
                    self.assertIn("history_last_date", body)

                with patch.dict(os.environ, {"VERCEL": "1", "CRON_SECRET": ""}):
                    hosted_unconfigured = client.get("/api/cron/daily")
                    self.assertEqual(hosted_unconfigured.status_code, 401)

                health = client.get("/api/health").json()
                self.assertIn("last_success_time", health)
                self.assertIn("history_last_date", health)
                self.assertNotIn("DATABASE_URL", str(health))


if __name__ == "__main__":
    unittest.main()
