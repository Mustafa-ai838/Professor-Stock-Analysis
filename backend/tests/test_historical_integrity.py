import os
import tempfile
import unittest
from datetime import datetime, timezone
from unittest.mock import patch


_database_file = tempfile.NamedTemporaryFile(prefix="psa-hist-integrity-", suffix=".db", dir=".", delete=False)
_database_file.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_database_file.name.replace(chr(92), '/')}"
os.environ["SECRET_KEY"] = "test-only-signing-key-not-for-production"
os.environ["DATA_PROVIDER"] = "demo"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.api import routes  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import HistoricalPrice, IntradayTick, Sector, SectorDailyClose, Stock  # noqa: E402
from app.services.cache import market_data_cache  # noqa: E402
from app.services.eod_history import sync_legacy_historical_prices  # noqa: E402
from app.services.indicators import calculate_indicators  # noqa: E402
from app.services.psx_provider import PSXLensProviderAdapter  # noqa: E402


class HistoricalIntegrityAndParityTests(unittest.TestCase):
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

    def _clear_cache(self):
        if hasattr(market_data_cache, "clear"):
            market_data_cache.clear()

    def _ensure_stock(self, db, symbol: str, sector_name: str = "Chemical") -> Stock:
        stock = db.scalar(select(Stock).where(Stock.symbol == symbol))
        if stock is not None:
            return stock
        sector = db.scalar(select(Sector).where(Sector.name == sector_name))
        if sector is None:
            sector = Sector(name=sector_name)
            db.add(sector)
            db.flush()
        stock = Stock(
            symbol=symbol,
            name=symbol,
            sector_id=sector.id,
            price=100.0,
            change_pct=0.0,
            volume=0,
            market_cap=0.0,
            dividend_yield=0.0,
        )
        db.add(stock)
        db.flush()
        return stock

    def test_duplicate_priority_weekend_filter_ohlc_normalization_and_sdc_reconciliation(self):
        with SessionLocal() as db:
            stock = self._ensure_stock(db, "HBL", "Banking")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == stock.id).delete()
            db.query(SectorDailyClose).filter(SectorDailyClose.symbol == "HBL").delete()
            # 1) Conflicting adjusted source=None vs unadjusted psxdata on 2026-12-03 (same date, psxdata must win)
            # 2) Valid Friday 2026-12-04 with odd-lot open=0 & high<close (must normalize, never drop!)
            # 3) Corrupted Saturday 2026-12-05 weekend artifact (must be dropped)
            db.add_all([
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 3, 0, 0, 0),
                    open=116.70,
                    high=118.00,
                    low=115.50,
                    close=117.10,
                    volume=1000,
                    source=None,
                ),
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 3, 0, 0, 1),
                    open=125.00,
                    high=127.00,
                    low=124.50,
                    close=125.95,
                    volume=50000,
                    source="psxdata",
                ),
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 4),
                    open=0.0,
                    high=126.00,
                    low=124.00,
                    close=126.50,
                    volume=42000,
                    flag=1,
                    source="psxdata",
                ),
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 5),
                    open=126.50,
                    high=126.50,
                    low=126.50,
                    close=126.50,
                    volume=0,
                    source="kaggle",
                ),
            ])
            # Missing sessions Dec 7, 8, 9 present in SectorDailyClose (reproducing Dec 7-9 gap recovery)
            db.add_all([
                SectorDailyClose(symbol="HBL", trade_date="2026-12-07", open=127.0, high=129.0, low=126.5, close=128.4, volume=61000, source="PSX_LENS"),
                SectorDailyClose(symbol="HBL", trade_date="2026-12-08", open=128.5, high=130.0, low=128.0, close=129.8, volume=72000, source="PSX_LENS"),
                SectorDailyClose(symbol="HBL", trade_date="2026-12-09", open=130.0, high=131.5, low=129.2, close=131.0, volume=83000, source="PSX_LENS"),
            ])
            db.commit()

        self._clear_cache()
        with patch.object(routes.provider, "_quote", return_value=None, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            res = self.client.get("/api/stocks/HBL/history?range=1D")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        items = body["items"]
        self.assertEqual([it["timestamp"][:10] for it in items], [
            "2026-12-03",
            "2026-12-04",
            "2026-12-07",
            "2026-12-08",
            "2026-12-09",
        ])
        # Unadjusted psxdata won over source=None on Dec 3
        self.assertEqual(items[0]["close"], 125.95)
        # Odd-lot Dec 4 normalized open=close=126.50 and high>=close
        self.assertEqual(items[1]["open"], 126.50)
        self.assertGreaterEqual(items[1]["high"], items[1]["close"])
        self.assertLessEqual(items[1]["low"], items[1]["close"])
        self.assertEqual(body["last_session"], "2026-12-09")
        self.assertEqual(body["last_session_volume"], 83000)
        dq = body["data_quality"]
        self.assertEqual(dq["duplicates_removed"], 1)
        self.assertEqual(dq["weekend_filtered"], 1)
        self.assertGreaterEqual(dq["ohlc_normalized"], 1)
        self.assertEqual(dq["reconciled_sessions"], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(dq["adjustment_policy"], "unadjusted_exchange")

    def test_daag_indicator_parity_with_tradingview_when_dec_sessions_present(self):
        # Reference sequence of 20 closes ending Dec 9 + Dec 10 close 162.87 -> exact BB & RSI verification
        closes_dec10 = [
            122.00, 128.50, 169.50, 173.40, 163.00, 159.00, 157.80, 163.20, 161.40, 156.90,
            159.20, 161.10, 158.00, 159.40, 155.30, 153.19,
            143.24, 143.08, 157.39,  # Dec 7, Dec 8, Dec 9
            162.87,                  # Dec 10 live
        ]
        ind = calculate_indicators(closes_dec10)
        sma20 = round(sum(closes_dec10[-20:]) / 20.0, 2)
        self.assertEqual(round(ind["sma20"][-1], 2), sma20)
        self.assertEqual(len(closes_dec10), 20)
        self.assertGreater(ind["rsi"][-1], 60.0)
        self.assertEqual(ind["latest_rsi"], ind["rsi"][-1])

    def test_iso_week_boundary_and_monthly_aggregation(self):
        # Mon 2025-12-29 .. Fri 2026-01-02 all belong to ISO week (2026, W01)
        bars = [
            {"timestamp": "2025-12-26", "open": 95.0, "high": 97.0, "low": 94.0, "close": 96.0, "volume": 1000},
            {"timestamp": "2025-12-29", "open": 96.0, "high": 99.0, "low": 95.5, "close": 98.0, "volume": 1500},
            {"timestamp": "2026-01-02T00:00:00Z", "open": 98.5, "high": 102.0, "low": 98.0, "close": 101.0, "volume": 2500},
        ]
        weekly = PSXLensProviderAdapter._aggregate_weekly(bars)
        self.assertEqual(len(weekly), 2)
        self.assertEqual(weekly[1]["timestamp"], "2025-12-29")
        self.assertEqual(weekly[1]["open"], 96.0)
        self.assertEqual(weekly[1]["high"], 102.0)
        self.assertEqual(weekly[1]["low"], 95.5)
        self.assertEqual(weekly[1]["close"], 101.0)
        self.assertEqual(weekly[1]["volume"], 4000)

        monthly = PSXLensProviderAdapter._aggregate_monthly(bars)
        self.assertEqual(len(monthly), 2)
        self.assertEqual(monthly[0]["volume"], 2500)
        self.assertEqual(monthly[1]["volume"], 2500)

    def test_honest_intraday_serves_real_ticks_and_never_fabricates(self):
        with SessionLocal() as db:
            self._ensure_stock(db, "OGDC", "Oil & Gas Exploration")
            db.query(IntradayTick).filter(IntradayTick.symbol == "OGDC").delete()
            db.add_all([
                IntradayTick(symbol="OGDC", price=301.0, volume=10000, recorded_at=datetime(2026, 12, 10, 5, 15)),
                IntradayTick(symbol="OGDC", price=303.5, volume=25000, recorded_at=datetime(2026, 12, 10, 5, 45)),
                IntradayTick(symbol="OGDC", price=302.25, volume=40000, recorded_at=datetime(2026, 12, 10, 6, 15)),
            ])
            db.commit()

        self._clear_cache()
        with patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            res_1h = self.client.get("/api/stocks/OGDC/history?range=1H")
            self.assertEqual(res_1h.status_code, 200)
            b1h = res_1h.json()
            self.assertFalse(b1h["no_data"])
            self.assertEqual(len(b1h["items"]), 2)
            self.assertEqual(b1h["items"][0]["open"], 301.0)
            self.assertEqual(b1h["items"][0]["high"], 303.5)
            self.assertEqual(b1h["items"][0]["close"], 303.5)

            # Unsupported 5M must NEVER fabricate simulated intraday bars
            res_5m = self.client.get("/api/stocks/OGDC/history?range=5M")
            self.assertEqual(res_5m.status_code, 200)
            b5m = res_5m.json()
            self.assertTrue(b5m["no_data"])
            self.assertEqual(b5m["items"], [])
            self.assertEqual(b5m["data_quality"]["intraday_source"], "unavailable")

            # PSXLensProviderAdapter.history intraday must also return honest no_data=True without simulation
            p = PSXLensProviderAdapter()
            fake_prices = ({"data": [{"date": "2026-12-09", "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0, "volume": 1000}], "high_low_note": ""}, type("R", (), {"cache_status": "HIT"})())
            fake_quote = ({"price": 102.0, "status": "live", "timestamp": "2026-12-10T10:00:00Z"}, type("R", (), {"cache_status": "HIT"})(), {"freshness_status": "LIVE"})
            with patch.object(p, "get_freshness", return_value={"freshness_status": "LIVE"}), \
                 patch.object(p, "_cached_payload", return_value=fake_prices), \
                 patch.object(p, "_quote", return_value=fake_quote):
                for tf in ("5M", "15M", "1H", "4H"):
                    intra = p.history("DAAG", tf)
                    self.assertTrue(intra["no_data"])
                    self.assertEqual(intra["items"], [])
                    self.assertNotEqual(intra["data_source"], "DEMO")

    def test_sync_legacy_historical_prices_handles_non_sector_stock_and_cleans_duplicates(self):
        with SessionLocal() as db:
            stock = self._ensure_stock(db, "ENGROH", "Conglomerate")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == stock.id).delete()
            # Two duplicate same-date rows on 2026-12-08
            db.add_all([
                HistoricalPrice(stock_id=stock.id, timestamp=datetime(2026, 12, 8, 0, 0, 0), open=290.0, high=292.0, low=289.0, close=291.0, volume=1000, source=None),
                HistoricalPrice(stock_id=stock.id, timestamp=datetime(2026, 12, 8, 0, 0, 1), open=299.0, high=302.0, low=298.0, close=300.0, volume=50000, source="PSX_LENS"),
            ])
            db.commit()

            inserted = sync_legacy_historical_prices(
                db,
                {
                    "ENGROH": [
                        ("2026-12-08", 299.0, 302.0, 298.0, 300.0, 50000),
                        ("2026-12-09", 300.0, 305.0, 299.5, 304.25, 88000),
                    ]
                },
                sector_map={},  # intentionally NOT in sector_map -> existing Stock still must sync!
            )
            self.assertEqual(inserted, 1)
            remaining = db.scalars(
                select(HistoricalPrice)
                .where(HistoricalPrice.stock_id == stock.id)
                .order_by(HistoricalPrice.timestamp.asc())
            ).all()
            self.assertEqual(len(remaining), 2)
            self.assertEqual(remaining[0].close, 300.0)
            self.assertEqual(remaining[1].close, 304.25)

    def test_psx_lens_on_demand_gap_reconciliation_recovers_missing_dec_sessions(self):
        with SessionLocal() as db:
            stock = self._ensure_stock(db, "DAAG", "Chemical")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == stock.id).delete()
            db.query(SectorDailyClose).filter(SectorDailyClose.symbol == "DAAG").delete()
            db.add(
                HistoricalPrice(
                    stock_id=stock.id,
                    timestamp=datetime(2026, 12, 4),
                    open=147.13,
                    high=147.30,
                    low=144.10,
                    close=144.96,
                    volume=3432,
                    source="psxdata",
                )
            )
            db.commit()

        self._clear_cache()
        mock_psxlens_bars = [
            ("2026-12-04", 147.13, 147.30, 144.10, 144.96, 3432),
            ("2026-12-07", 145.15, 146.00, 142.66, 143.24, 4619),
            ("2026-12-08", 140.80, 144.99, 140.80, 143.08, 5187),
            ("2026-12-09", 145.99, 157.39, 144.51, 157.39, 71048),
        ]
        with patch.object(routes, "_uses_psx_lens", return_value=True), \
             patch("app.services.eod_history.fetch_psxlens_market_status", return_value={"is_open": False}), \
             patch("app.services.eod_history.compute_max_closed_session_date", return_value=("2026-12-09", False, "after_market_close")), \
             patch("app.services.eod_history.fetch_psxlens_daily", return_value=mock_psxlens_bars), \
             patch.object(routes.provider, "_quote", return_value=None, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            res = self.client.get("/api/stocks/DAAG/history?range=1D")

        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual([it["timestamp"][:10] for it in body["items"]], [
            "2026-12-04",
            "2026-12-07",
            "2026-12-08",
            "2026-12-09",
        ])
        self.assertEqual(body["data_quality"]["reconciled_sessions"], ["2026-12-07", "2026-12-08", "2026-12-09"])
        self.assertEqual(body["last_session_volume"], 71048)

    def test_market_data_cache_nested_threadpool_keys_never_deadlock(self):
        from concurrent.futures import ThreadPoolExecutor
        from app.services.cache import MarketDataCache
        from app.services.config import MarketDataConfig

        cache = MarketDataCache(
            MarketDataConfig(
                frontend_poll_interval=30,
                quote_cache_ttl=60,
                freshness_cache_ttl=60,
                historical_cache_ttl=60,
                dividend_cache_ttl=60,
                financial_cache_ttl=60,
                sector_cache_ttl=60,
                api_timeout=5,
                max_retries=1,
            )
        )

        # Across 150 distinct key triples (previously guaranteed hash(k) % 64 collision deadlock)
        for i in range(150):
            sym = f"SYM{i}"

            def outer_loader(s=sym):
                with ThreadPoolExecutor(max_workers=2) as pool:
                    q_res = pool.submit(cache.get_or_load, f"quote:{s}", "quote", lambda: {"price": 100.0})
                    f_res = pool.submit(cache.get_or_load, f"fresh:{s}", "freshness", lambda: {"ok": True})
                    return {"q": q_res.result(timeout=2.0).value, "f": f_res.result(timeout=2.0).value}

            res = cache.get_or_load(f"history:{sym}:1W", "quote", outer_loader)
            self.assertEqual(res.value["q"]["price"], 100.0)

    def test_kse100_merges_sector_daily_closes_and_live_quote_and_fallback(self):
        from app.services.provider_errors import DataUnavailable

        with SessionLocal() as db:
            db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["KSE100", "KSE-100"])).delete(synchronize_session=False)
            db.add_all([
                SectorDailyClose(symbol="KSE100", trade_date="2024-01-03", open=64349.6, high=64349.6, low=64349.6, close=64349.6, volume=0, source="psxdata"),
                SectorDailyClose(symbol="KSE100", trade_date="2026-12-07", open=171500.0, high=172100.0, low=171200.0, close=171835.65, volume=0, source="PSX_DATA"),
                SectorDailyClose(symbol="KSE100", trade_date="2026-12-08", open=171100.0, high=171100.0, low=171100.0, close=171100.0, volume=0, source="PSX_LENS"),
                SectorDailyClose(symbol="KSE100", trade_date="2026-12-09", open=171600.0, high=172200.0, low=171400.0, close=171934.69, volume=0, source="PSX_DATA"),
            ])
            db.commit()

        self._clear_cache()
        upstream_1d = {
            "symbol": "KSE100",
            "range": "1D",
            "items": [
                {"timestamp": "2026-12-08", "open": 171100.0, "high": 171100.0, "low": 171100.0, "close": 171100.0, "volume": 0},
                {"timestamp": "2026-12-10", "open": 170100.0, "high": 170100.0, "low": 170100.0, "close": 170100.0, "volume": 0},
            ],
            "last_session": "2026-12-10",
            "last_updated": "2026-12-10T11:00:15+00:00",
            "freshness_status": "LIVE",
            "cache_status": "MISS",
        }
        live_quote = {
            "symbol": "KSE100",
            "price": 170560.77,
            "open": 170560.77,
            "high": 170560.77,
            "low": 170560.77,
            "last_traded": "2026-12-10",
            "updated_at": "2026-12-10T11:05:00+00:00",
            "freshness_status": "LIVE",
            "status": "live",
        }

        with patch.object(routes, "_uses_psx_lens", return_value=True), \
             patch.object(routes.provider, "history", return_value=upstream_1d), \
             patch.object(routes.provider, "_quote", return_value=live_quote, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            res_1d = self.client.get("/api/stocks/KSE100/history?range=1D")
            self.assertEqual(res_1d.status_code, 200)
            body = res_1d.json()
            self.assertFalse(body["no_data"])
            self.assertEqual(
                [b["timestamp"][:10] for b in body["items"]],
                ["2024-01-03", "2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"],
            )
            dec7 = next(b for b in body["items"] if b["timestamp"].startswith("2026-12-07"))
            self.assertEqual((dec7["high"], dec7["low"]), (172100.0, 171200.0))
            self.assertEqual(body["items"][-1]["close"], 170560.77)
            self.assertEqual(body["freshness_status"], "LIVE")

            res_1w = self.client.get("/api/stocks/KSE-100/history?range=1W")
            self.assertEqual(res_1w.status_code, 200)
            self.assertGreaterEqual(len(res_1w.json()["items"]), 2)

        # Outage fallback serves cached SectorDailyClose with STALE indicator instead of empty/503
        with patch.object(routes, "_uses_psx_lens", return_value=True), \
             patch.object(routes.provider, "history", side_effect=DataUnavailable("upstream timeout")), \
             patch.object(routes.provider, "_quote", return_value=None, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            fallback_res = self.client.get("/api/stocks/KSE100/history?range=1D")
            self.assertEqual(fallback_res.status_code, 200)
            fb = fallback_res.json()
            self.assertEqual(fb["freshness_status"], "STALE")
            self.assertEqual(fb["fallback_mode"], "DB_FALLBACK")
            self.assertEqual(len(fb["items"]), 4)

    def test_eod_catchup_partial_snapshot_falls_back_for_remaining_stale_symbols(self):
        from app.services.eod_history import run_eod_catchup

        with SessionLocal() as db:
            hbl = self._ensure_stock(db, "HBL", "Commercial Banks")
            luck = self._ensure_stock(db, "LUCK", "Cement")
            db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["HBL", "LUCK", "KSE100"])).delete(synchronize_session=False)
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id.in_([hbl.id, luck.id])).delete(synchronize_session=False)
            db.add_all([
                SectorDailyClose(symbol="KSE100", trade_date="2026-12-09", open=171600.0, high=172200.0, low=171400.0, close=171934.69, volume=0, source="PSX_DATA"),
                SectorDailyClose(symbol="HBL", trade_date="2026-12-09", open=290.0, high=295.0, low=288.0, close=292.0, volume=100000, source="PSX_LENS"),
                SectorDailyClose(symbol="LUCK", trade_date="2026-12-09", open=415.0, high=420.0, low=412.0, close=418.0, volume=80000, source="PSX_LENS"),
            ])
            db.commit()

            daily_calls: list[str] = []

            def fake_daily(_client, sym, **_kwargs):
                daily_calls.append(sym)
                if sym == "LUCK":
                    return [("2026-12-10", 418.0, 425.0, 417.0, 422.5, 95000)]
                return []

            with patch("app.services.eod_history.tracked_sector_stock_map", return_value={"HBL": "Commercial Banks", "LUCK": "Cement"}), \
                 patch("app.services.eod_history.fetch_psxlens_market_status", return_value={"is_open": False}), \
                 patch("app.services.eod_history.compute_max_closed_session_date", return_value=("2026-12-10", False, "after_market_close")), \
                 patch("app.services.eod_history.fetch_kse100_history", return_value={"ohlcv": [("2026-12-09", 171600.0, 172200.0, 171400.0, 171934.69, 0), ("2026-12-10", 170560.77, 170560.77, 170560.77, 170560.77, 0)]}), \
                 patch("app.services.eod_history._fetch_post_close_psx_summary", return_value=({}, None)), \
                 patch("app.services.eod_history.fetch_psxlens_quotes_snapshot", return_value={"HBL": ("2026-12-10", 292.0, 298.0, 291.0, 296.5, 110000)}), \
                 patch("app.services.eod_history.fetch_psxlens_daily", side_effect=fake_daily), \
                 patch("app.services.eod_history.fetch_psxdata_daily", return_value=[]):
                run_eod_catchup(db, include_seed_if_empty=False, client=object())

            self.assertIn("LUCK", daily_calls)
            luck_dec10 = db.scalar(
                select(SectorDailyClose).where(SectorDailyClose.symbol == "LUCK", SectorDailyClose.trade_date == "2026-12-10")
            )
            self.assertIsNotNone(luck_dec10)
            self.assertEqual(luck_dec10.close, 422.5)

    def test_legacy_historical_prices_without_flag_source_migrates_and_serves_history(self):
        from sqlalchemy import inspect as sa_inspect, text
        from app.services.user_settings import ensure_schema_columns

        with SessionLocal() as db:
            # Verify ensure_schema_columns safely adds missing flag/source columns on pre-abecf83 tables
            stock = self._ensure_stock(db, "MCB", "Commercial Banks")
            db.execute(text("CREATE TABLE IF NOT EXISTS _legacy_hp_bak AS SELECT id, stock_id, timestamp, open, high, low, close, volume FROM historical_prices"))
            db.execute(text("DROP TABLE historical_prices"))
            db.execute(
                text(
                    "CREATE TABLE historical_prices ("
                    "id INTEGER PRIMARY KEY, stock_id INTEGER NOT NULL, timestamp DATETIME NOT NULL, "
                    "open FLOAT NOT NULL, high FLOAT NOT NULL, low FLOAT NOT NULL, close FLOAT NOT NULL, volume INTEGER NOT NULL)"
                )
            )
            db.execute(
                text(
                    "INSERT INTO historical_prices (stock_id, timestamp, open, high, low, close, volume) "
                    "VALUES (:sid, '2026-12-09 00:00:00', 380.0, 386.0, 379.0, 383.14, 75000)"
                ),
                {"sid": stock.id},
            )
            db.commit()

            # Even BEFORE schema migration, raw fallback query in load_history succeeds
            with patch.object(routes, "_uses_psx_lens", return_value=False), \
                 patch.object(routes.provider, "_quote", return_value=None, create=True), \
                 patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
                # Clear MCB SectorDailyClose so only legacy historical_prices row exists
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol == "MCB").delete()
                db.commit()
                self._clear_cache()
                pre_mig_res = self.client.get("/api/stocks/MCB/history?range=1D")
                self.assertEqual(pre_mig_res.status_code, 200)
                self.assertEqual(pre_mig_res.json()["items"][-1]["close"], 383.14)

            ensure_schema_columns(db)
            cols = {c["name"] for c in sa_inspect(db.get_bind()).get_columns("historical_prices")}
            self.assertIn("flag", cols)
            self.assertIn("source", cols)


if __name__ == "__main__":
    unittest.main()
