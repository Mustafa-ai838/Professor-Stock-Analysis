"""Regression tests for cross-session persistence, schema migration, export/import, and real KSE-100 default."""

import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from fastapi.testclient import TestClient  # noqa: E402
from app.services.config import market_data_config  # noqa: E402
from app.services.psx_provider import PSXLensProviderAdapter  # noqa: E402
from app.services.user_settings import CURRENT_SETTINGS_VERSION, migrate_fill_missing  # noqa: E402


class PersistenceAndKse100Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        os.environ["DATABASE_URL"] = f"sqlite:///{os.path.join(cls.temp_dir.name, 'persist_test.db')}"
        os.environ["DATA_PROVIDER"] = "DEMO"
        from app.main import app  # noqa: E402

        cls.client_ctx = TestClient(app)
        cls.client = cls.client_ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client_ctx.__exit__(None, None, None)
        cls.temp_dir.cleanup()

    def test_chart_config_defaults_to_kse100_not_mtl(self):
        self.assertEqual(market_data_config.default_chart_symbol, "KSE100")
        resp = self.client.get("/api/config/chart")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["default_symbol"], "KSE100")
        self.assertNotEqual(body["default_symbol"], "MTL")

    def test_health_reports_storage_backend(self):
        resp = self.client.get("/api/health")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIn("storage_backend", body)
        self.assertIn("storage_persistent", body)

    def test_migration_preserves_existing_values_and_fills_missing_only(self):
        old_v1 = {
            "openChartWith": "last",
            "customSavedKey": "keep-me",
        }
        migrated = migrate_fill_missing(
            old_v1,
            {"openChartWith": "kse100", "lastSector": "Any Sector", "newFutureField": True},
        )
        self.assertEqual(migrated["openChartWith"], "last")
        self.assertEqual(migrated["customSavedKey"], "keep-me")
        self.assertEqual(migrated["lastSector"], "Any Sector")
        self.assertTrue(migrated["newFutureField"])
        self.assertEqual(migrated["settingsVersion"], CURRENT_SETTINGS_VERSION)

    def test_user_persistence_groups_alerts_favorites_export_import_roundtrip(self):
        reg = self.client.post("/api/auth/register", json={"email": "persist-u1@test.local", "password": "temporary-test-password"})
        self.assertEqual(reg.status_code, 201)
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Star 2 sectors & stocks
        r_s1 = self.client.put("/api/favorites/sectors", headers=headers, json={"sector": "Banks", "is_favorite": True})
        self.assertEqual(r_s1.status_code, 200)
        r_s2 = self.client.put("/api/favorites/sectors", headers=headers, json={"sector": "Cement", "is_favorite": True})
        self.assertEqual(r_s2.status_code, 200)
        self.assertEqual(r_s2.json()["favorite_sectors"], ["Banks", "Cement"])

        r_stk = self.client.put("/api/favorites/stocks", headers=headers, json={"symbol": "OGDC", "is_favorite": True})
        self.assertEqual(r_stk.status_code, 200)
        self.assertIn("OGDC", r_stk.json()["favorite_stocks"])

        # Create watchlist group & add stock
        grp = self.client.post("/api/watchlist/groups", headers=headers, json={"name": "Core Energy", "symbols": ["OGDC", "PPL"]})
        self.assertEqual(grp.status_code, 201)
        gid = grp.json()["item"]["id"]
        self.assertEqual(grp.json()["item"]["symbols"], ["OGDC", "PPL"])
        added = self.client.post(f"/api/watchlist/groups/{gid}/stocks", headers=headers, json={"symbol": "POL"})
        self.assertEqual(added.status_code, 201)
        self.assertEqual(added.json()["item"]["symbols"], ["OGDC", "PPL", "POL"])
        renamed = self.client.patch(f"/api/watchlist/groups/{gid}", headers=headers, json={"name": "Energy Core"})
        self.assertEqual(renamed.status_code, 200)
        second_group = self.client.post("/api/watchlist/groups", headers=headers, json={"name": "Banks", "symbols": ["HBL"]})
        self.assertEqual(second_group.status_code, 201)
        broad_group_symbols = [f"SYM{index:03d}" for index in range(256)]
        broad_group = self.client.post(
            "/api/watchlist/groups",
            headers=headers,
            json={"name": "Broad Group", "symbols": broad_group_symbols},
        )
        self.assertEqual(broad_group.status_code, 201)
        self.assertEqual(len(broad_group.json()["item"]["symbols"]), 256)

        # Price alert
        alert = self.client.post("/api/alerts", headers=headers, json={"symbol": "OGDC", "condition": "above", "target_price": 325.0})
        self.assertEqual(alert.status_code, 201)

        # Sector Returns kingsOnly + topN
        sr = self.client.put("/api/sector-returns/settings", headers=headers, json={"kingsOnly": False, "topN": "5"})
        self.assertEqual(sr.status_code, 200)
        self.assertFalse(sr.json()["settings"]["kingsOnly"])
        self.assertEqual(sr.json()["settings"]["topN"], "5")

        # Partial preference update must NOT clobber favorite_sectors or sector_returns
        pref_put = self.client.put("/api/preferences", headers=headers, json={"currency": "PKR", "app_settings": {"openChartWith": "kse100", "lastSector": "Banks"}})
        self.assertEqual(pref_put.status_code, 200)
        self.assertEqual(pref_put.json()["favorite_sectors"], ["Banks", "Cement"])
        self.assertEqual(pref_put.json()["app_settings"]["lastSector"], "Banks")

        # Screener settings merge
        scr_put = self.client.put("/api/screener/settings", headers=headers, json={"rsiDaily": {"active": True, "op": "over", "min": "60", "max": "70"}})
        self.assertEqual(scr_put.status_code, 200)

        relogin = self.client.post("/api/auth/login", json={"email": "persist-u1@test.local", "password": "temporary-test-password"})
        self.assertEqual(relogin.status_code, 200)
        relogin_headers = {"Authorization": f"Bearer {relogin.json()['access_token']}"}
        reloaded_groups = self.client.get("/api/watchlist/groups", headers=relogin_headers).json()["items"]
        self.assertEqual(
            [(group["name"], group["symbols"]) for group in reloaded_groups],
            [
                ("Energy Core", ["OGDC", "PPL", "POL"]),
                ("Banks", ["HBL"]),
                ("Broad Group", broad_group_symbols),
            ],
        )
        self.assertEqual(
            self.client.get("/api/screener/settings", headers=relogin_headers).json()["settings"]["rsiDaily"]["min"],
            "60",
        )
        self.assertEqual(
            self.client.get("/api/preferences", headers=relogin_headers).json()["app_settings"]["lastSector"],
            "Banks",
        )

        # Export full backup and import into fresh second account
        export_res = self.client.get("/api/user/export", headers=headers)
        self.assertEqual(export_res.status_code, 200)
        bundle = export_res.json()
        self.assertEqual(bundle["settings_version"], CURRENT_SETTINGS_VERSION)
        self.assertEqual(bundle["favorite_sectors"], ["Banks", "Cement"])
        self.assertIn("OGDC", bundle["favorite_stocks"])
        self.assertEqual(len(bundle["watchlist_groups"]), 3)
        self.assertEqual(len(bundle["price_alerts"]), 1)

        reg2 = self.client.post("/api/auth/register", json={"email": "persist-u2@test.local", "password": "temporary-test-password"})
        self.assertEqual(reg2.status_code, 201)
        h2 = {"Authorization": f"Bearer {reg2.json()['access_token']}"}
        imp = self.client.post("/api/user/import", headers=h2, json=bundle)
        self.assertEqual(imp.status_code, 200)

        exp2 = self.client.get("/api/user/export", headers=h2).json()
        self.assertEqual(exp2["favorite_sectors"], ["Banks", "Cement"])
        self.assertIn("OGDC", exp2["favorite_stocks"])
        self.assertEqual(exp2["watchlist_groups"][0]["name"], "Energy Core")
        self.assertEqual(exp2["price_alerts"][0]["target_price"], 325.0)
        self.assertEqual(exp2["sector_returns_settings"]["topN"], "5")

        # Cleanup group
        del_g = self.client.delete(f"/api/watchlist/groups/{gid}", headers=headers)
        self.assertEqual(del_g.status_code, 200)
        self.assertEqual(
            self.client.delete(f"/api/watchlist/groups/{second_group.json()['item']['id']}", headers=headers).status_code,
            200,
        )
        self.assertEqual(
            self.client.delete(f"/api/watchlist/groups/{broad_group.json()['item']['id']}", headers=headers).status_code,
            200,
        )

    def test_kse100_real_history_never_simulates_intraday(self):
        fake_index_payload = {
            "index_id": "KSE100",
            "ts": "2026-12-01T12:09:15.129Z",
            "value": 177581.48,
            "change": 842.32,
            "change_pct": 0.48,
            "as_of": "2026-12-01",
            "range_1y": {"low": 173886.68, "high": 179335.24},
            "history": [
                {"date": "2026-11-28", "value": 176739.16},
                {"date": "2026-12-01", "value": 177581.48},
            ],
        }
        p = PSXLensProviderAdapter()
        with patch.object(p, "_kse100_bundle", return_value=(fake_index_payload, type("R", (), {"cache_status": "HIT"})(), {"freshness_status": "DELAYED"}, None)):
            daily = p.history("KSE100", "1D")
            self.assertEqual(len(daily["items"]), 2)
            self.assertFalse(daily["no_data"])
            self.assertEqual(daily["items"][-1]["close"], 177581.48)
            self.assertNotEqual(daily["data_source"], "DEMO")

            for tf in ("5M", "15M", "1H", "4H"):
                intraday = p.history("KSE100", tf)
                self.assertEqual(intraday["items"], [])
                self.assertTrue(intraday["no_data"])
                self.assertEqual(intraday["message"], "No data available for KSE-100")
                self.assertNotEqual(intraday["data_source"], "DEMO")

    def test_partial_setting_saves_never_overwrite_unrelated_settings(self):
        reg = self.client.post("/api/auth/register", json={"email": "partial-iso@test.local", "password": "temporary-test-password"})
        self.assertEqual(reg.status_code, 201)
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Seed initial values across independent domains
        self.assertEqual(
            self.client.put("/api/favorites/sectors", headers=headers, json={"sector": "Banks", "is_favorite": True}).status_code,
            200,
        )
        self.assertEqual(
            self.client.put("/api/preferences", headers=headers, json={"app_settings": {"lastSector": "Banks", "openChartWith": "kse100"}}).status_code,
            200,
        )
        self.assertEqual(
            self.client.put("/api/sector-returns/settings", headers=headers, json={"kingsOnly": False, "topN": "5"}).status_code,
            200,
        )
        self.assertEqual(
            self.client.put("/api/screener/settings", headers=headers, json={"savedStrategies": [{"id": "s1", "name": "MyRSI", "filters": {}}]}).status_code,
            200,
        )

        # Updating chart visuals must never overwrite favorite sectors or lastSector
        chart_res = self.client.put(
            "/api/preferences",
            headers=headers,
            json={"chart_settings": json.dumps({"timeframe": "1W", "indicators": {"rsi": {"enabled": True}}, "favoriteSectors": [], "lastSector": "Cement"})},
        )
        self.assertEqual(chart_res.status_code, 200)
        prefs = self.client.get("/api/preferences", headers=headers).json()
        self.assertEqual(prefs["favorite_sectors"], ["Banks"])
        self.assertEqual(prefs["app_settings"]["lastSector"], "Banks")

        # Updating only kingsOnly must preserve topN
        sr_res = self.client.put("/api/sector-returns/settings", headers=headers, json={"kingsOnly": True})
        self.assertEqual(sr_res.status_code, 200)
        self.assertTrue(sr_res.json()["settings"]["kingsOnly"])
        self.assertEqual(sr_res.json()["settings"]["topN"], "5")

        # Updating screener filter boxes must preserve savedStrategies
        scr_res = self.client.put("/api/screener/settings", headers=headers, json={"rsiDaily": {"active": True, "op": "over", "min": "60", "max": "70"}})
        self.assertEqual(scr_res.status_code, 200)
        scr_fetched = self.client.get("/api/screener/settings", headers=headers).json()["settings"]
        self.assertEqual(len(scr_fetched["savedStrategies"]), 1)
        self.assertEqual(scr_fetched["rsiDaily"]["min"], "60")

    def test_postgres_url_normalization_and_idempotent_migration(self):
        from scripts.migrate_sqlite_to_postgres import migrate_sqlite_to_target, normalize_target_url, redact_url

        raw_neon = "\"psql 'postgresql+psycopg2://neondb_owner:secretpass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require'\""
        self.assertNotIn("secretpass", redact_url("postgresql://neondb_owner:secretpass@ep-demo.neon.tech/neondb"))

        # Check psql/quote/psycopg2 normalization directly on standard quoted Neon string
        norm_url, c_args = normalize_target_url(
            "psql 'postgresql+psycopg2://neondb_owner:secretpass@ep-demo-pooler.us-east-2.aws.neon.tech/neondb?sslmode=require&channel_binding=require'"
        )
        self.assertTrue(norm_url.startswith("postgresql+pg8000://") or norm_url.startswith("postgresql+psycopg2://"))
        self.assertNotIn("channel_binding", norm_url)
        if norm_url.startswith("postgresql+pg8000://"):
            self.assertIn("ssl_context", c_args)
            self.assertEqual(c_args.get("timeout"), 15)

        # Also verify _resolve_database_url extracts wrapped/quoted/multiline Neon snippets safely
        from app.database.session import _resolve_database_url

        wrapped = 'DATABASE_URL="psql \'postgresql://neondb_owner:secretpass@ep-demo.aws.neon.tech/neondb?sslmode=require&channel_binding=require\'"'
        with patch.dict(os.environ, {"DATABASE_URL": wrapped}):
            resolved_url, resolved_args = _resolve_database_url()
            self.assertTrue(resolved_url.startswith("postgresql+"))
            self.assertNotIn("channel_binding", resolved_url)

        with patch.dict(os.environ, {"DATABASE_URL": "https://console.neon.tech/app/projects/123"}):
            with self.assertRaises(ValueError) as ctx:
                _resolve_database_url()
            self.assertIn("scheme=https", str(ctx.exception))

        # When DATABASE_URL holds an invalid value, fall back to valid POSTGRES_URL/NEON_DATABASE_URL
        with patch.dict(
            os.environ,
            {
                "DATABASE_URL": "invalid_80_char_token_without_scheme_or_at_sign",
                "POSTGRES_URL": "postgresql://neondb_owner:secretpass@ep-demo.aws.neon.tech/neondb?sslmode=require",
            },
        ):
            fb_url, _ = _resolve_database_url()
            self.assertTrue(fb_url.startswith("postgresql+"))

        # Idempotent migration from active SQLite DB into a fresh target DB (run twice -> 0 duplicates on run 2)
        from app.database.session import DATABASE_URL as ACTIVE_DB_URL

        active_sqlite_path = Path(ACTIVE_DB_URL.replace("sqlite:///", ""))
        src_db = Path(self.temp_dir.name) / "mig_src.db"
        dst_db = Path(self.temp_dir.name) / "mig_dst.db"
        shutil.copy2(active_sqlite_path, src_db)
        first = migrate_sqlite_to_target(src_db, f"sqlite:///{dst_db.as_posix()}")
        self.assertGreater(first["users"]["inserted"], 0)
        self.assertGreater(first["stocks"]["inserted"], 0)
        second = migrate_sqlite_to_target(src_db, f"sqlite:///{dst_db.as_posix()}")
        self.assertEqual(second["users"]["inserted"], 0)
        self.assertEqual(second["stocks"]["inserted"], 0)
        self.assertEqual(second["user_preferences"]["inserted"], 0)
        self.assertEqual(second["screener_settings"]["inserted"], 0)

    def test_chart_pane_heights_log_scale_and_watchlist_group_isolation(self):
        reg = self.client.post("/api/auth/register", json={"email": "chart-wl@test.local", "password": "temporary-test-password"})
        self.assertEqual(reg.status_code, 201)
        headers = {"Authorization": f"Bearer {reg.json()['access_token']}"}

        # Bug 1 & Log scale: persist custom RSI height ratio and logScale alongside 60/40 bands
        chart_doc = {
            "settingsVersion": 3,
            "styleV3Applied": True,
            "timeframe": "1D",
            "logScale": True,
            "paneHeights": {"rsiRatio": 0.42},
            "indicators": {
                "rsi": {"enabled": True, "upperLevel": 60, "lowerLevel": 40, "lineWidth": 2},
            },
        }
        put_pref = self.client.put(
            "/api/preferences",
            headers=headers,
            json={"chart_settings": json.dumps(chart_doc)},
        )
        self.assertEqual(put_pref.status_code, 200)
        got_pref = self.client.get("/api/preferences", headers=headers).json()
        parsed_chart = json.loads(got_pref["chart_settings"])
        self.assertEqual(parsed_chart["settingsVersion"], 3)
        self.assertTrue(parsed_chart["styleV3Applied"])
        self.assertTrue(parsed_chart["logScale"])
        self.assertEqual(parsed_chart["paneHeights"]["rsiRatio"], 0.42)
        self.assertEqual(parsed_chart["indicators"]["rsi"]["lineWidth"], 2)
        self.assertEqual(parsed_chart["indicators"]["rsi"]["upperLevel"], 60)
        self.assertEqual(parsed_chart["indicators"]["rsi"]["lowerLevel"], 40)

        # Bug 2: Watchlist groups multi-membership, duplicate rename 409 guard, remove/delete leaves All Saved intact
        add_wl = self.client.post("/api/watchlist", headers=headers, json={"symbol": "OGDC"})
        self.assertEqual(add_wl.status_code, 201)
        g1 = self.client.post("/api/watchlist/groups", headers=headers, json={"name": "PPOO", "symbols": []})
        self.assertEqual(g1.status_code, 201)
        g1_id = g1.json()["item"]["id"]
        g2 = self.client.post("/api/watchlist/groups", headers=headers, json={"name": "Tech", "symbols": []})
        self.assertEqual(g2.status_code, 201)
        g2_id = g2.json()["item"]["id"]

        for sym in ("OGDC", "HBL", "FCCL"):
            r = self.client.post(f"/api/watchlist/groups/{g1_id}/stocks", headers=headers, json={"symbol": sym})
            self.assertEqual(r.status_code, 201)
        # Multi-group membership for OGDC
        r2 = self.client.post(f"/api/watchlist/groups/{g2_id}/stocks", headers=headers, json={"symbol": "OGDC"})
        self.assertEqual(r2.status_code, 201)

        # Duplicate rename conflict returns 409 instead of 500
        dup_rename = self.client.patch(f"/api/watchlist/groups/{g1_id}", headers=headers, json={"name": "Tech"})
        self.assertEqual(dup_rename.status_code, 409)

        # Remove one stock from PPOO, confirm All Saved OGDC stays intact
        rem = self.client.delete(f"/api/watchlist/groups/{g1_id}/stocks/OGDC", headers=headers)
        self.assertEqual(rem.status_code, 200)
        self.assertEqual(rem.json()["item"]["symbols"], ["HBL", "FCCL"])

        # Delete PPOO group, confirm All Saved still holds OGDC
        del_grp = self.client.delete(f"/api/watchlist/groups/{g1_id}", headers=headers)
        self.assertEqual(del_grp.status_code, 200)
        wl_after = self.client.get("/api/watchlist", headers=headers).json()["items"]
        self.assertTrue(any(item["symbol"] == "OGDC" for item in wl_after))


if __name__ == "__main__":
    unittest.main()
