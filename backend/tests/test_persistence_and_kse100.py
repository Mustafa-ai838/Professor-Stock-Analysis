"""Regression tests for cross-session persistence, schema migration, export/import, and real KSE-100 default."""

import os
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

        # Export full backup and import into fresh second account
        export_res = self.client.get("/api/user/export", headers=headers)
        self.assertEqual(export_res.status_code, 200)
        bundle = export_res.json()
        self.assertEqual(bundle["settings_version"], CURRENT_SETTINGS_VERSION)
        self.assertEqual(bundle["favorite_sectors"], ["Banks", "Cement"])
        self.assertIn("OGDC", bundle["favorite_stocks"])
        self.assertEqual(len(bundle["watchlist_groups"]), 1)
        self.assertEqual(len(bundle["price_alerts"]), 1)

        reg2 = self.client.post("/api/auth/register", json={"email": "persist-u2@test.local", "password": "temporary-test-password"})
        self.assertEqual(reg2.status_code, 201)
        h2 = {"Authorization": f"Bearer {reg2.json()['access_token']}"}
        imp = self.client.post("/api/user/import", headers=h2, json=bundle)
        self.assertEqual(imp.status_code, 200)

        exp2 = self.client.get("/api/user/export", headers=h2).json()
        self.assertEqual(exp2["favorite_sectors"], ["Banks", "Cement"])
        self.assertIn("OGDC", exp2["favorite_stocks"])
        self.assertEqual(exp2["watchlist_groups"][0]["name"], "Core Energy")
        self.assertEqual(exp2["price_alerts"][0]["target_price"], 325.0)
        self.assertEqual(exp2["sector_returns_settings"]["topN"], "5")

        # Cleanup group
        del_g = self.client.delete(f"/api/watchlist/groups/{gid}", headers=headers)
        self.assertEqual(del_g.status_code, 200)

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


if __name__ == "__main__":
    unittest.main()
