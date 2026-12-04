import os
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker


class BugfixRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.prev_provider = os.environ.get("DATA_PROVIDER")
        os.environ["DATA_PROVIDER"] = "demo"
        db_url = f"sqlite:///{os.path.join(cls.temp_dir.name, 'bugfix_test.db')}"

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
        if cls.prev_provider is None:
            os.environ.pop("DATA_PROVIDER", None)
        else:
            os.environ["DATA_PROVIDER"] = cls.prev_provider
        cls.temp_dir.cleanup()

    def test_market_hours_schedule_from_config(self):
        from app.services.config import MarketDataConfig

        cfg = MarketDataConfig.from_environment()
        # Monday 11:00 PKT -> 06:00 UTC (Open)
        self.assertTrue(cfg.is_market_open_now(datetime(2026, 11, 30, 6, 0, tzinfo=timezone.utc)))
        # Monday 07:30 PKT -> 02:30 UTC (Closed, pre-market)
        self.assertFalse(cfg.is_market_open_now(datetime(2026, 11, 30, 2, 30, tzinfo=timezone.utc)))
        # Monday 16:00 PKT -> 11:00 UTC (Closed, post-market)
        self.assertFalse(cfg.is_market_open_now(datetime(2026, 11, 30, 11, 0, tzinfo=timezone.utc)))
        # Saturday 11:00 PKT -> 06:00 UTC (Closed, weekend)
        self.assertFalse(cfg.is_market_open_now(datetime(2026, 11, 28, 6, 0, tzinfo=timezone.utc)))
        # Friday morning 11:00 PKT -> 06:00 UTC (Open, Session 1)
        self.assertTrue(cfg.is_market_open_now(datetime(2026, 12, 4, 6, 0, tzinfo=timezone.utc)))
        # Friday Jummah break 13:00 PKT -> 08:00 UTC (Closed during break)
        self.assertFalse(cfg.is_market_open_now(datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)))
        # Friday afternoon 16:02 PKT -> 11:02 UTC (Open until 16:30 PKT!)
        self.assertTrue(cfg.is_market_open_now(datetime(2026, 12, 4, 11, 2, tzinfo=timezone.utc)))
        # Friday exact close 16:30 PKT -> 11:30 UTC (Open)
        self.assertTrue(cfg.is_market_open_now(datetime(2026, 12, 4, 11, 30, tzinfo=timezone.utc)))
        # Friday post-close 16:31 PKT -> 11:31 UTC (Closed)
        self.assertFalse(cfg.is_market_open_now(datetime(2026, 12, 4, 11, 31, tzinfo=timezone.utc)))

    def test_health_and_batched_quotes_endpoint(self):
        health = self.client.get("/api/health").json()
        self.assertIn("market_hours", health)
        self.assertEqual(health["market_hours"]["timezone"], "Asia/Karachi")
        self.assertEqual(health["market_hours"]["open"], "09:30")
        self.assertEqual(health["market_hours"]["close"], "15:30")
        self.assertEqual(health["market_hours"]["friday_close"], "16:30")
        self.assertIn("market_is_open", health)

        resp = self.client.get("/api/quotes", params={"symbols": "HBL,MCB,UBL,MTL"})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual([item["symbol"] for item in body["items"]], ["HBL", "MCB", "UBL", "MTL"])
        self.assertEqual(body["missing_symbols"], [])

    def test_psx_lens_batched_quotes_uses_single_upstream_request(self):
        from app.services.cache import MarketDataCache
        from app.services.config import MarketDataConfig
        from app.services.psx_provider import PSXLensProviderAdapter

        calls = []

        class FakeHttp:
            def get_json(self, url, headers=None):
                calls.append(url)
                if "/v1/quotes" in url:
                    return {
                        "data": [
                            {"symbol": "HBL", "price": 305.5, "previous_close": 304.0, "volume": 1000, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                            {"symbol": "MCB", "price": 406.0, "previous_close": 405.0, "volume": 2000, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                            {"symbol": "UBL", "price": 428.0, "previous_close": 427.0, "volume": 3000, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                            {"symbol": "MTL", "price": 297.0, "previous_close": 296.0, "volume": 500, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                        ]
                    }
                if "/v1/freshness" in url:
                    return {"data": [{"dataset": "quotes", "status": "delayed", "updated_at": datetime.now(timezone.utc).isoformat()}]}
                if "/v1/market/status" in url:
                    return {"data": {"is_open": True, "now": "2026-11-30T11:00:00+05:00"}}
                raise AssertionError(f"Unexpected URL: {url}")

        cfg = MarketDataConfig(
            frontend_poll_interval=60,
            quote_cache_ttl=45,
            freshness_cache_ttl=60,
            historical_cache_ttl=30,
            dividend_cache_ttl=86400,
            financial_cache_ttl=86400,
            sector_cache_ttl=300,
            api_timeout=5,
            max_retries=1,
        )
        with patch("app.services.psx_provider.market_data_cache", MarketDataCache(cfg)):
            adapter = PSXLensProviderAdapter(FakeHttp(), config=cfg)
            res = adapter.batch_quotes(["HBL", "MCB", "UBL"])

        self.assertEqual([item["symbol"] for item in res["items"]], ["HBL", "MCB", "UBL"])
        self.assertEqual(sum(1 for c in calls if "/v1/quotes" in c), 1)
        self.assertTrue(res["market_is_open"])

    def test_psx_lens_screen_daily_keeps_live_spot_prices(self):
        from app.services.psx_provider import PSXLensProviderAdapter

        adapter = PSXLensProviderAdapter.__new__(PSXLensProviderAdapter)
        adapter.source = "PSX_LENS"
        fake_bundle = {
            "stocks": [
                {
                    "symbol": "HBL",
                    "name": "Habib Bank Limited",
                    "sector": "COMMERCIAL BANKS",
                    "price": 310.0,
                    "change": 6.0,
                    "change_pct": 1.97,
                    "volume": 500000,
                    "market_cap": 1e11,
                    "dividend_yield": 5.0,
                    "latest_dividend": 4.0,
                }
            ],
            "freshness": {"datasets": {"dividends": {"status": "fresh", "note": None}}},
            "last_updated": "2026-11-30T11:00:00+05:00",
            "freshness_status": "DELAYED",
            "cache_status": "MISS",
        }
        stale_tf_map = {
            "HBL": {
                "daily_price": 304.0,
                "daily_change": -0.02,
                "daily_change_pct": -0.01,
                "daily_volume": 1000,
                "weekly_price": 302.0,
                "weekly_change": 2.0,
                "weekly_change_pct": 0.67,
                "weekly_volume": 2000000,
                "monthly_price": 295.0,
                "monthly_change": 9.0,
                "monthly_change_pct": 3.05,
                "monthly_volume": 8000000,
                "rsi_daily": 64.0,
                "rsi_weekly": 58.0,
                "rsi_monthly": 55.0,
            }
        }
        adapter._market_bundle = lambda: fake_bundle
        adapter._cached_payload = lambda *a, **kw: ({}, None)

        with patch("app.services.screener_enrichment.get_timeframe_metrics_map", return_value=stale_tf_map):
            with patch("app.services.screener_enrichment.enrich_corporate_slice", return_value={}):
                res = adapter.screen({"timeframe": "daily", "page": 1, "page_size": 50})

        row = res["items"][0]
        self.assertEqual(row["price"], 310.0)
        self.assertEqual(row["change"], 6.0)
        self.assertEqual(row["change_pct"], 1.97)
        self.assertEqual(row["volume"], 500000)

    def test_watchlist_add_duplicate_does_not_remove_and_persists_per_user(self):
        email = f"wl-{uuid.uuid4().hex}@example.test"
        reg = self.client.post("/api/auth/register", json={"email": email, "password": "TestPassword123!"})
        self.assertEqual(reg.status_code, 201)
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        for sym in ["HBL", "MCB", "UBL"]:
            r = self.client.post("/api/watchlist", headers=headers, json={"symbol": sym})
            self.assertEqual(r.status_code, 201)
            self.assertEqual(r.json()["stock"]["symbol"], sym)

        # Adding the same stock twice returns 409 and MUST NOT remove it
        dup = self.client.post("/api/watchlist", headers=headers, json={"symbol": "HBL"})
        self.assertEqual(dup.status_code, 409)

        wl = self.client.get("/api/watchlist", headers=headers).json()["items"]
        self.assertEqual([x["symbol"] for x in wl], ["HBL", "MCB", "UBL"])

        # Re-login returns same saved symbols
        login = self.client.post("/api/auth/login", json={"email": email, "password": "TestPassword123!"})
        self.assertEqual(login.status_code, 200)
        headers2 = {"Authorization": f"Bearer {login.json()['access_token']}"}
        wl2 = self.client.get("/api/watchlist", headers=headers2).json()["items"]
        self.assertEqual([x["symbol"] for x in wl2], ["HBL", "MCB", "UBL"])

    def test_batch_quotes_without_filter_matches_catalog_and_reports_missing_symbols(self):
        from app.services.cache import MarketDataCache
        from app.services.config import MarketDataConfig
        from app.services.psx_provider import PSXLensProviderAdapter

        class FakeHttp:
            def get_json(self, url: str, headers=None):
                if "/v1/quotes" in url:
                    return {
                        "data": [
                            {"symbol": "HBL", "price": 305.5, "previous_close": 304.0, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                            {"symbol": "MTL", "price": 297.0, "previous_close": 296.0, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                            {"symbol": "EXTRA_NON_CATALOG", "price": 12.0, "previous_close": 11.5, "timestamp": "2026-11-30T11:00:00+05:00", "status": "delayed"},
                        ]
                    }
                if "/v1/freshness" in url:
                    return {"data": [{"dataset": "quotes", "status": "delayed", "updated_at": datetime.now(timezone.utc).isoformat()}]}
                if "/v1/market/status" in url:
                    return {"data": {"is_open": True, "now": "2026-11-30T11:00:00+05:00"}}
                raise AssertionError(f"Unexpected URL: {url}")

        cfg = MarketDataConfig(
            frontend_poll_interval=60,
            quote_cache_ttl=45,
            freshness_cache_ttl=60,
            historical_cache_ttl=30,
            dividend_cache_ttl=86400,
            financial_cache_ttl=86400,
            sector_cache_ttl=300,
            api_timeout=5,
            max_retries=1,
        )
        with patch("app.services.psx_provider.market_data_cache", MarketDataCache(cfg)):
            adapter = PSXLensProviderAdapter(FakeHttp(), config=cfg)
            adapter._market_bundle = lambda: {
                "stocks": [
                    {"symbol": "HBL"},
                    {"symbol": "MTL"},
                    {"symbol": "NODATA"},
                ]
            }
            res = adapter.batch_quotes(None)

        self.assertEqual([x["symbol"] for x in res["items"]], ["HBL", "MTL"])
        self.assertEqual(res["missing_symbols"], ["NODATA"])
        self.assertEqual(res["total_catalog"], 3)

    def test_sector_returns_split_adjustment_median_and_endpoint(self):
        from app.services.sector_returns import adjust_splits, compute_sector_returns

        # A 50% one-day drop (>= 38%) adjusts prior bars out cleanly; a 10% drop does not
        adj, events = adjust_splits(
            "TEST",
            [["2024-12-30", 100.0], ["2025-01-02", 110.0], ["2025-06-02", 55.0], ["2025-12-30", 60.5]],
        )
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["date"], "2025-06-02")
        self.assertEqual(adj[0][1], 50.0)
        self.assertAlmostEqual((adj[-1][1] / adj[0][1] - 1) * 100, 21.0, places=1)

        _, small_drop_events = adjust_splits(
            "TEST2",
            [["2025-01-02", 100.0], ["2025-01-03", 70.0]],  # -30% < 38%
        )
        self.assertEqual(small_drop_events, [])

        synthetic_eod = {
            "first_date": "2024-12-30",
            "last_date": "2025-12-30",
            "missing_stocks": [],
            "kse100": {"first_date": "2024-12-31", "daily_first": None, "bars": [["2024-12-31", 100000.0], ["2025-12-31", 125000.0]]},
            "stocks": {
                "MEBL": {"source": "test", "bars": [["2024-12-30", 100.0], ["2025-12-30", 150.0]]},
                "UBL": {"source": "test", "bars": [["2024-12-30", 100.0], ["2025-12-30", 120.0]]},
                "MCB": {"source": "test", "bars": [["2024-12-30", 100.0], ["2025-12-30", 110.0]]},
                "BAFL": {"source": "test", "bars": [["2024-12-30", 100.0], ["2025-12-30", 100.0]]},
            },
        }
        computed = compute_sector_returns(eod_override=synthetic_eod)
        col_2025 = [c for c in computed["yearly"]["columns"] if c["id"] == "2025"][0]
        self.assertEqual(col_2025["kse100_return_pct"], 25.0)
        banks = [s for s in col_2025["sectors"] if s["sector"] == "Banks"][0]
        self.assertEqual(banks["kings_return_pct"], 20.0)  # median of kings [50, 20, 10]
        self.assertEqual(banks["all_return_pct"], 15.0)    # median of all [50, 20, 10, 0]
        self.assertNotEqual(banks["kings_return_pct"], banks["all_return_pct"])
        refinery = [s for s in col_2025["sectors"] if s["sector"] == "Refinery"][0]
        self.assertIsNone(refinery["return_pct"])  # Missing stocks -> N/A
        # Quarterly grid has no closes before 2025-06-30 in synthetic_eod -> N/A
        self.assertEqual(len(computed["quarterly"]["columns"]), 8)

        resp = self.client.get("/api/sector-returns")
        self.assertEqual(resp.status_code, 200)
        payload = resp.json()
        self.assertGreaterEqual(payload["stock_count"], 67)
        self.assertEqual(payload["missing_stocks"], [])
        self.assertEqual(len(payload["quarterly"]["columns"]), 8)
        self.assertEqual(len(payload["sector_kings"]), 13)
        banks_block = next(b for b in payload["sector_kings"] if b["sector"] == "Banks")
        self.assertGreaterEqual(len(banks_block["kings"]), 3)
        self.assertLessEqual(len(banks_block["kings"]), 8)
        self.assertIn("all_median_returns", banks_block)


if __name__ == "__main__":
    unittest.main()
