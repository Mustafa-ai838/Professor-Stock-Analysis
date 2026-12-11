import os
import tempfile
import unittest
import uuid


_database_file = tempfile.NamedTemporaryFile(prefix="psa-test-", suffix=".db", dir=".", delete=False)
_database_file.close()
os.environ["DATABASE_URL"] = f"sqlite:///{_database_file.name.replace(chr(92), '/')}"
os.environ["SECRET_KEY"] = "test-only-signing-key-not-for-production"
os.environ["DATA_PROVIDER"] = "demo"

from fastapi.testclient import TestClient

from app.main import app


class ProfessorStockApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client_context = TestClient(app)
        cls.client = cls.client_context.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_context.__exit__(None, None, None)
        from app.database import engine

        engine.dispose()
        try:
            os.remove(_database_file.name)
        except FileNotFoundError:
            pass

    def test_demo_market_and_historical_indicators(self):
        health = self.client.get("/api/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json()["data_source"], "DEMO")
        stocks = self.client.get("/api/stocks").json()
        self.assertEqual(health.json()["last_updated"], stocks["last_updated"])

        overview = self.client.get("/api/market/overview").json()
        self.assertGreaterEqual(len(overview["stocks"]), 20)
        self.assertTrue(all(stock["data_source"] == "DEMO" for stock in overview["stocks"]))

        detail = self.client.get("/api/stocks/OGDC").json()
        self.assertEqual(detail["price"], 274.5)
        self.assertIsNotNone(detail["rsi"])

        day = self.client.get("/api/stocks/OGDC/history?range=1D").json()["items"]
        week = self.client.get("/api/stocks/OGDC/history?range=1W").json()["items"]
        month = self.client.get("/api/stocks/OGDC/history?range=1M").json()["items"]
        five_years = self.client.get("/api/stocks/OGDC/history?range=5Y").json()["items"]
        intraday_5m = self.client.get("/api/stocks/OGDC/history?range=5M").json()
        # Since 59d9bc1, 1D returns full Daily candles (same underlying daily bars as 5Y) rather than 24h intraday stubs
        self.assertGreaterEqual(len(day), 1200)
        self.assertEqual(len(day), len(five_years))
        self.assertEqual(day[-1]["close"], detail["price"])
        self.assertLess(len(month), len(week))
        self.assertLess(len(week), len(day))
        self.assertEqual(week[-1]["close"], detail["price"])
        self.assertEqual(month[-1]["close"], detail["price"])
        for bar in (day[-1], week[-1], month[-1]):
            self.assertGreaterEqual(bar["high"], bar["open"])
            self.assertGreaterEqual(bar["high"], bar["close"])
            self.assertLessEqual(bar["low"], bar["open"])
            self.assertLessEqual(bar["low"], bar["close"])
            self.assertGreaterEqual(bar["volume"], 0)
        self.assertTrue(intraday_5m["no_data"])
        self.assertEqual(intraday_5m["items"], [])

        indicators = self.client.get("/api/stocks/OGDC/indicators").json()
        self.assertIsNotNone(indicators["latest_rsi"])
        self.assertIsNotNone(indicators["macd"][-1])

    def test_market_responses_expose_shared_cache_freshness(self):
        first = self.client.get("/api/stocks/OGDC").json()
        second = self.client.get("/api/stocks/OGDC").json()

        self.assertIn(first["cache_status"], {"MISS", "HIT"})
        self.assertEqual(second["cache_status"], "HIT")
        self.assertIn(second["freshness_status"], {"FRESH", "STALE"})
        self.assertTrue(second["last_updated"].endswith("+00:00"))

    def test_screening_uses_server_side_filters(self):
        response = self.client.get(
            "/api/screener",
            params={
                "sector": "Banking",
                "min_price": 100,
                "max_price": 150,
                "min_rsi": 0,
                "rsi_period": "monthly",
            },
        )
        self.assertEqual(response.status_code, 200)
        items = response.json()["items"]
        self.assertTrue(items)
        self.assertTrue(all(item["sector"] == "Banking" for item in items))
        self.assertTrue(all(100 <= item["price"] <= 150 for item in items))
        self.assertTrue(all(item["rsi_monthly"] is not None for item in items))

    def test_sector_and_dividend_records_share_stock_data(self):
        sectors = self.client.get("/api/sectors?period=1M").json()["items"]
        self.assertGreaterEqual(len(sectors), 10)
        self.assertIn("Banking", {sector["name"] for sector in sectors})
        dividends = self.client.get("/api/stocks/HBL/dividends").json()["items"]
        self.assertTrue(dividends)
        self.assertTrue(all(item["source"] == "DEMO" for item in dividends))

    def test_account_watchlist_portfolio_and_preferences_persist(self):
        email = f"api-test-{uuid.uuid4().hex}@example.test"
        registration = self.client.post(
            "/api/auth/register",
            json={"email": email, "password": "temporary-test-password"},
        )
        self.assertEqual(registration.status_code, 201)
        headers = {"Authorization": f"Bearer {registration.json()['access_token']}"}

        self.assertEqual(self.client.post("/api/watchlist", headers=headers, json={"symbol": "OGDC"}).status_code, 201)
        watchlist = self.client.get("/api/watchlist", headers=headers).json()["items"]
        self.assertEqual([item["symbol"] for item in watchlist], ["OGDC"])

        self.assertEqual(
            self.client.post(
                "/api/portfolio",
                headers=headers,
                json={"symbol": "HBL", "shares": 10, "average_cost": 100},
            ).status_code,
            201,
        )
        portfolio = self.client.get("/api/portfolio", headers=headers).json()
        self.assertEqual(portfolio["invested"], 1000)
        self.assertEqual(portfolio["current_value"], 1423)

        self.client.put(
            "/api/preferences",
            headers=headers,
            json={"currency": "PKR", "email_alerts": True},
        )
        preferences = self.client.get("/api/preferences", headers=headers).json()
        self.assertTrue(preferences["email_alerts"])

    def test_chart_drawings_persist_per_user_and_symbol(self):
        first_user = self.client.post(
            "/api/auth/register",
            json={
                "email": f"drawings-{uuid.uuid4().hex}@example.test",
                "password": "temporary-test-password",
            },
        )
        second_user = self.client.post(
            "/api/auth/register",
            json={
                "email": f"drawings-{uuid.uuid4().hex}@example.test",
                "password": "temporary-test-password",
            },
        )
        self.assertEqual(first_user.status_code, 201)
        self.assertEqual(second_user.status_code, 201)
        first_headers = {"Authorization": f"Bearer {first_user.json()['access_token']}"}
        second_headers = {"Authorization": f"Bearer {second_user.json()['access_token']}"}
        drawing = {
            "id": "ogdc-trendline",
            "tool": "trendline",
            "timeframe": "1D",
            "points": [
                {"time": "2025-01-02", "price": 270.0},
                {"time": "2025-01-03", "price": 275.0},
            ],
            "color": "#2962ff",
            "width": 2,
        }

        saved = self.client.put(
            "/api/chart/drawings/ogdc",
            headers=first_headers,
            json={"drawings": [drawing], "hidden": True},
        )
        self.assertEqual(saved.status_code, 200)
        self.assertEqual(saved.json()["symbol"], "OGDC")
        self.assertEqual(
            self.client.get("/api/chart/drawings/OGDC", headers=first_headers).json()["drawings"],
            [drawing],
        )
        self.assertTrue(self.client.get("/api/chart/drawings/OGDC", headers=first_headers).json()["hidden"])
        self.assertEqual(
            self.client.get("/api/chart/drawings/OGDC", headers=second_headers).json()["drawings"],
            [],
        )
        self.assertEqual(
            self.client.get("/api/chart/drawings/HBL", headers=first_headers).json()["drawings"],
            [],
        )

    def test_persistent_auth_session_me_long_expiry_and_ephemeral_guard(self):
        from unittest.mock import patch
        from app.services.security import ACCESS_TOKEN_MINUTES

        self.assertGreaterEqual(ACCESS_TOKEN_MINUTES, 43200)
        email = f"session-{uuid.uuid4().hex}@example.test"
        reg = self.client.post("/api/auth/register", json={"email": email, "password": "temporary-test-password"})
        self.assertEqual(reg.status_code, 201)
        token = reg.json()["access_token"]
        self.assertTrue(reg.json()["storage_persistent"])

        me = self.client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["email"], email)
        self.assertTrue(me.json()["authenticated"])
        self.assertFalse(me.json()["is_demo"])

        bad_me = self.client.get("/api/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"})
        self.assertEqual(bad_me.status_code, 401)

        with patch("app.api.routes.is_ephemeral_storage", return_value=True):
            eph_reg = self.client.post("/api/auth/register", json={"email": f"eph-{uuid.uuid4().hex}@example.test", "password": "temporary-test-password"})
            self.assertEqual(eph_reg.status_code, 503)
            eph_login = self.client.post("/api/auth/login", json={"email": email, "password": "temporary-test-password"})
            self.assertEqual(eph_login.status_code, 503)

    def test_hosted_sqlite_is_not_reported_as_persistent(self):
        from unittest.mock import patch
        from app.database.session import is_ephemeral_storage, storage_backend_label

        with patch("app.database.session.DATABASE_URL", "sqlite:///./professor_stocks.db"):
            with patch.dict(os.environ, {"RENDER": "true"}, clear=True):
                self.assertTrue(is_ephemeral_storage())
                self.assertEqual(storage_backend_label(), "sqlite_ephemeral_host")

            with patch.dict(os.environ, {}, clear=True):
                self.assertFalse(is_ephemeral_storage())
                self.assertEqual(storage_backend_label(), "sqlite_local")

    def test_gics_sector_filter_maps_materials_and_consumer_discretionary(self):
        materials = self.client.get("/api/screener", params={"sector": "Materials"})
        self.assertEqual(materials.status_code, 200)
        mat_items = materials.json()["items"]
        mat_sectors = {it["sector"] for it in mat_items}
        mat_syms = {it["symbol"] for it in mat_items}
        self.assertIn("Cement", mat_sectors)
        self.assertIn("Fertilizer", mat_sectors)
        self.assertTrue({"LUCK", "FFC"}.issubset(mat_syms))
        self.assertTrue(all(it["gics_sector"] == "Materials" for it in mat_items))

        disc = self.client.get("/api/screener", params={"sector": "Consumer Discretionary"})
        self.assertEqual(disc.status_code, 200)
        disc_items = disc.json()["items"]
        self.assertIn("INIL", {it["symbol"] for it in disc_items})
        self.assertTrue(all(it["gics_sector"] == "Consumer Discretionary" for it in disc_items))

        cement_only = self.client.get("/api/screener", params={"sector": "Cement"})
        self.assertEqual(cement_only.status_code, 200)
        self.assertEqual({it["sector"] for it in cement_only.json()["items"]}, {"Cement"})

    def test_watchlist_groups_and_backup_restore_are_non_destructive(self):
        first_user = self.client.post(
            "/api/auth/register",
            json={
                "email": f"backup-source-{uuid.uuid4().hex}@example.test",
                "password": "temporary-test-password",
            },
        )
        second_user = self.client.post(
            "/api/auth/register",
            json={
                "email": f"backup-target-{uuid.uuid4().hex}@example.test",
                "password": "temporary-test-password",
            },
        )
        self.assertEqual(first_user.status_code, 201)
        self.assertEqual(second_user.status_code, 201)
        first_headers = {"Authorization": f"Bearer {first_user.json()['access_token']}"}
        second_headers = {"Authorization": f"Bearer {second_user.json()['access_token']}"}

        self.assertEqual(self.client.post("/api/watchlist", headers=first_headers, json={"symbol": "HBL"}).status_code, 201)
        created = self.client.post("/api/watchlist/groups", headers=first_headers, json={"name": "B"})
        self.assertEqual(created.status_code, 201)
        group_id = created.json()["item"]["id"]
        added = self.client.post(
            f"/api/watchlist/groups/{group_id}/stocks",
            headers=first_headers,
            json={"symbol": "UBL"},
        )
        self.assertEqual(added.status_code, 201)
        self.assertEqual(added.json()["item"]["symbols"], ["UBL"])
        self.assertEqual(
            self.client.get("/api/watchlist", headers=first_headers).json()["items"][0]["symbol"],
            "HBL",
        )
        renamed = self.client.patch(
            f"/api/watchlist/groups/{group_id}",
            headers=first_headers,
            json={"name": "Banks"},
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["item"]["name"], "Banks")
        self.assertEqual(self.client.delete(f"/api/watchlist/groups/{group_id}", headers=first_headers).status_code, 200)
        self.assertEqual(
            [item["symbol"] for item in self.client.get("/api/watchlist", headers=first_headers).json()["items"]],
            ["HBL"],
        )

        group = self.client.post("/api/watchlist/groups", headers=first_headers, json={"name": "Backup group", "symbols": ["UBL"]})
        self.assertEqual(group.status_code, 201)
        self.client.post("/api/portfolio", headers=first_headers, json={"symbol": "HBL", "shares": 3, "average_cost": 100})
        self.client.put("/api/stock-notes/OGDC", headers=first_headers, json={"text": "Support near 270"})
        drawing = {
            "id": "backup-trendline",
            "tool": "trendline",
            "timeframe": "1D",
            "points": [
                {"time": "2025-01-02", "price": 270.0},
                {"time": "2025-01-03", "price": 275.0},
            ],
            "color": "#2962ff",
            "width": 2,
        }
        self.client.put(
            "/api/chart/drawings/OGDC",
            headers=first_headers,
            json={"drawings": [drawing], "hidden": False},
        )

        backup = self.client.get("/api/user/export", headers=first_headers)
        self.assertEqual(backup.status_code, 200)
        backup_data = backup.json()
        self.assertEqual(backup_data["stock_notes"][0]["text"], "Support near 270")
        self.assertEqual(backup_data["chart_drawings"][0]["drawings"], [drawing])
        self.assertEqual(backup_data["portfolio"], [{"symbol": "HBL", "shares": 3.0, "average_cost": 100.0}])

        restored = self.client.post("/api/user/import", headers=second_headers, json=backup_data)
        self.assertEqual(restored.status_code, 200)
        restored_data = self.client.get("/api/user/export", headers=second_headers).json()
        self.assertEqual(restored_data["watchlist_groups"][0]["symbols"], ["UBL"])
        self.assertEqual(restored_data["stock_notes"][0]["text"], "Support near 270")
        self.assertEqual(restored_data["chart_drawings"][0]["drawings"], [drawing])
        self.assertEqual(restored_data["portfolio"], [{"symbol": "HBL", "shares": 3.0, "average_cost": 100.0}])

        repeated_backup = {
            **backup_data,
            "preferences": {"currency": "USD", "email_alerts": True},
            "portfolio": [{"symbol": "HBL", "shares": 99, "average_cost": 999}],
            "stock_notes": [{"symbol": "OGDC", "text": "stale note"}],
            "chart_drawings": [{
                "symbol": "OGDC",
                "drawings": [{**drawing, "color": "#ff0000"}],
                "hidden": True,
            }],
        }
        self.assertEqual(self.client.post("/api/user/import", headers=second_headers, json=repeated_backup).status_code, 200)
        after_repeat = self.client.get("/api/user/export", headers=second_headers).json()
        self.assertEqual(after_repeat["portfolio"][0]["shares"], 3.0)
        self.assertEqual(after_repeat["stock_notes"][0]["text"], "Support near 270")
        self.assertEqual(after_repeat["chart_drawings"][0]["drawings"], [drawing])

        self.client.put("/api/preferences", headers=second_headers, json={"currency": "PKR"})
        invalid_restore = self.client.post(
            "/api/user/import",
            headers=second_headers,
            json={"preferences": {"currency": "USD"}, "portfolio": [{"symbol": "UNKNOWN", "shares": 1, "average_cost": 1}]},
        )
        self.assertEqual(invalid_restore.status_code, 422)
        after_failure = self.client.get("/api/user/export", headers=second_headers).json()
        self.assertEqual(after_failure["preferences"]["currency"], "PKR")
        self.assertEqual(after_failure["portfolio"][0]["shares"], 3.0)

    def test_stock_notes_health_cron_and_sector_returns_overlay(self):
        email = f"notes-{uuid.uuid4().hex}@example.test"
        reg = self.client.post("/api/auth/register", json={"email": email, "password": "temporary-test-password"})
        self.assertEqual(reg.status_code, 201)
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Stock notes GET + PUT roundtrip
        empty_note = self.client.get("/api/stock-notes/ogdc", headers=headers)
        self.assertEqual(empty_note.status_code, 200)
        self.assertEqual(empty_note.json()["text"], "")

        saved_note = self.client.put("/api/stock-notes/ogdc", headers=headers, json={"text": "Support near 270"})
        self.assertEqual(saved_note.status_code, 200)
        self.assertEqual(self.client.get("/api/stock-notes/OGDC", headers=headers).json()["text"], "Support near 270")

        # Cron daily job updates DB keepalive and daily status
        cron_res = self.client.get("/api/cron/daily")
        self.assertEqual(cron_res.status_code, 200)
        cron_data = cron_res.json()
        self.assertEqual(cron_data["status"], "ok")
        self.assertTrue(cron_data["database_keepalive_at"])
        self.assertTrue(cron_data["daily_update_at"])

        # Health GET + HEAD return site, database, data_source_health, and update timestamps
        head_res = self.client.head("/api/health")
        self.assertEqual(head_res.status_code, 200)
        health_res = self.client.get("/api/health")
        self.assertEqual(health_res.status_code, 200)
        hd = health_res.json()
        self.assertEqual(hd["site"]["status"], "ok")
        self.assertEqual(hd["database"]["status"], "ok")
        self.assertIn(hd["data_source_health"]["status"], {"ok", "unavailable"})
        self.assertIsNotNone(hd["last_price_update"])
        self.assertIsNotNone(hd["last_daily_update"])
        self.assertIsNotNone(hd["last_db_keepalive"])

        # _extract_bundle_overlay handles list-based bundle["stocks"] and board KSE100 index
        from app.services.sector_returns import _extract_bundle_overlay

        overlay_q, overlay_k = _extract_bundle_overlay({
            "last_updated": "2026-12-02T15:30:00+05:00",
            "stocks": [{"symbol": "OGDC", "price": 275.25, "last_traded": "2026-12-02"}],
            "board": {"indices": [{"index_id": "KSE100", "value": 177450.83, "ts": "2026-12-02T15:30:00+05:00"}]},
        })
        self.assertEqual(overlay_q["OGDC"], {"price": 275.25, "date": "2026-12-02"})
        self.assertEqual(overlay_k, {"value": 177450.83, "date": "2026-12-02"})


if __name__ == "__main__":
    unittest.main()
