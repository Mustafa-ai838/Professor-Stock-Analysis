import os
import tempfile
import unittest

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


class ScreenerTimeframeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.prev_mode = os.environ.get("DATA_PROVIDER_MODE")
        os.environ["DATA_PROVIDER_MODE"] = "demo"
        db_url = f"sqlite:///{os.path.join(cls.temp_dir.name, 'screener_test.db')}"

        from app.api.routes import get_db, initialize_database
        from app.database.base import Base
        from app.main import app

        cls.app = app
        cls.engine = create_engine(db_url, connect_args={"check_same_thread": False})
        cls.Session = sessionmaker(bind=cls.engine, autoflush=False, autocommit=False)
        Base.metadata.create_all(bind=cls.engine)
        with cls.Session() as db:
            initialize_database(db)

        def override_get_db():
            db = cls.Session()
            try:
                yield db
            finally:
                db.close()

        app.dependency_overrides[get_db] = override_get_db
        cls.client = TestClient(app)

    @classmethod
    def tearDownClass(cls):
        cls.app.dependency_overrides.clear()
        cls.engine.dispose()
        if cls.prev_mode is None:
            os.environ.pop("DATA_PROVIDER_MODE", None)
        else:
            os.environ["DATA_PROVIDER_MODE"] = cls.prev_mode
        cls.temp_dir.cleanup()

    def test_screener_returns_timeframe_specific_prices_and_volumes(self):
        daily = self.client.get("/api/screener", params={"timeframe": "daily", "page_size": 50})
        weekly = self.client.get("/api/screener", params={"timeframe": "weekly", "page_size": 50})
        monthly = self.client.get("/api/screener", params={"timeframe": "monthly", "page_size": 50})

        self.assertEqual(daily.status_code, 200)
        self.assertEqual(weekly.status_code, 200)
        self.assertEqual(monthly.status_code, 200)

        d_body = daily.json()
        w_body = weekly.json()
        m_body = monthly.json()

        self.assertEqual(d_body["timeframe"], "daily")
        self.assertEqual(w_body["timeframe"], "weekly")
        self.assertEqual(m_body["timeframe"], "monthly")
        self.assertTrue(len(d_body.get("sectors", [])) > 0)

        d_by_sym = {row["symbol"]: row for row in d_body["items"]}
        w_by_sym = {row["symbol"]: row for row in w_body["items"]}
        m_by_sym = {row["symbol"]: row for row in m_body["items"]}

        sym = "OGDC"
        self.assertIn(sym, d_by_sym)
        self.assertGreater(w_by_sym[sym]["volume"], d_by_sym[sym]["volume"])
        self.assertGreater(m_by_sym[sym]["volume"], w_by_sym[sym]["volume"])
        self.assertNotEqual(w_by_sym[sym]["price"], d_by_sym[sym]["price"])
        self.assertNotEqual(m_by_sym[sym]["price"], w_by_sym[sym]["price"])

    def test_screener_rejects_invalid_timeframe(self):
        resp = self.client.get("/api/screener", params={"timeframe": "hourly"})
        self.assertEqual(resp.status_code, 422)

    def test_corporate_announcement_and_dividend_extraction(self):
        from app.services.screener_enrichment import extract_corporate_info

        div_payload = {
            "trailing_12m_dps": 12.5,
            "history": [
                {"dps": 3.25, "ex_date": "2026-05-12", "announced_date": "2026-04-29", "raw": "32.5%(iii)"},
                {"dps": 4.25, "ex_date": "2026-03-07", "announced_date": "2026-02-23", "raw": "42.5%(ii)"},
            ],
        }
        announcements = [
            {"date": "2026-11-25", "title": "Interim Cash Dividend (D-51)", "event_date": None},
            {"date": "2026-10-30", "title": "Financial Results for the Quarter Ended September 30, 2026", "event_date": None},
            {"date": "2026-11-24", "title": "Notice of Board Meeting", "event_date": "2026-12-03"},
        ]
        info = extract_corporate_info(
            symbol="OGDC",
            dividends_payload=div_payload,
            announcements=announcements,
            calendar_row=None,
            stock={"latest_dividend": 12.5},
            today_str="2026-11-25",
        )
        self.assertEqual(info["last_dividend_amount"], 3.25)
        self.assertEqual(info["last_dividend_date"], "2026-05-12")
        self.assertEqual(info["next_dividend_date"], "2026-11-25")
        self.assertEqual(info["last_earning_date"], "2026-10-30")
        self.assertEqual(info["next_earning_date"], "2026-12-03")

    def test_wilder_rma_rsi_and_split_adjusted_live_recalc(self):
        from app.services.indicators import calculate_indicators, calculate_latest_rsi
        from app.services.screener_enrichment import _compute_symbol_timeframes

        # Series with early decline followed by steady rebound: Wilder RMA retains earlier losses unlike Cutler SMA
        closes = [
            100, 99, 98, 97, 96, 95, 94, 93, 92, 91, 90, 89, 88, 87, 86,
            87, 88, 89, 90, 91, 92, 93, 94, 95, 96, 97, 98, 99, 100, 101,
        ]
        # Manual Wilder RMA check
        deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
        ag = sum(max(d, 0.0) for d in deltas[:14]) / 14
        al = sum(max(-d, 0.0) for d in deltas[:14]) / 14
        for d in deltas[14:]:
            ag = (ag * 13 + max(d, 0.0)) / 14
            al = (al * 13 + max(-d, 0.0)) / 14
        expected_wilder = round(100.0 - 100.0 / (1.0 + ag / al), 2)

        self.assertEqual(calculate_latest_rsi(closes), expected_wilder)
        self.assertEqual(calculate_indicators(closes)["latest_rsi"], expected_wilder)
        # Ensure it is NOT Cutler's 14-bar simple average (= 100.0 for the final 14 consecutive up bars!)
        self.assertLess(expected_wilder, 95.0)

        # Unadjusted split (-80% drop in middle) must be adjusted out cleanly and RSI must respond live to spot price
        bars = []
        price = 500.0
        for m in range(18):
            dt = f"{2025 + (m // 12):04d}-{(m % 12) + 1:02d}-15"
            if m == 10:
                price = price * 0.20  # 5:1 split (-80%)
            elif m % 3 == 0:
                price = price * 0.97  # Small pullback so RSI < 100
            else:
                price = price * 1.05
            bars.append({"date": dt, "close": round(price, 2), "volume": 10000})

        metrics_low = _compute_symbol_timeframes(bars, price * 0.96, -1.0, -1.0, 12000, "2026-12-02")
        metrics_high = _compute_symbol_timeframes(bars, price * 1.15, 5.0, 5.0, 15000, "2026-12-02")
        self.assertIsNotNone(metrics_low["rsi_monthly"])
        self.assertGreater(metrics_low["rsi_monthly"], 60.0)
        self.assertLess(metrics_low["rsi_monthly"], 95.0)
        self.assertGreater(metrics_high["rsi_monthly"], metrics_low["rsi_monthly"])


if __name__ == "__main__":
    unittest.main()
