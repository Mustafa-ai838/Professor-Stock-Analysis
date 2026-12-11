import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch


_database_file = tempfile.NamedTemporaryFile(prefix="psa-chart-live-", suffix=".db", dir=".", delete=False)
_database_file.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_database_file.name.replace(chr(92), '/')}"
os.environ["SECRET_KEY"] = "test-only-signing-key-not-for-production"
os.environ["DATA_PROVIDER"] = "demo"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.api import routes  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import HistoricalPrice, Stock  # noqa: E402
from app.services.cache import market_data_cache  # noqa: E402


class ChartHistoryLiveMergeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_ctx = TestClient(app)
        cls.client = cls.client_ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_ctx.__exit__(None, None, None)
        engine.dispose()
        try:
            os.remove(_database_file.name)
        except FileNotFoundError:
            pass

    def test_weekly_history_updates_same_day_live_quote_without_duplicate_bars(self):
        # Seed known daily bars for a single ISO week (Mon..Thu) on a stock row
        with SessionLocal() as db:
            stock = db.scalar(select(Stock).where(Stock.symbol == "OGDC"))
            self.assertIsNotNone(stock)
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == stock.id).delete()
            db.add_all([
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 7, tzinfo=timezone.utc),
                    open=290.0,
                    high=292.0,
                    low=289.0,
                    close=291.0,
                    volume=100000,
                ),
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 10, tzinfo=timezone.utc),
                    open=291.5,
                    high=293.0,
                    low=290.5,
                    close=292.0,
                    volume=50000,
                ),
            ])
            db.commit()

        mock_quote = {
            "symbol": "OGDC",
            "price": 296.5,
            "open": 291.5,
            "high": 297.25,
            "low": 288.25,
            "volume": 120000,
            "last_traded": "2026-12-10",
            "updated_at": "2026-12-10T13:15:00+05:00",
            "freshness_status": "LIVE",
        }

        market_data_cache.clear() if hasattr(market_data_cache, "clear") else None
        captured_categories = []
        original_cached = routes._cached_response

        def spy_cached(key, category, loader):
            captured_categories.append((key, category))
            # Bypass TTL memoization so quote update reflects immediately in unit test
            return loader()

        from app.services.psx_provider import PSXLensProviderAdapter

        with patch.object(routes.provider, "_quote", return_value=mock_quote, create=True), \
             patch.object(routes.provider, "_aggregate_weekly", staticmethod(PSXLensProviderAdapter._aggregate_weekly), create=True), \
             patch.object(routes, "_cached_response", side_effect=spy_cached):
            res = self.client.get("/api/stocks/OGDC/history?range=1W")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(captured_categories[-1], ("history:OGDC:1W", "quote"))
        self.assertEqual(len(body["items"]), 1)
        week_bar = body["items"][0]
        # Weekly open remains Monday's open, while high/low/close/volume reflect Thursday live quote
        self.assertEqual(week_bar["open"], 290.0)
        self.assertEqual(week_bar["high"], 297.25)
        self.assertEqual(week_bar["low"], 288.25)
        self.assertEqual(week_bar["close"], 296.5)
        self.assertEqual(week_bar["volume"], 220000)
        self.assertEqual(body["last_session"], "2026-12-10")
        self.assertEqual(body["last_updated"], "2026-12-10T13:15:00+05:00")
        _ = original_cached


if __name__ == "__main__":
    unittest.main()
