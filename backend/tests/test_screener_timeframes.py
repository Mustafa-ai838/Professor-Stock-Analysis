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
        cls.prev_mode = os.environ.get("DATA_PROVIDER")
        os.environ["DATA_PROVIDER"] = "demo"
        db_url = f"sqlite:///{os.path.join(cls.temp_dir.name, 'screener_test.db')}"

        from app.api import routes
        from app.api.routes import get_db, initialize_database
        from app.database.base import Base
        from app.main import app
        from app.services.market_data import DemoMarketDataProvider

        cls.routes_mod = routes
        cls.prev_route_provider = routes.provider
        routes.provider = DemoMarketDataProvider()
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
        cls.routes_mod.provider = cls.prev_route_provider
        cls.engine.dispose()
        if cls.prev_mode is None:
            os.environ.pop("DATA_PROVIDER", None)
        else:
            os.environ["DATA_PROVIDER"] = cls.prev_mode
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

        # Reverse split (+1600% consolidation) must adjust backwards cleanly instead of inflating RSI
        rev_bars = []
        r_price = 5.0
        for m in range(20):
            dt = f"{2025 + (m // 12):04d}-{(m % 12) + 1:02d}-15"
            if m == 15:
                r_price = r_price * 15.0  # 1:15 consolidation (+1400%)
            else:
                r_price = r_price * (0.97 if m >= 16 else 1.01)
            rev_bars.append({"date": dt, "close": round(r_price, 2), "volume": 10000})
        rev_metrics = _compute_symbol_timeframes(rev_bars, r_price * 0.98, -1.0, -1.0, 10000, "2026-12-02")
        self.assertIsNotNone(rev_metrics["rsi_monthly"])
        self.assertLess(rev_metrics["rsi_monthly"], 60.0)

    def test_baseline_covers_engroh_and_survives_upstream_price_outage(self):
        from app.services import screener_enrichment as se

        long_map = se._load_long_eod_stocks()
        for sym in ("ENGROH", "FFC", "TSML", "SAPT", "PRWM", "HABSM", "PNSC"):
            self.assertIn(sym, long_map)
            self.assertGreaterEqual(len(long_map[sym]), 1000)

        # Simulate cold /tmp cache + total failure of /v1/prices (HTTP 503/timeout): must still compute from baseline!
        se._memory_tf_cache = None
        se._live_metrics_memo.clear()
        orig_client = se._client

        class FailingClient:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, *args, **kwargs):
                raise RuntimeError("Simulated PSX Lens /v1/prices outage")

        se._client = lambda *a, **kw: FailingClient()
        try:
            stocks = [
                {
                    "symbol": sym,
                    "price": long_map[sym][-1][1],
                    "change": 0.5,
                    "change_pct": 0.4,
                    "volume": 100000,
                    "last_traded": long_map[sym][-1][0],
                }
                for sym in ("ENGROH", "FFC", "TSML", "SAPT", "PRWM", "HABSM", "PNSC")
            ]
            # Even with future target session gap forcing /v1/prices attempt, fallback must return full RSI metrics
            db_recent = {"ENGROH": [("2099-01-02", long_map["ENGROH"][-1][1], 500000)]}
            metrics = se.get_timeframe_metrics_map(stocks, blocking=True, db_recent=db_recent)
            for sym in ("ENGROH", "FFC", "TSML", "SAPT", "PRWM", "HABSM", "PNSC"):
                self.assertIn(sym, metrics)
                self.assertIsNotNone(metrics[sym]["rsi_daily"])
                self.assertIsNotNone(metrics[sym]["rsi_weekly"])
                self.assertIsNotNone(metrics[sym]["rsi_monthly"])
            # Long history ENGROH should converge around ~66.9, never truncated ~57.5
            self.assertGreater(metrics["ENGROH"]["rsi_monthly"], 64.0)
        finally:
            se._client = orig_client
            se._memory_tf_cache = None

    def test_normalize_stocks_rescues_missing_screener_prices_and_filters_non_equities(self):
        from app.services.psx_provider import PSXLensProviderAdapter

        psx_html = """
        <html><body>
        <h4>Market Summary</h4><p>2026-12-09 16:00:00</p>
        <table>
          <tr><th colspan="8">SUGAR &amp; ALLIED INDUSTRIES</th></tr>
          <tr><td data-srip="TSML">Tandlianwala Sugar</td><td>620.67</td><td>620.67</td><td>632.00</td><td>604.00</td><td>620.96</td><td>0.29</td><td>195</td></tr>
          <tr><th colspan="8">TEXTILE WEAVING</th></tr>
          <tr><td data-srip="PRWM">Prosperity Weaving</td><td>103.84</td><td>114.22</td><td>114.22</td><td>104.00</td><td>114.22</td><td>10.38</td><td>50000</td></tr>
          <tr><th colspan="8">FERTILIZER</th></tr>
          <tr><td data-srip="FFC">Fauji Fertilizer</td><td>577.51</td><td>578.00</td><td>581.45</td><td>576.01</td><td>579.48</td><td>1.97</td><td>851093</td></tr>
          <tr><td data-srip="FFC-DEC">FFC Future</td><td>580.00</td><td>580.00</td><td>580.00</td><td>580.00</td><td>580.00</td><td>0.00</td><td>100</td></tr>
        </table>
        </body></html>
        """
        parsed_psx = PSXLensProviderAdapter._parse_psx_summary_html(psx_html, "2026-12-09", "2026-12-09T16:05:00+05:00")
        self.assertEqual(parsed_psx["quotes"]["TSML"]["sector"], "SUGAR & ALLIED INDUSTRIES")
        self.assertEqual(parsed_psx["quotes"]["PRWM"]["sector"], "TEXTILE WEAVING")

        summary = {
            "sectors": [
                {"name": "FERTILIZER", "rows": [{"symbol": "FFC", "close": 579.48, "change": 1.97, "change_pct": 0.34, "volume": 851093, "ldcp": 577.51}]},
            ]
        }
        screener = {
            "matches": [
                {"symbol": "FFC", "name": "Fauji Fertilizer", "sector": "FERTILIZER", "price": 579.48, "daily_change_pct": 0.34, "last_traded": "2026-12-09"},
                {"symbol": "TSML", "name": "Tandlianwala Sugar", "sector": "SUGAR & ALLIED INDUSTRIES", "price": None, "last_traded": None},
                {"symbol": "PRWM", "name": "Prosperity Weaving", "sector": None, "price": None, "last_traded": None},
                {"symbol": "KSTM", "name": "Khalid Siraj", "sector": "TEXTILE SPINNING", "price": 16.86, "daily_change_pct": -5.76, "last_traded": "2026-12-08"},
                {"symbol": "P05VRR280629", "name": "5 Year Variable Rate", "sector": None, "price": 108.87, "daily_change_pct": 0.1},
                {"symbol": "AKBLTFC6", "name": "Askari Bank TFC", "sector": None, "price": 100.0, "daily_change_pct": 0.0},
                {"symbol": "ILTM", "name": "Halted Legacy Shell", "sector": "TEXTILE", "price": None, "last_traded": None},
                {"symbol": "TPLI", "name": "Stale Inactive Insurer", "sector": "INSURANCE", "price": None, "last_traded": None},
            ]
        }
        baseline_quotes = {
            "KSTM": {"price": 17.83, "previous_close": 16.86, "change": 0.97, "change_pct": 5.75, "last_traded": "2026-12-09"},
            "ILTM": {"price": 2400.0, "previous_close": 2400.0, "change": 0.0, "change_pct": 0.0, "last_traded": "2021-06-24"},
            "TPLI": {"price": 97.08, "previous_close": 100.01, "change": -2.93, "change_pct": -2.93, "last_traded": "2026-11-12"},
        }
        rows = PSXLensProviderAdapter._normalize_stocks(
            summary,
            screener,
            "2026-12-09T16:05:00+05:00",
            quotes_payload={"data": [{"symbol": "HBLTETF", "price": 20.0, "trading_status": "trading"}, {"symbol": "FFC-DEC", "price": 580.0, "trading_status": "trading"}]},
            psx_summary=parsed_psx,
            baseline_quotes=baseline_quotes,
        )
        by_sym = {r["symbol"]: r for r in rows}
        self.assertIn("TSML", by_sym)
        self.assertEqual(by_sym["TSML"]["price"], 620.96)
        self.assertIn("PRWM", by_sym)
        self.assertEqual(by_sym["PRWM"]["sector"], "TEXTILE WEAVING")
        self.assertIn("FFC", by_sym)
        self.assertNotIn("P05VRR280629", by_sym)
        self.assertNotIn("AKBLTFC6", by_sym)
        self.assertNotIn("ILTM", by_sym)
        self.assertNotIn("TPLI", by_sym)
        self.assertNotIn("HBLTETF", by_sym)
        self.assertNotIn("FFC-DEC", by_sym)
        self.assertEqual(len(rows), len(by_sym))

    def test_all_seven_rsi_filter_combinations_and_sorting_psx_lens(self):
        from datetime import timezone as _tz
        from app.services.cache import CacheResult
        from app.services.config import MarketDataConfig
        from app.services.psx_provider import PSXLensProviderAdapter
        from app.services import screener_enrichment as se

        se._memory_tf_cache = None
        se._live_metrics_memo.clear()
        long_map = se._load_long_eod_stocks()
        sample_syms = [
            ("FFC", "FERTILIZER"),
            ("ENGROH", "INV. BANKS / INV. COS. / SECURITIES COS."),
            ("TSML", "SUGAR & ALLIED INDUSTRIES"),
            ("SAPT", "TEXTILE COMPOSITE"),
            ("PRWM", "TEXTILE WEAVING"),
            ("HABSM", "SUGAR & ALLIED INDUSTRIES"),
            ("PNSC", "TRANSPORT"),
            ("HICL", "INSURANCE"),
            ("BML", "COMMERCIAL BANKS"),
            ("OGDC", "OIL & GAS EXPLORATION COMPANIES"),
            ("HBL", "COMMERCIAL BANKS"),
            ("LUCK", "CEMENT"),
        ]
        sample_rows = [
            {
                "symbol": sym,
                "name": sym,
                "sector": sec,
                "gics_sector": "Materials",
                "price": long_map[sym][-1][1],
                "change": 0.5,
                "change_pct": 0.3,
                "volume": 100000 + idx * 1000,
                "market_cap": 1000000000.0,
                "dividend_yield": 3.0,
                "pe_ratio": 10.0,
                "high_52w": long_map[sym][-1][1] * 1.1,
                "low_52w": long_map[sym][-1][1] * 0.7,
                "open": long_map[sym][-1][1],
                "high": long_map[sym][-1][1],
                "low": long_map[sym][-1][1],
                "previous_close": long_map[sym][-2][1],
                "latest_dividend": 5.0,
                "dividend_status": "paid_last_12m",
                "ex_dividend": False,
                "last_traded": long_map[sym][-1][0],
                "updated_at": "2026-12-09T16:00:00+05:00",
                "data_source": "PSX_LENS",
            }
            for idx, (sym, sec) in enumerate(sample_syms)
        ]

        cfg = MarketDataConfig(
            frontend_poll_interval=60,
            quote_cache_ttl=45,
            freshness_cache_ttl=60,
            historical_cache_ttl=30,
            dividend_cache_ttl=86400,
            financial_cache_ttl=86400,
            sector_cache_ttl=3600,
            api_timeout=5.0,
            max_retries=1,
        )

        class StubHttp:
            pass

        adapter = PSXLensProviderAdapter(http_client=StubHttp(), config=cfg)
        fake_bundle = {
            "stocks": sample_rows,
            "freshness": {"datasets": {"dividends": {"status": "fresh"}}},
            "last_updated": "2026-12-09T16:00:00+05:00",
            "freshness_status": "DELAYED",
            "cache_status": "HIT",
        }
        adapter._market_bundle = lambda: fake_bundle
        adapter._cached_payload = lambda *a, **kw: ({}, CacheResult(value={}, cache_status="HIT", freshness_status="FRESH", last_updated="2026-12-09T16:00:00+05:00"))

        combos = [
            {"min_rsi_daily": 60},
            {"min_rsi_weekly": 60},
            {"min_rsi_monthly": 60},
            {"min_rsi_daily": 60, "min_rsi_weekly": 60},
            {"min_rsi_daily": 60, "min_rsi_monthly": 60},
            {"min_rsi_weekly": 60, "min_rsi_monthly": 60},
            {"min_rsi_daily": 60, "min_rsi_weekly": 60, "min_rsi_monthly": 60},
        ]
        # Avoid remote corporate network calls in unit test
        orig_corp = se.enrich_corporate_slice
        orig_client = se._client
        se.enrich_corporate_slice = lambda target_stocks, cal=None, skip_network=False: {}

        class OfflineClient:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def get(self, *args, **kwargs):
                raise RuntimeError("offline")

        se._client = lambda *a, **kw: OfflineClient()
        try:
            all_res = adapter.screen({"timeframe": "daily", "page": 1, "page_size": 50, "sort_by": "rsi_daily", "order": "desc"})
            self.assertEqual(all_res["total"], len(sample_rows))
            w_res = adapter.screen({"timeframe": "weekly", "page": 1, "page_size": 50, "sort_by": "rsi_weekly", "order": "desc"})
            m_res = adapter.screen({"timeframe": "monthly", "page": 1, "page_size": 50, "sort_by": "rsi_monthly", "order": "desc"})
            d_vol_by_sym = {x["symbol"]: x["volume"] for x in all_res["items"]}
            w_vol_by_sym = {x["symbol"]: x["volume"] for x in w_res["items"]}
            m_vol_by_sym = {x["symbol"]: x["volume"] for x in m_res["items"]}
            for sym_v in ("FFC", "ENGROH"):
                if (d_vol_by_sym.get(sym_v) or 0) > 0 and (w_vol_by_sym.get(sym_v) or 0) > 0:
                    self.assertGreaterEqual(w_vol_by_sym[sym_v], d_vol_by_sym[sym_v])
                    self.assertGreaterEqual(m_vol_by_sym[sym_v] or 0, w_vol_by_sym[sym_v])
            for f in combos:
                res = adapter.screen({"timeframe": "daily", "page": 1, "page_size": 50, "sort_by": "rsi_daily", "order": "desc", **f})
                items = res["items"]
                self.assertEqual(res["total"], len(items))
                self.assertEqual(len(items), len({x["symbol"] for x in items}))
                for row in items:
                    if "min_rsi_daily" in f:
                        self.assertGreaterEqual(row["rsi_daily"], 60)
                    if "min_rsi_weekly" in f:
                        self.assertGreaterEqual(row["rsi_weekly"], 60)
                    if "min_rsi_monthly" in f:
                        self.assertGreaterEqual(row["rsi_monthly"], 60)
                if "min_rsi_daily" in f and "min_rsi_weekly" in f and "min_rsi_monthly" in f:
                    matched_syms = {x["symbol"] for x in items}
                    for must_match in ("FFC", "ENGROH", "TSML", "SAPT", "PRWM", "HABSM", "PNSC", "HICL"):
                        self.assertIn(must_match, matched_syms)
                    self.assertNotIn("BML", matched_syms)
            # Also verify non-60 RSI thresholds (50 and 70) work monotonically
            r50 = adapter.screen({"timeframe": "daily", "min_rsi_daily": 50, "min_rsi_weekly": 50, "min_rsi_monthly": 50, "page_size": 50})
            r70 = adapter.screen({"timeframe": "daily", "min_rsi_daily": 70, "min_rsi_weekly": 70, "min_rsi_monthly": 70, "page_size": 50})
            self.assertGreaterEqual(r50["total"], r70["total"])
            for row in r50["items"]:
                self.assertGreaterEqual(row["rsi_daily"], 50)
                self.assertGreaterEqual(row["rsi_weekly"], 50)
                self.assertGreaterEqual(row["rsi_monthly"], 50)
            for row in r70["items"]:
                self.assertGreaterEqual(row["rsi_daily"], 70)
                self.assertGreaterEqual(row["rsi_weekly"], 70)
                self.assertGreaterEqual(row["rsi_monthly"], 70)
        finally:
            se.enrich_corporate_slice = orig_corp
            se._client = orig_client
            se._memory_tf_cache = None

    def test_demo_screener_all_seven_rsi_combinations_and_sorting(self):
        unfiltered = self.client.get("/api/screener", params={"timeframe": "daily"}).json()
        self.assertEqual(unfiltered["total"], len(unfiltered["items"]))
        self.assertEqual(unfiltered["total"], len({x["symbol"] for x in unfiltered["items"]}))
        combos = [
            {"min_rsi_daily": 40},
            {"min_rsi_weekly": 40},
            {"min_rsi_monthly": 40},
            {"min_rsi_daily": 40, "min_rsi_weekly": 40},
            {"min_rsi_daily": 40, "min_rsi_monthly": 40},
            {"min_rsi_weekly": 40, "min_rsi_monthly": 40},
            {"min_rsi_daily": 40, "min_rsi_weekly": 40, "min_rsi_monthly": 40},
        ]
        for extra in combos:
            for order in ("desc", "asc"):
                resp = self.client.get("/api/screener", params={"timeframe": "daily", "sort_by": "rsi_daily", "order": order, **extra})
                self.assertEqual(resp.status_code, 200)
                body = resp.json()
                self.assertEqual(body["total"], len(body["items"]))
                syms = [x["symbol"] for x in body["items"]]
                self.assertEqual(len(syms), len(set(syms)))
                rsis = [x["rsi_daily"] for x in body["items"] if x.get("rsi_daily") is not None]
                self.assertEqual(rsis, sorted(rsis, reverse=(order == "desc")))
                for row in body["items"]:
                    if "min_rsi_daily" in extra:
                        self.assertGreaterEqual(row["rsi_daily"], 40)
                    if "min_rsi_weekly" in extra:
                        self.assertGreaterEqual(row["rsi_weekly"], 40)
                    if "min_rsi_monthly" in extra:
                        self.assertGreaterEqual(row["rsi_monthly"], 40)

    def test_db_load_screen_split_adjustment_and_spot_price_sync(self):
        from datetime import datetime, timedelta
        from app.models.stock import HistoricalPrice, Sector, Stock

        with self.Session() as db:
            sector = db.query(Sector).first()
            start_dt = datetime(2025, 1, 1)
            stk = Stock(
                symbol="SPLITX",
                name="Split Test Co",
                sector_id=sector.id,
                price=125.0,
                change_pct=4.17,
                volume=250_000,
                market_cap=5_000_000_000.0,
                dividend_yield=0.0,
                updated_at=start_dt + timedelta(days=40),
            )
            db.add(stk)
            db.flush()
            # 35 rising pre-split closes around 900..1000 followed by 10:1 split to 100..120
            bars = []
            for idx in range(40):
                dt = start_dt + timedelta(days=idx)
                close = (900.0 + idx * 3.0) if idx < 34 else (100.0 + (idx - 34) * 4.0)
                bars.append(
                    HistoricalPrice(
                        stock_id=stk.id,
                        timestamp=dt,
                        open=close,
                        high=close,
                        low=close,
                        close=close,
                        volume=100_000,
                    )
                )
            db.add_all(bars)
            db.commit()
            stk_id = stk.id

        try:
            resp = self.client.get("/api/screener", params={"timeframe": "daily", "symbol": "SPLITX"})
            self.assertEqual(resp.status_code, 200)
            items = resp.json()["items"]
            self.assertEqual(len(items), 1)
            row = items[0]
            self.assertEqual(row["symbol"], "SPLITX")
            # Split adjustment prevents false oversold crash and incorporates live close 125.0
            self.assertIsNotNone(row["rsi_daily"])
            self.assertGreater(row["rsi_daily"], 60.0)
        finally:
            with self.Session() as db:
                row_obj = db.get(Stock, stk_id)
                if row_obj is not None:
                    db.delete(row_obj)
                    db.commit()


if __name__ == "__main__":
    unittest.main()
