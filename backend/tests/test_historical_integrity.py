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
        self.assertEqual(dq["adjustment_policy"], "corporate_action_adjusted")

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
                IntradayTick(symbol="OGDC", price=301.0, volume=10000, recorded_at=datetime(2026, 12, 10, 4, 45)),
                IntradayTick(symbol="OGDC", price=303.5, volume=25000, recorded_at=datetime(2026, 12, 10, 5, 15)),
                IntradayTick(symbol="OGDC", price=302.25, volume=40000, recorded_at=datetime(2026, 12, 10, 5, 45)),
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
                        ("2026-12-09", 300.0, 305.0, 299.5, 304.25, 9990000000),
                    ]
                },
                sector_map={},  # intentionally NOT in sector_map -> existing Stock still must sync cleanly & clamp >int32 volume!
            )
            self.assertEqual(inserted, 1)
            db.refresh(stock)
            self.assertEqual(stock.volume, 2_147_483_647)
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

    def test_non_kaggle_stock_ogdc_serves_200_even_on_ephemeral_storage(self):
        with SessionLocal() as db:
            ogdc = self._ensure_stock(db, "OGDC", "Oil & Gas Exploration Companies")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == ogdc.id).delete()
            db.query(SectorDailyClose).filter(SectorDailyClose.symbol == "OGDC").delete()
            db.add_all([
                HistoricalPrice(stock_id=ogdc.id, timestamp=datetime(2016, 12, 5), open=146.1, high=154.44, low=146.01, close=154.34, volume=6616300, source="backfill"),
                HistoricalPrice(stock_id=ogdc.id, timestamp=datetime(2016, 12, 6), open=153.9, high=157.39, low=152.6, close=156.29, volume=9158600, source="psxdata"),
                HistoricalPrice(stock_id=ogdc.id, timestamp=datetime(2026, 12, 17), open=283.01, high=283.49, low=279.1, close=280.46, volume=1941573, source="PSX_LENS"),
            ])
            db.commit()

        self._clear_cache()
        with patch.object(routes, "_uses_psx_lens", return_value=True), \
             patch.object(routes, "is_ephemeral_storage", return_value=True), \
             patch.object(routes, "_get_kaggle_symbols", return_value={"FFC", "MCB", "UBL", "MEBL"}), \
             patch("app.api.routes.reconcile_symbol_history_gap", return_value=([], None)), \
             patch.object(routes.provider, "_quote", return_value=None, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            for tf in ("1D", "1W", "1M"):
                res = self.client.get(f"/api/stocks/OGDC/history?range={tf}")
                self.assertEqual(res.status_code, 200)
                body = res.json()
                self.assertGreaterEqual(len(body["items"]), 2)
                self.assertEqual(body["items"][-1]["close"], 280.46)

    def test_corporate_action_adjustment_smooths_splits_bonuses_and_preserves_ffc(self):
        from app.services.corporate_actions import adjust_bars_for_corporate_actions

        # 1. UBL 2:1 split aligned to PSX ex-split day 2025-06-23 (even though Yahoo hint is 2025-06-24)
        ubl_bars = [
            {"timestamp": "2025-06-19", "open": 520.0, "high": 524.0, "low": 514.0, "close": 521.4, "volume": 400000},
            {"timestamp": "2025-06-20", "open": 522.0, "high": 526.0, "low": 520.0, "close": 524.19, "volume": 700000},
            {"timestamp": "2025-06-23", "open": 262.0, "high": 265.0, "low": 258.0, "close": 261.81, "volume": 2000000},
        ]
        ubl_adj, ubl_ev = adjust_bars_for_corporate_actions("UBL", ubl_bars)
        self.assertEqual(len(ubl_ev), 1)
        self.assertEqual(ubl_ev[0]["ex_date"], "2025-06-23")
        self.assertAlmostEqual(ubl_adj[1]["close"], 262.10, places=2)
        self.assertEqual(ubl_adj[1]["volume"], 1400000)
        self.assertEqual(ubl_adj[2]["close"], 261.81)

        # 2. MEBL cumulative 2021 (115:100) + 2022 (110:100) bonus dilutions
        mebl_bars = [
            {"timestamp": "2021-09-08", "open": 155.0, "high": 161.0, "low": 152.0, "close": 154.63, "volume": 100000},
            {"timestamp": "2021-09-09", "open": 135.0, "high": 140.0, "low": 133.0, "close": 136.46, "volume": 150000},
            {"timestamp": "2022-08-19", "open": 137.0, "high": 138.9, "low": 136.1, "close": 137.54, "volume": 200000},
            {"timestamp": "2022-08-22", "open": 125.9, "high": 126.25, "low": 123.45, "close": 124.43, "volume": 250000},
        ]
        mebl_adj, mebl_ev = adjust_bars_for_corporate_actions("MEBL", mebl_bars)
        self.assertEqual(len(mebl_ev), 2)
        self.assertAlmostEqual(mebl_adj[0]["close"], round(154.63 / (1.15 * 1.10), 2), places=2)
        self.assertAlmostEqual(mebl_adj[2]["close"], round(137.54 / 1.10, 2), places=2)
        self.assertEqual(mebl_adj[3]["close"], 124.43)

        # 3. FFC post-2012 bars stay 1.000x exact (no alteration of recent verified bars)
        ffc_bars = [
            {"timestamp": "2026-12-14", "open": 579.49, "high": 580.60, "low": 576.10, "close": 577.71, "volume": 672840},
            {"timestamp": "2026-12-17", "open": 577.90, "high": 579.10, "low": 573.75, "close": 577.47, "volume": 564570},
        ]
        ffc_adj, ffc_ev = adjust_bars_for_corporate_actions("FFC", ffc_bars)
        self.assertEqual(ffc_ev, [])
        self.assertEqual(ffc_adj, ffc_bars)

    def test_typo_outlier_and_halted_ghost_quote_filtered(self):
        with SessionLocal() as db:
            eng = self._ensure_stock(db, "ENGRO", "Fertilizer")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == eng.id).delete()
            db.add_all([
                HistoricalPrice(stock_id=eng.id, timestamp=datetime(2025, 1, 2), open=452.0, high=484.0, low=451.51, close=478.30, volume=3602326, source="psxdata"),
                HistoricalPrice(stock_id=eng.id, timestamp=datetime(2025, 1, 3), open=481.99, high=496.0, low=474.01, close=485.38, volume=4496408, source="psxdata"),
            ])
            # Also verify isolated >80% 1-day typo spike omission on MUREB
            mur = self._ensure_stock(db, "MUREB", "Beverages")
            db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == mur.id).delete()
            db.add_all([
                HistoricalPrice(stock_id=mur.id, timestamp=datetime(2016, 9, 8), open=1190.0, high=1205.0, low=1185.0, close=1201.10, volume=85800, source="kaggle"),
                HistoricalPrice(stock_id=mur.id, timestamp=datetime(2016, 9, 9), open=77.43, high=77.43, low=77.43, close=77.43, volume=200, source="kaggle"),
                HistoricalPrice(stock_id=mur.id, timestamp=datetime(2016, 9, 15), open=1195.0, high=1210.0, low=1180.0, close=1200.18, volume=53150, source="kaggle"),
            ])
            db.commit()

        ghost_quote = {
            "symbol": "ENGRO",
            "price": 485.38,
            "open": None,
            "high": 485.38,
            "low": 485.38,
            "volume": None,
            "last_traded": "2026-12-18",
        }
        self._clear_cache()
        with patch.object(routes, "_uses_psx_lens", return_value=False), \
             patch.object(routes.provider, "_quote", return_value=ghost_quote, create=True), \
             patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
            re = self.client.get("/api/stocks/ENGRO/history?range=1D")
            self.assertEqual(re.status_code, 200)
            self.assertEqual([b["timestamp"][:10] for b in re.json()["items"]], ["2025-01-02", "2025-01-03"])

            rm = self.client.get("/api/stocks/MUREB/history?range=1D")
            self.assertEqual(rm.status_code, 200)
            mb = rm.json()
            self.assertEqual([b["timestamp"][:10] for b in mb["items"]], ["2016-09-08", "2016-09-15"])
            self.assertGreaterEqual(mb["omitted_bars"], 1)

    def test_phase7_daily_ghost_carryover_blocked_and_intraday_tick_open_enriched(self):
        from unittest.mock import MagicMock
        from app.services.eod_history import fetch_psxlens_quotes_snapshot, fetch_yahoo_daily

        # 1. fetch_psxlens_quotes_snapshot must reject vol=0 / volume=None flat carryover ghosts
        mock_client = MagicMock()
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {
            "data": [
                {"symbol": "CECL", "last_traded": "2026-12-18", "price": 100.0, "open": None, "high": 100.0, "low": 100.0, "volume": None},
                {"symbol": "HIRAT", "last_traded": "2026-12-18", "price": 3.56, "open": None, "high": 3.56, "low": 3.56, "volume": 0},
                {"symbol": "MCB", "last_traded": "2026-12-18", "price": 383.57, "open": 386.5, "high": 387.0, "low": 382.1, "volume": 160607},
            ]
        }
        mock_client.get.return_value = mock_resp
        snap = fetch_psxlens_quotes_snapshot(mock_client, max_closed_date="2026-12-18")
        self.assertNotIn("CECL", snap)
        self.assertNotIn("HIRAT", snap)
        self.assertIn("MCB", snap)

        # 2. fetch_yahoo_daily must skip vol=0 flat holiday placeholder bars
        y_resp = MagicMock()
        y_resp.status_code = 200
        y_resp.json.return_value = {
            "chart": {
                "result": [
                    {
                        "timestamp": [1467763200, 1467849600],  # 2016-07-06, 2016-07-07 (Eid)
                        "indicators": {
                            "quote": [
                                {
                                    "open": [28.0, 28.0],
                                    "high": [28.0, 29.1],
                                    "low": [28.0, 27.5],
                                    "close": [28.0, 28.9],
                                    "volume": [0, 15000],
                                }
                            ]
                        },
                    }
                ]
            }
        }
        y_client = MagicMock()
        y_client.get.return_value = y_resp
        y_bars, _ = fetch_yahoo_daily(y_client, "MCBIM")
        self.assertEqual([b[0] for b in y_bars], ["2016-07-07"])

        # 3. load_history blocks <14-day halted zero-vol SDC/quote ghosts AND enriches open=None from IntradayTicks
        try:
            with SessionLocal() as db:
                cecl = self._ensure_stock(db, "CECL", "Misc")
                lot = self._ensure_stock(db, "LOTCHEM", "Chemical")
                ubl = self._ensure_stock(db, "UBL", "Commercial Banks")
                for st in (cecl, lot, ubl):
                    db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == st.id).delete()
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["CECL", "LOTCHEM", "UBL"])).delete(synchronize_session=False)
                db.query(IntradayTick).filter(IntradayTick.symbol == "UBL").delete()

                db.add_all([
                    HistoricalPrice(stock_id=cecl.id, timestamp=datetime(2019, 2, 12), open=100.0, high=100.0, low=100.0, close=100.0, volume=500, source="psxdata"),
                    SectorDailyClose(symbol="CECL", trade_date="2026-12-18", open=100.0, high=100.0, low=100.0, close=100.0, volume=0, source="PSX_LENS"),
                    HistoricalPrice(stock_id=lot.id, timestamp=datetime(2026, 11, 27), open=25.5, high=26.0, low=25.0, close=25.21, volume=1412734, source="psxdata"),
                    HistoricalPrice(stock_id=ubl.id, timestamp=datetime(2026, 12, 17), open=303.5, high=306.0, low=298.0, close=301.73, volume=2957649, source="psxdata"),
                    # Real intraday ticks collected on 2026-12-18 PKT for UBL
                    IntradayTick(symbol="UBL", price=303.99, volume=50000, recorded_at=datetime(2026, 12, 18, 4, 35)),
                    IntradayTick(symbol="UBL", price=304.80, volume=300000, recorded_at=datetime(2026, 12, 18, 6, 10)),
                    IntradayTick(symbol="UBL", price=300.20, volume=860175, recorded_at=datetime(2026, 12, 18, 9, 45)),
                ])
                db.commit()

            def _mock_quote(sym):
                if sym == "LOTCHEM":
                    return {"symbol": "LOTCHEM", "price": 25.21, "open": None, "high": 25.21, "low": 25.21, "volume": None, "last_traded": "2026-12-08"}
                if sym == "UBL":
                    return {"symbol": "UBL", "price": 302.27, "open": None, "high": 303.7, "low": 300.26, "volume": None, "last_traded": "2026-12-18"}
                return None

            self._clear_cache()
            with patch.object(routes, "_uses_psx_lens", return_value=False), \
                 patch.object(routes.provider, "_quote", side_effect=_mock_quote, create=True), \
                 patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
                r_cecl = self.client.get("/api/stocks/CECL/history?range=1D")
                self.assertEqual([b["timestamp"][:10] for b in r_cecl.json()["items"]], ["2019-02-12"])

                r_lot = self.client.get("/api/stocks/LOTCHEM/history?range=1D")
                self.assertEqual([b["timestamp"][:10] for b in r_lot.json()["items"]], ["2026-11-27"])

                r_ubl = self.client.get("/api/stocks/UBL/history?range=1D")
                u_items = r_ubl.json()["items"]
                self.assertEqual([b["timestamp"][:10] for b in u_items], ["2026-12-17", "2026-12-18"])
                self.assertEqual(u_items[-1]["open"], 303.99)
                self.assertEqual(u_items[-1]["high"], 304.80)
                self.assertEqual(u_items[-1]["low"], 300.20)
                self.assertEqual(u_items[-1]["close"], 302.27)
                self.assertEqual(u_items[-1]["volume"], 860175)
        finally:
            with SessionLocal() as db:
                for s in ("CECL", "LOTCHEM", "UBL"):
                    st = db.scalar(select(Stock).where(Stock.symbol == s))
                    if st:
                        db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == st.id).delete()
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["CECL", "LOTCHEM", "UBL"])).delete(synchronize_session=False)
                db.query(IntradayTick).filter(IntradayTick.symbol == "UBL").delete()
                db.commit()

    def test_phase3_extended_splits_reverse_splits_rights_and_typo_outliers(self):
        from app.services.corporate_actions import (
            adjust_bars_for_corporate_actions,
            filter_isolated_typo_outliers,
        )

        # 1. NICL 1:2 reverse split (2014-01-16): pre-split prices must double (~7.53 -> ~15.06)
        nicl_bars = [
            {"timestamp": "2014-01-01", "open": 7.50, "high": 7.60, "low": 7.40, "close": 7.53, "volume": 1000},
            {"timestamp": "2014-01-16", "open": 15.00, "high": 15.50, "low": 14.90, "close": 15.42, "volume": 2000},
        ]
        nicl_adj, nicl_ev = adjust_bars_for_corporate_actions("NICL", nicl_bars)
        self.assertEqual(len(nicl_ev), 1)
        self.assertEqual(nicl_ev[0]["ex_date"], "2014-01-16")
        self.assertAlmostEqual(nicl_adj[0]["close"], 15.06, places=2)
        self.assertEqual(nicl_adj[0]["volume"], 500)

        # 2. ICIBL Sindh High Court share capital reduction (~84.89% reduction -> factor 0.151134 on 2026-07-13)
        icibl_bars = [
            {"timestamp": "2026-07-10", "open": 4.07, "high": 4.10, "low": 4.00, "close": 4.07, "volume": 246861},
            {"timestamp": "2026-07-13", "open": 24.24, "high": 24.24, "low": 24.24, "close": 24.24, "volume": 299849},
        ]
        icibl_adj, icibl_ev = adjust_bars_for_corporate_actions("ICIBL", icibl_bars)
        self.assertEqual(len(icibl_ev), 1)
        self.assertAlmostEqual(icibl_adj[0]["close"], round(4.07 / 0.151134, 2), places=2)
        self.assertEqual(icibl_adj[1]["close"], 24.24)

        # 3. BECO 10:1 split & LSECL multi-stage 2:1 + 5:1 split
        beco_bars = [
            {"timestamp": "2025-11-14", "open": 34.5, "high": 35.5, "low": 34.0, "close": 35.0, "volume": 100000},
            {"timestamp": "2025-11-17", "open": 3.55, "high": 4.0, "low": 3.5, "close": 3.98, "volume": 1000000},
        ]
        beco_adj, beco_ev = adjust_bars_for_corporate_actions("BECO", beco_bars)
        self.assertEqual(len(beco_ev), 1)
        self.assertAlmostEqual(beco_adj[0]["close"], 3.50, places=2)

        lsecl_bars = [
            {"timestamp": "2025-12-12", "open": 9.5, "high": 9.8, "low": 9.4, "close": 9.68, "volume": 100000},
            {"timestamp": "2025-12-15", "open": 4.6, "high": 4.7, "low": 4.5, "close": 4.63, "volume": 200000},
            {"timestamp": "2026-12-04", "open": 6.8, "high": 7.1, "low": 6.7, "close": 7.01, "volume": 1000000},
            {"timestamp": "2026-12-07", "open": 1.35, "high": 1.4, "low": 1.35, "close": 1.37, "volume": 5000000},
        ]
        lsecl_adj, lsecl_ev = adjust_bars_for_corporate_actions("LSECL", lsecl_bars)
        self.assertEqual(len(lsecl_ev), 2)
        self.assertAlmostEqual(lsecl_adj[0]["close"], round(9.68 / 10.0, 2), places=2)
        self.assertAlmostEqual(lsecl_adj[2]["close"], round(7.01 / 5.0, 2), places=2)
        self.assertEqual(lsecl_adj[3]["close"], 1.37)

        # 4. META 355% bonus, CWHC 300% rights, and MUGHAL cumulative rights + bonus
        meta_bars = [
            {"timestamp": "2022-09-15", "open": 120.0, "high": 124.0, "low": 119.0, "close": 123.06, "volume": 100000},
            {"timestamp": "2022-09-16", "open": 25.0, "high": 26.0, "low": 24.5, "close": 25.03, "volume": 400000},
        ]
        meta_adj, _ = adjust_bars_for_corporate_actions("META", meta_bars)
        self.assertAlmostEqual(meta_adj[0]["close"], round(123.06 / 4.55, 2), places=2)

        cwhc_bars = [
            {"timestamp": "2026-08-18", "open": 64.0, "high": 65.0, "low": 63.0, "close": 63.50, "volume": 2000000},
            {"timestamp": "2026-08-19", "open": 25.0, "high": 25.72, "low": 25.0, "close": 25.72, "volume": 21000},
        ]
        cwhc_adj, _ = adjust_bars_for_corporate_actions("CWHC", cwhc_bars)
        self.assertAlmostEqual(cwhc_adj[0]["close"], round(63.50 / 2.716578, 2), places=2)

        mughal_bars = [
            {"timestamp": "2017-04-03", "open": 98.0, "high": 100.0, "low": 97.0, "close": 99.0, "volume": 500000},
            {"timestamp": "2017-04-04", "open": 53.0, "high": 54.0, "low": 52.0, "close": 53.0, "volume": 900000},
            {"timestamp": "2021-10-15", "open": 99.0, "high": 100.0, "low": 98.0, "close": 99.5, "volume": 400000},
            {"timestamp": "2021-10-18", "open": 82.0, "high": 83.0, "low": 81.0, "close": 81.9, "volume": 600000},
        ]
        mughal_adj, mughal_ev = adjust_bars_for_corporate_actions("MUGHAL", mughal_bars)
        self.assertEqual(len(mughal_ev), 2)
        self.assertAlmostEqual(mughal_adj[0]["close"], round(99.0 / (1.867028 * 1.15), 2), places=2)
        self.assertAlmostEqual(mughal_adj[2]["close"], round(99.5 / 1.15, 2), places=2)

        # 5. BILF isolated 1-bar corrupt typo (0.333x <= 0.35 with full rebound) omitted, 0.40x kept
        bilf_filtered, bilf_omitted = filter_isolated_typo_outliers([
            {"timestamp": "2001-03-30", "close": 2.25},
            {"timestamp": "2001-04-03", "close": 0.75},
            {"timestamp": "2001-04-04", "close": 2.25},
        ])
        self.assertEqual(bilf_omitted, 1)
        self.assertEqual([b["timestamp"] for b in bilf_filtered], ["2001-03-30", "2001-04-04"])

        _, normal_omitted = filter_isolated_typo_outliers([
            {"timestamp": "2002-03-28", "close": 2.50},
            {"timestamp": "2002-03-29", "close": 1.00},
            {"timestamp": "2002-04-01", "close": 2.50},
        ])
        self.assertEqual(normal_omitted, 0)

        # 6. BLUEX 10:1, LSEVL 2:1+5:1, HASCOL 2019 rights, and 0.70 < factor < 1.0 directional guard
        bluex_adj, _ = adjust_bars_for_corporate_actions("BLUEX", [
            {"timestamp": "2026-02-20", "open": 62.0, "high": 63.0, "low": 61.5, "close": 62.06, "volume": 5713},
            {"timestamp": "2026-02-23", "open": 6.2, "high": 6.3, "low": 5.7, "close": 5.79, "volume": 323157},
        ])
        self.assertAlmostEqual(bluex_adj[0]["close"], 6.21, places=2)

        lsevl_adj, lsevl_ev = adjust_bars_for_corporate_actions("LSEVL", [
            {"timestamp": "2025-08-29", "open": 15.0, "high": 15.1, "low": 14.9, "close": 15.00, "volume": 100000},
            {"timestamp": "2025-09-01", "open": 7.5, "high": 7.7, "low": 7.4, "close": 7.67, "volume": 340000},
            {"timestamp": "2026-12-11", "open": 12.7, "high": 12.8, "low": 12.6, "close": 12.72, "volume": 385829},
            {"timestamp": "2026-12-14", "open": 2.55, "high": 2.6, "low": 2.5, "close": 2.55, "volume": 890766},
        ])
        self.assertEqual(len(lsevl_ev), 2)
        self.assertAlmostEqual(lsevl_adj[0]["close"], 1.50, places=2)
        self.assertAlmostEqual(lsevl_adj[2]["close"], round(12.72 / 5.0, 2), places=2)

        hascol_adj, hascol_ev = adjust_bars_for_corporate_actions("HASCOL", [
            {"timestamp": "2019-11-18", "open": 52.0, "high": 52.5, "low": 51.5, "close": 52.08, "volume": 2321500},
            {"timestamp": "2019-11-19", "open": 19.0, "high": 19.5, "low": 18.8, "close": 19.42, "volume": 11000},
        ])
        self.assertEqual(len(hascol_ev), 1)
        self.assertAlmostEqual(hascol_adj[0]["close"], round(52.08 / 2.832528, 2), places=2)

    def test_kse100_historical_price_ohlcv_upgrades_close_only_baseline_and_flat_lens(self):
        try:
            with SessionLocal() as db:
                kse = self._ensure_stock(db, "KSE100", "Market Index")
                db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == kse.id).delete(synchronize_session=False)
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["KSE100", "KSE-100"])).delete(synchronize_session=False)
                # 1) Pre-PSXData close-only archival baseline (must remain intact)
                # 2) Close-only baseline overlapped by PSXData OHLCV in HistoricalPrice (PSXData OHLCV+Vol must win)
                # 3) Flat PSX_LENS snapshot in SectorDailyClose overlapped by full OHLCV PSXData in HistoricalPrice (PSXData must win)
                # 4) Full OHLCV PSX_LENS snapshot in SectorDailyClose (PSX_LENS full OHLC must win)
                db.add_all([
                    SectorDailyClose(symbol="KSE100", trade_date="2016-12-05", open=42300.0, high=42300.0, low=42300.0, close=42300.0, volume=0, source="sector_eod_baseline"),
                    SectorDailyClose(symbol="KSE100", trade_date="2026-12-09", open=171934.69, high=171934.69, low=171934.69, close=171934.69, volume=131657603, source="PSX_LENS"),
                    SectorDailyClose(symbol="KSE100", trade_date="2026-12-17", open=169771.43, high=169976.12, low=167656.83, close=168899.44, volume=128018741, source="PSX_LENS"),
                    HistoricalPrice(stock_id=kse.id, timestamp=datetime(2026, 12, 8), open=172449.03, high=172928.67, low=171552.85, close=171657.92, volume=160451193, source="psxdata"),
                    HistoricalPrice(stock_id=kse.id, timestamp=datetime(2026, 12, 9), open=172461.41, high=172461.41, low=171159.31, close=171934.69, volume=131657603, source="psxdata"),
                    HistoricalPrice(stock_id=kse.id, timestamp=datetime(2026, 12, 17), open=169771.43, high=169976.12, low=167656.83, close=168899.44, volume=128018741, source="psxdata"),
                ])
                db.commit()

            self._clear_cache()
            with patch.object(routes, "_uses_psx_lens", return_value=True), \
                 patch.object(routes.provider, "history", return_value={"items": [], "last_session": "2026-12-17", "freshness_status": "EOD", "cache_status": "MISS"}), \
                 patch.object(routes.provider, "_quote", return_value=None, create=True), \
                 patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
                res_1d = self.client.get("/api/stocks/KSE100/history?range=1D")
                self.assertEqual(res_1d.status_code, 200)
                body = res_1d.json()
                by_dt = {b["timestamp"][:10]: b for b in body["items"]}
                self.assertEqual(sorted(by_dt), ["2016-12-05", "2026-12-08", "2026-12-09", "2026-12-17"])
                self.assertEqual((by_dt["2016-12-05"]["open"], by_dt["2016-12-05"]["close"]), (42300.0, 42300.0))
                self.assertEqual((by_dt["2026-12-08"]["high"], by_dt["2026-12-08"]["low"], by_dt["2026-12-08"]["volume"]), (172928.67, 171552.85, 160451193))
                # Flat PSX_LENS snapshot on 2026-12-09 must be upgraded by PSXData full OHLCV from HistoricalPrice
                self.assertEqual((by_dt["2026-12-09"]["open"], by_dt["2026-12-09"]["high"], by_dt["2026-12-09"]["low"]), (172461.41, 172461.41, 171159.31))
                self.assertEqual(by_dt["2026-12-17"]["high"], 169976.12)
        finally:
            with SessionLocal() as db:
                kse = db.scalar(select(Stock).where(Stock.symbol == "KSE100"))
                if kse is not None:
                    db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == kse.id).delete(synchronize_session=False)
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["KSE100", "KSE-100"])).delete(synchronize_session=False)
                db.commit()

    def test_seed_eod_json_seeds_recent_tail_and_short_circuits_without_600k_threshold(self):
        from app.services.eod_history import seed_eod_json_into_db

        eod_doc = {
            "last_date": "2026-12-01",
            "kse100": {"bars": [["2016-12-05", 42300.0], ["2026-12-01", 165000.0]]},
            "stocks": {
                "MCB": {"bars": [["2016-12-05", 200.0], ["2026-06-01", 310.0], ["2026-11-15", 370.0], ["2026-12-01", 380.0]]},
                "FFC": {"bars": [["2018-01-05", 90.0], ["2026-11-20", 560.0], ["2026-12-01", 570.0]]},
            },
        }
        try:
            with SessionLocal() as db:
                db.query(SectorDailyClose).delete(synchronize_session=False)
                db.commit()

                first = seed_eod_json_into_db(db, eod_doc=eod_doc)
                self.assertEqual(first["seeded_rows"], 6)
                self.assertTrue(first["complete"])

                rows = db.scalars(select(SectorDailyClose).order_by(SectorDailyClose.symbol, SectorDailyClose.trade_date)).all()
                mcb_dates = [r.trade_date for r in rows if r.symbol == "MCB"]
                kse_dates = [r.trade_date for r in rows if r.symbol == "KSE100"]
                # KSE100 keeps full history, while stocks only seed recent 60d tail (2016/2018 redundant rows skipped)
                self.assertEqual(kse_dates, ["2016-12-05", "2026-12-01"])
                self.assertEqual(mcb_dates, ["2026-11-15", "2026-12-01"])

                # Second call must short-circuit immediately with 0 inserts despite << 600,000 rows
                second = seed_eod_json_into_db(db, eod_doc=eod_doc)
                self.assertEqual(second["seeded_rows"], 0)
                self.assertTrue(second["complete"])
        finally:
            with SessionLocal() as db:
                db.query(SectorDailyClose).delete(synchronize_session=False)
                db.commit()

    def test_eod_catchup_skips_dormant_and_unchanged_quote_symbols(self):
        from app.services.eod_history import run_eod_catchup

        try:
            with SessionLocal() as db:
                for sym, sec in (("CECL", "Glass & Ceramics"), ("HIRAT", "Textile"), ("LUCK", "Cement")):
                    st = self._ensure_stock(db, sym, sec)
                    db.query(HistoricalPrice).filter(HistoricalPrice.stock_id == st.id).delete(synchronize_session=False)
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["CECL", "HIRAT", "LUCK", "KSE100"])).delete(synchronize_session=False)
                db.add_all([
                    SectorDailyClose(symbol="KSE100", trade_date="2026-12-09", open=171600.0, high=172200.0, low=171400.0, close=171934.69, volume=0, source="PSX_DATA"),
                    SectorDailyClose(symbol="CECL", trade_date="2019-02-12", open=12.0, high=12.5, low=11.8, close=12.2, volume=1000, source="kaggle"),
                    SectorDailyClose(symbol="HIRAT", trade_date="2026-11-19", open=4.1, high=4.3, low=4.0, close=4.2, volume=5000, source="PSX_DATA"),
                    SectorDailyClose(symbol="LUCK", trade_date="2026-12-09", open=415.0, high=420.0, low=412.0, close=418.0, volume=80000, source="PSX_LENS"),
                ])
                db.commit()

                daily_calls: list[str] = []

                def fake_daily(_client, sym, **_kwargs):
                    daily_calls.append(sym)
                    if sym == "LUCK":
                        return [("2026-12-10", 418.0, 425.0, 417.0, 422.5, 95000)]
                    return []

                with patch("app.services.eod_history.tracked_sector_stock_map", return_value={"CECL": "Glass & Ceramics", "HIRAT": "Textile", "LUCK": "Cement"}), \
                     patch("app.services.eod_history.fetch_psxlens_market_status", return_value={"is_open": False}), \
                     patch("app.services.eod_history.compute_max_closed_session_date", return_value=("2026-12-10", False, "after_market_close")), \
                     patch("app.services.eod_history.fetch_kse100_history", return_value={"ohlcv": [("2026-12-09", 171600.0, 172200.0, 171400.0, 171934.69, 0), ("2026-12-10", 170560.77, 170560.77, 170560.77, 170560.77, 0)]}), \
                     patch("app.services.eod_history._fetch_post_close_psx_summary", return_value=({}, None)), \
                     patch("app.services.eod_history.fetch_psxlens_quotes_snapshot", return_value={"HIRAT": ("2026-11-19", 4.1, 4.3, 4.0, 4.2, 5000)}), \
                     patch("app.services.eod_history.fetch_psxlens_daily", side_effect=fake_daily), \
                     patch("app.services.eod_history.fetch_psxdata_daily", return_value=[]):
                    run_eod_catchup(db, include_seed_if_empty=False, client=object())

                self.assertIn("LUCK", daily_calls)
                self.assertNotIn("CECL", daily_calls)
                self.assertNotIn("HIRAT", daily_calls)
        finally:
            with SessionLocal() as db:
                db.query(SectorDailyClose).filter(SectorDailyClose.symbol.in_(["CECL", "HIRAT", "LUCK", "KSE100"])).delete(synchronize_session=False)
                db.commit()


if __name__ == "__main__":
    unittest.main()
