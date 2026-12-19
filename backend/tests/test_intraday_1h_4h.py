"""Comprehensive Phase 5 tests for PSX session-anchored 1H/4H intraday candles."""

import math
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch


_database_file = tempfile.NamedTemporaryFile(prefix="psa-intraday-test-", suffix=".db", dir=".", delete=False)
_database_file.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_database_file.name.replace(chr(92), '/')}"
os.environ["SECRET_KEY"] = "test-only-signing-key-not-for-production"
os.environ["DATA_PROVIDER"] = "demo"

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.api import routes  # noqa: E402
from app.database import SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import IntradayTick, Sector, Stock  # noqa: E402
from app.services.cache import market_data_cache  # noqa: E402
from app.services.intraday_collector import (  # noqa: E402
    build_intraday_candles,
    build_intraday_candles_with_meta,
    get_expected_day_buckets,
    get_psx_session_bucket,
    is_intraday_symbol_enabled,
    merge_live_quote_into_intraday_candles,
    record_ticks_from_quotes,
)


class Intraday1H4HTests(unittest.TestCase):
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

    def _ensure_stock(self, db, symbol: str, sector_name: str = "Commercial Banks") -> Stock:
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

    def test_psx_session_boundaries_pkt_and_friday_break(self):
        # Mon-Thu (Thursday 2026-12-10 PKT): 09:30..15:30 (+5m closing print grace)
        # Pre-open 09:29 PKT (04:29Z) -> excluded
        self.assertIsNone(get_psx_session_bucket(datetime(2026, 12, 10, 4, 29, tzinfo=timezone.utc), "1H"))
        # 09:30 PKT (04:30Z) -> 09:30 PKT bucket for 1H and 4H
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 10, 4, 30, tzinfo=timezone.utc), "1H").strftime("%H:%M"),
            "09:30",
        )
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 10, 8, 29, tzinfo=timezone.utc), "4H").strftime("%H:%M"),
            "09:30",
        )
        # 13:30 PKT (08:30Z) -> 13:30 PKT afternoon 4H bucket
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 10, 8, 30, tzinfo=timezone.utc), "4H").strftime("%H:%M"),
            "13:30",
        )
        # 15:31 PKT closing print -> clamped into 14:30 1H / 13:30 4H
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 10, 10, 31, tzinfo=timezone.utc), "1H").strftime("%H:%M"),
            "14:30",
        )
        # Post-close 15:36 PKT -> excluded
        self.assertIsNone(get_psx_session_bucket(datetime(2026, 12, 10, 10, 36, tzinfo=timezone.utc), "1H"))

        # Friday 2026-12-11: morning 09:30-12:00, Jummah break 12:06-14:29 excluded, afternoon 14:30-16:30
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 11, 6, 45, tzinfo=timezone.utc), "1H").strftime("%H:%M"),
            "11:30",
        )
        self.assertIsNone(get_psx_session_bucket(datetime(2026, 12, 11, 9, 25, tzinfo=timezone.utc), "1H"))  # 14:25 PKT
        self.assertEqual(
            get_psx_session_bucket(datetime(2026, 12, 11, 9, 35, tzinfo=timezone.utc), "4H").strftime("%H:%M"),
            "14:30",
        )
        # Weekend Saturday -> excluded
        self.assertIsNone(get_psx_session_bucket(datetime(2026, 12, 12, 5, 0, tzinfo=timezone.utc), "1H"))
        # Explicit holiday -> excluded
        self.assertIsNone(
            get_psx_session_bucket(datetime(2026, 12, 10, 5, 0, tzinfo=timezone.utc), "1H", holidays={"2026-12-10"})
        )

    def test_1h_4h_aggregation_ohlcv_dedup_out_of_order_and_zero_drop_guard(self):
        try:
            with SessionLocal() as db:
                self._ensure_stock(db, "MCB")
                db.query(IntradayTick).filter(IntradayTick.symbol == "MCB").delete()
                # Inserted out of order, with exact duplicate timestamp, pre-open/break/weekend noise,
                # valid ticks, and a transient zero-volume glitch inside a bucket.
                db.add_all([
                    IntradayTick(symbol="MCB", price=390.0, volume=100, recorded_at=datetime(2026, 12, 10, 4, 20)),  # 09:20 pre-open (drop)
                    IntradayTick(symbol="MCB", price=391.9, volume=13007, recorded_at=datetime(2026, 12, 10, 5, 25)),  # 10:25
                    IntradayTick(symbol="MCB", price=392.0, volume=5000, recorded_at=datetime(2026, 12, 10, 4, 45)),   # 09:45 (earlier than 10:25)
                    IntradayTick(symbol="MCB", price=391.99, volume=1, recorded_at=datetime(2026, 12, 10, 4, 31)),     # 09:31 (first)
                    IntradayTick(symbol="MCB", price=388.0, volume=999, recorded_at=datetime(2026, 12, 10, 4, 31)),    # duplicate timestamp (later id wins -> 388.0 low? wait: test higher id supersedes)
                    IntradayTick(symbol="MCB", price=391.0, volume=0, recorded_at=datetime(2026, 12, 10, 5, 45)),      # 10:45 transient vol=0 glitch
                    IntradayTick(symbol="MCB", price=390.5, volume=14498, recorded_at=datetime(2026, 12, 10, 5, 40)),  # 10:40 cum vol=14498
                    IntradayTick(symbol="MCB", price=386.5, volume=73134, recorded_at=datetime(2026, 12, 10, 9, 45)),  # 14:45 afternoon (gap 11:30..13:30 missing, never fabricated)
                    IntradayTick(symbol="MCB", price=0.0, volume=100, recorded_at=datetime(2026, 12, 10, 6, 0)),       # invalid zero price
                    IntradayTick(symbol="MCB", price=-5.0, volume=100, recorded_at=datetime(2026, 12, 10, 6, 5)),      # negative price
                    IntradayTick(symbol="MCB", price=385.0, volume=5000, recorded_at=datetime(2026, 12, 12, 5, 0)),    # Saturday (drop)
                ])
                db.commit()

                c1h, m1h = build_intraday_candles_with_meta(db, "MCB", "1H")
                # Also verify NaN/negative-volume filtering on in-memory tick rows
                from types import SimpleNamespace
                from unittest.mock import MagicMock
                fake_db = MagicMock()
                fake_db.scalars.return_value.all.return_value = [
                    SimpleNamespace(id=1, symbol="MCB", price=math.nan, volume=100, recorded_at=datetime(2026, 12, 10, 5, 0)),
                    SimpleNamespace(id=2, symbol="MCB", price=390.0, volume=-10, recorded_at=datetime(2026, 12, 10, 5, 5)),
                ]
                nan_bars, _ = build_intraday_candles_with_meta(fake_db, "MCB", "1H")
                self.assertEqual(nan_bars, [])
                self.assertEqual(len(c1h), 3)  # Missing 11:30/12:30/13:30 are NOT fabricated
                # Candle 0 (09:30 PKT = 04:30Z): 09:31 deduped -> 388.0, 09:45 -> 392.0, 10:25 -> 391.9
                self.assertEqual(c1h[0]["timestamp"], "2026-12-10T04:30:00Z")
                self.assertEqual((c1h[0]["open"], c1h[0]["high"], c1h[0]["low"], c1h[0]["close"]), (388.0, 392.0, 388.0, 391.9))
                self.assertEqual(c1h[0]["volume"], 13007)
                # Candle 1 (10:30 PKT = 05:30Z): delta = 14498 - 13007 = 1491 despite 10:45 vol=0 glitch
                self.assertEqual(c1h[1]["timestamp"], "2026-12-10T05:30:00Z")
                self.assertEqual((c1h[1]["open"], c1h[1]["close"], c1h[1]["volume"]), (390.5, 391.0, 1491))
                # Candle 2 (14:30 PKT = 09:30Z): delta = 73134 - 14498 = 58636
                self.assertEqual(c1h[2]["timestamp"], "2026-12-10T09:30:00Z")
                self.assertEqual(c1h[2]["volume"], 58636)

                c4h = build_intraday_candles(db, "MCB", "4H")
                self.assertEqual(len(c4h), 2)
                self.assertEqual(c4h[0]["timestamp"], "2026-12-10T04:30:00Z")  # 09:30 PKT
                self.assertEqual(c4h[0]["volume"], 14498)
                self.assertEqual(c4h[1]["timestamp"], "2026-12-10T08:30:00Z")  # 13:30 PKT
                self.assertEqual(c4h[1]["volume"], 58636)
                self.assertEqual(sum(x["volume"] for x in c1h), sum(x["volume"] for x in c4h))
                self.assertEqual(m1h["dropped_off_session"], 2)  # pre-open + Saturday
        finally:
            with SessionLocal() as db:
                db.query(IntradayTick).filter(IntradayTick.symbol == "MCB").delete()
                db.commit()

    def test_live_forming_candle_update_no_double_count_and_rollover(self):
        base = [
            {"timestamp": "2026-12-10T04:30:00Z", "open": 318.8, "high": 320.4, "low": 316.97, "close": 319.2, "volume": 842702},
        ]
        # Repeat live quotes inside SAME 09:30-10:30 PKT candle: cumulative day volume must NOT double-count
        q1 = {"price": 321.0, "volume": 900000, "last_traded": "2026-12-10", "timestamp": "2026-12-10T05:10:00Z", "freshness_status": "LIVE"}
        q2 = {"price": 320.5, "volume": 900000, "last_traded": "2026-12-10", "timestamp": "2026-12-10T05:11:00Z", "freshness_status": "LIVE"}
        b1 = merge_live_quote_into_intraday_candles(base, "1H", q1)
        b2 = merge_live_quote_into_intraday_candles(b1, "1H", q2)
        self.assertEqual(len(b2), 1)
        self.assertEqual((b2[0]["open"], b2[0]["high"], b2[0]["close"], b2[0]["volume"]), (318.8, 321.0, 320.5, 900000))

        # Older stale quote must never overwrite finalized candle
        stale_q = {"price": 299.0, "volume": 9999999, "last_traded": "2026-12-09", "timestamp": "2026-12-09T05:00:00Z", "freshness_status": "LIVE"}
        b_stale = merge_live_quote_into_intraday_candles(b2, "1H", stale_q)
        self.assertEqual(b_stale, b2)

        # Next hour rollover (10:35 PKT = 05:35Z) appends forming 10:30 candle with delta volume = 1200000 - 900000 = 300000
        q_next = {"price": 319.5, "volume": 1200000, "last_traded": "2026-12-10", "timestamp": "2026-12-10T05:35:00Z", "freshness_status": "LIVE"}
        b3 = merge_live_quote_into_intraday_candles(b2, "1H", q_next)
        self.assertEqual(len(b3), 2)
        self.assertEqual(b3[1]["timestamp"], "2026-12-10T05:30:00Z")
        self.assertEqual((b3[1]["open"], b3[1]["close"], b3[1]["volume"]), (319.5, 319.5, 300000))

        # Delayed quote during Friday break (14:25 PKT) or carryover day mismatch is rejected
        brk_q = {"price": 310.0, "volume": 500, "last_traded": "2026-12-11", "timestamp": "2026-12-11T09:25:00Z", "freshness_status": "LIVE"}
        self.assertEqual(merge_live_quote_into_intraday_candles(b3, "1H", brk_q), b3)

    def test_intraday_corporate_action_day_boundary_and_record_hygiene(self):
        try:
            with SessionLocal() as db:
                self._ensure_stock(db, "LSEVL", "Inv. Banks")
                db.query(IntradayTick).filter(IntradayTick.symbol == "LSEVL").delete()
                # Verify prior-day carryover quote is skipped on record_ticks_from_quotes without bypass
                inserted_stale = record_ticks_from_quotes(
                    db,
                    [{"symbol": "LSEVL", "price": 12.72, "volume": 50000, "last_traded": "2026-12-10"}],
                    recorded_at=datetime(2026, 12, 11, 5, 0, tzinfo=timezone.utc),  # 10:00 PKT valid session, wrong last_traded
                    bypass_rate_limit=False,
                )
                # Verify off-session Friday break quote is skipped without bypass
                inserted_brk = record_ticks_from_quotes(
                    db,
                    [{"symbol": "LSEVL", "price": 12.72, "volume": 50000, "last_traded": "2026-12-11"}],
                    recorded_at=datetime(2026, 12, 11, 9, 25, tzinfo=timezone.utc),  # 14:25 PKT break
                    bypass_rate_limit=False,
                )
                self.assertEqual(inserted_stale, 0)
                self.assertEqual(inserted_brk, 0)

                # LSEVL had a 5:1 split on 2026-12-14 (12.72 -> 2.55): multiple Dec 11 bars must adjust uniformly by /5
                db.add_all([
                    IntradayTick(symbol="LSEVL", price=12.60, volume=10000, recorded_at=datetime(2026, 12, 11, 5, 0)),
                    IntradayTick(symbol="LSEVL", price=12.72, volume=20000, recorded_at=datetime(2026, 12, 11, 6, 0)),
                    IntradayTick(symbol="LSEVL", price=2.55, volume=50000, recorded_at=datetime(2026, 12, 14, 5, 0)),
                    IntradayTick(symbol="LSEVL", price=2.60, volume=80000, recorded_at=datetime(2026, 12, 14, 6, 0)),
                ])
                db.commit()
                bars, meta = build_intraday_candles_with_meta(db, "LSEVL", "1H")
                self.assertEqual(len(bars), 4)
                self.assertEqual(len(meta["corporate_actions"]), 1)
                self.assertAlmostEqual(bars[0]["close"], round(12.60 / 5.0, 2), places=2)
                self.assertAlmostEqual(bars[1]["close"], round(12.72 / 5.0, 2), places=2)
                self.assertEqual(bars[2]["close"], 2.55)
                self.assertEqual(bars[3]["close"], 2.60)
        finally:
            with SessionLocal() as db:
                db.query(IntradayTick).filter(IntradayTick.symbol == "LSEVL").delete()
                db.commit()

    def test_rollout_gate_api_metadata_and_cron_intraday_endpoint(self):
        try:
            with SessionLocal() as db:
                self._ensure_stock(db, "UBL")
                self._ensure_stock(db, "FFC", "Fertilizer")
                db.query(IntradayTick).filter(IntradayTick.symbol.in_(["UBL", "FFC"])).delete(synchronize_session=False)
                db.add_all([
                    IntradayTick(symbol="UBL", price=318.8, volume=10000, recorded_at=datetime(2026, 12, 10, 4, 45)),
                    IntradayTick(symbol="FFC", price=577.0, volume=20000, recorded_at=datetime(2026, 12, 10, 4, 45)),
                ])
                db.commit()

            self._clear_cache()
            with patch.dict(os.environ, {"INTRADAY_ROLLOUT_SYMBOLS": "MCB,UBL"}), \
                 patch.object(routes, "_cached_response", side_effect=lambda k, c, loader: loader()):
                self.assertTrue(is_intraday_symbol_enabled("UBL"))
                self.assertFalse(is_intraday_symbol_enabled("FFC"))
                r_ubl = self.client.get("/api/stocks/UBL/history?range=1H")
                r_ffc = self.client.get("/api/stocks/FFC/history?range=1H")
                self.assertEqual(r_ubl.status_code, 200)
                self.assertFalse(r_ubl.json()["no_data"])
                self.assertEqual(r_ubl.json()["data_quality"]["days_covered"], 1)
                self.assertEqual(r_ffc.status_code, 200)
                self.assertTrue(r_ffc.json()["no_data"])

            with patch.dict(os.environ, {"CRON_SECRET": "test-cron-123"}), \
                 patch.object(type(routes.market_data_config), "is_market_open_now", return_value=False):
                unauth = self.client.post("/api/cron/intraday")
                self.assertEqual(unauth.status_code, 401)
                auth_closed = self.client.post("/api/cron/intraday", headers={"Authorization": "Bearer test-cron-123"})
                self.assertEqual(auth_closed.status_code, 200)
                self.assertEqual(auth_closed.json()["status"], "skipped")
        finally:
            with SessionLocal() as db:
                db.query(IntradayTick).filter(IntradayTick.symbol.in_(["UBL", "FFC"])).delete(synchronize_session=False)
                db.commit()

    def test_duplicate_tick_dedup_coverage_meta_and_cron_job_telemetry(self):
        from app.models import SystemJobStatus
        from app.services.market_state import JOB_INTRADAY_COLLECT

        try:
            # 1. Expected bucket counts across Mon-Thu, Friday, holiday, and mid-session cutoff
            self.assertEqual(len(get_expected_day_buckets("2026-12-10", "1H")), 6)
            self.assertEqual(len(get_expected_day_buckets("2026-12-10", "4H")), 2)
            self.assertEqual(len(get_expected_day_buckets("2026-12-11", "1H")), 5)
            self.assertEqual(len(get_expected_day_buckets("2026-12-11", "4H")), 2)
            self.assertEqual(len(get_expected_day_buckets("2026-12-10", "1H", holidays={"2026-12-10"})), 0)
            self.assertEqual(
                len(get_expected_day_buckets("2026-12-10", "1H", cutoff_pkt=datetime(2026, 12, 10, 11, 0, tzinfo=timezone(timedelta(hours=5))))),
                2,
            )

            # 2. Exact timestamp deduplication prevents duplicate inserts from frozen snapshots or concurrent lambdas
            ts_frozen = datetime(2026, 12, 10, 5, 15, 30, tzinfo=timezone.utc)
            ts_second = datetime(2026, 12, 10, 5, 18, 0, tzinfo=timezone.utc)
            ts_afternoon = datetime(2026, 12, 10, 9, 0, 0, tzinfo=timezone.utc)  # 14:00 PKT -> 13:30 4H single tick
            with SessionLocal() as db:
                self._ensure_stock(db, "MCB")
                db.query(IntradayTick).filter(IntradayTick.symbol == "MCB").delete()
                db.commit()

                first_ins = record_ticks_from_quotes(
                    db,
                    [{"symbol": "MCB", "price": 391.0, "volume": 10000, "last_traded": "2026-12-10"}],
                    recorded_at=ts_frozen,
                    bypass_rate_limit=True,
                )
                dup_ins = record_ticks_from_quotes(
                    db,
                    [{"symbol": "MCB", "price": 391.0, "volume": 10000, "last_traded": "2026-12-10"}],
                    recorded_at=ts_frozen,
                    bypass_rate_limit=True,
                )
                second_ins = record_ticks_from_quotes(
                    db,
                    [{"symbol": "MCB", "price": 392.5, "volume": 15000, "last_traded": "2026-12-10"}],
                    recorded_at=ts_second,
                    bypass_rate_limit=True,
                )
                third_ins = record_ticks_from_quotes(
                    db,
                    [{"symbol": "MCB", "price": 392.5, "volume": 25000, "last_traded": "2026-12-10"}],
                    recorded_at=ts_afternoon,
                    bypass_rate_limit=True,
                )
                self.assertEqual((first_ins, dup_ins, second_ins, third_ins), (1, 0, 1, 1))

                bars_4h, meta_4h = build_intraday_candles_with_meta(db, "MCB", "4H")
                self.assertEqual(len(bars_4h), 2)
                self.assertEqual(meta_4h["complete_candles"], 1)
                self.assertEqual(meta_4h["single_tick_candles"], 1)
                self.assertEqual(meta_4h["flat_ohlc_candles"], 1)
                self.assertEqual(meta_4h["expected_session_buckets"], 2)
                self.assertEqual(meta_4h["missing_session_buckets"], 0)
                self.assertEqual(meta_4h["coverage_pct"], 100.0)
                self.assertTrue(meta_4h["partial_coverage"])

            # 3. /api/cron/intraday uses PSX source last_updated + records JOB_INTRADAY_COLLECT on /api/health
            fake_payload = {
                "items": [
                    {
                        "symbol": "MCB",
                        "price": 395.25,
                        "volume": 40000,
                        "last_traded": "2026-12-10",
                        "freshness_status": "LIVE",
                    }
                ],
                "last_updated": "2026-12-10T14:45:00+05:00",
            }
            with patch.dict(os.environ, {"CRON_SECRET": "test-cron-123"}), \
                 patch.object(routes, "_uses_psx_lens", return_value=True), \
                 patch.object(type(routes.market_data_config), "is_market_open_now", return_value=True), \
                 patch.object(routes.provider, "batch_quotes", return_value=fake_payload, create=True):
                r_cron = self.client.post("/api/cron/intraday", headers={"Authorization": "Bearer test-cron-123"})
                self.assertEqual(r_cron.status_code, 200)
                body = r_cron.json()
                self.assertEqual(body["status"], "ok")
                self.assertEqual(body["ticks_inserted"], 1)
                self.assertEqual(body["last_updated"], "2026-12-10T14:45:00+05:00")

                # Re-running cron with unchanged snapshot must insert 0 duplicate ticks
                r_cron_dup = self.client.post("/api/cron/intraday", headers={"Authorization": "Bearer test-cron-123"})
                self.assertEqual(r_cron_dup.status_code, 200)
                self.assertEqual(r_cron_dup.json()["ticks_inserted"], 0)

            r_health = self.client.get("/api/health")
            self.assertEqual(r_health.status_code, 200)
            h = r_health.json()
            self.assertEqual(h["last_intraday_status"], "ok")
            self.assertIsNotNone(h["last_intraday_collect"])

            with SessionLocal() as db:
                stored_ts = sorted(
                    r.recorded_at for r in db.scalars(select(IntradayTick).where(IntradayTick.symbol == "MCB")).all()
                )
                self.assertIn(datetime(2026, 12, 10, 9, 45, 0), stored_ts)  # 14:45 PKT -> 09:45 UTC
        finally:
            with SessionLocal() as db:
                db.query(IntradayTick).filter(IntradayTick.symbol == "MCB").delete()
                db.query(SystemJobStatus).filter(SystemJobStatus.job_key == JOB_INTRADAY_COLLECT).delete()
                db.commit()


if __name__ == "__main__":
    unittest.main()
