import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import sys

PYTHON_DIR = Path(__file__).resolve().parents[1] / "app" / "src" / "main" / "python"
sys.path.insert(0, str(PYTHON_DIR))
import native_api
import brs_services


class BrsNativeBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name) / "Boursek"
        self.previous_env = {name: os.environ.get(name) for name in (
            "BOURSEK_HOME", "BOURSEK_RUNTIME_MODE", "BOURSEK_BRS_API_KEY",
            "BOURSEK_BRS_API_KEY_FILE", "BOURSEK_FUNDAI_API_KEY", "BOURSEK_FUNDAI_API_KEY_FILE"
        )}
        native_api.configure(str(self.home), "TEST_BRS_SECRET_123456789", "")

    def tearDown(self):
        native_api.stop_monitor()
        for name, value in self.previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.temp.cleanup()

    def test_api_catalog_bridge(self):
        catalog = json.loads(native_api.brs_api_catalog_json())
        ids = {item["id"] for item in catalog}
        self.assertIn("all_symbols", ids)
        self.assertIn("codal", ids)
        self.assertIn("ime_physical", ids)

    def test_fetch_bridge_reads_keystore_injected_runtime_key_and_persists(self):
        payload = {
            "successful": True,
            "status": "success",
            "data": [{"l18": "شتران", "pc": 4529}],
            "account": {"usage_today": 2, "usage_today_limit": 20,
                        "usage_5min": 3, "usage_5min_limit": 300,
                        "request_block": 0}
        }
        with patch.object(brs_services, "run_rate_limited", side_effect=lambda fn: fn()):
            with patch.object(brs_services, "_http_json", return_value=(payload, 200, 15.0)):
                result = json.loads(native_api.brs_api_fetch_json("symbol", "شتران"))
        self.assertTrue(result["ok"])
        self.assertEqual(result["row_count"], 1)
        self.assertEqual(result["snapshot_id"], 1)
        usage = json.loads(native_api.brs_api_usage_json())
        self.assertEqual(usage["snapshot_count"], 1)
        self.assertEqual(usage["quota"]["usage_today_limit"], 20)

    def test_all_symbols_fetch_uses_normalized_datacore_ingestion(self):
        with patch.object(native_api.core, "sync_brs_market", return_value=(1619, 1600)) as sync:
            result = json.loads(native_api.brs_api_fetch_json("all_symbols"))
        sync.assert_called_once()
        self.assertTrue(result["ok"])
        self.assertTrue(result["normalized"])
        self.assertEqual(result["row_count"], 1619)
        self.assertEqual(result["stored_instruments"], 1600)

    def test_fetch_bridge_persists_quota_metadata_when_api_rejects(self):
        quota = {"usage_today": 20, "usage_today_limit": 20,
                 "usage_5min": 300, "usage_5min_limit": 300, "request_block": 3}
        error = brs_services.BRSServiceError("rate limit", 429, "rate_limit", quota)
        with patch.object(brs_services, "fetch_and_store", side_effect=error):
            result = json.loads(native_api.brs_api_fetch_json("codal"))
        self.assertFalse(result["ok"])
        self.assertEqual(result["http_status"], 429)
        self.assertEqual(result["quota"]["request_block"], 3)
        usage = json.loads(native_api.brs_api_usage_json())
        self.assertEqual(usage["quota"]["request_block"], 3)
        self.assertEqual(usage["latest"]["response_status"], "rate_limit")

    def test_symbol_detail_exposes_normalized_brs_metrics(self):
        import boursek_core as core
        con = core.connect_db()
        try:
            src = core.source_id(con, "BRS")
            instrument_id = core.get_or_upsert_instrument(con, "BRS", {
                "l18": "شتران", "l30": "پالایش نفت تهران", "isin": "IRTEST0001",
                "cs": "فرآورده‌های نفتی", "cs_id": 23, "bvol": 12345
            })
            con.execute("""INSERT INTO brs_security_metrics(instrument_id,source_id,observed_at,shares_outstanding,
                base_volume,market_value_native,eps_native,pe_ratio,last_price_change,last_price_change_pct,
                close_price_change,close_price_change_pct,allowed_min_price,allowed_max_price,metrics_unit,unit_validation)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""", (instrument_id,src,"2026-12-11T08:00:00+00:00",1000000,12345,9000000,908,4.98,70,1.15,60,1.0,4000,4500,"provider_native","unverified"))
            con.commit()
        finally:
            con.close()
        detail = json.loads(native_api.symbol_detail_json("شتران"))
        self.assertEqual(detail["market_metrics"]["eps_native"], 908)
        self.assertEqual(detail["market_metrics"]["last_price_change"], 70)
        self.assertEqual(detail["market_metrics"]["last_price_change_pct"], 1.15)
        self.assertEqual(detail["market_metrics"]["close_price_change"], 60)
        self.assertEqual(detail["market_metrics"]["close_price_change_pct"], 1.0)
        self.assertEqual(detail["market_metrics"]["unit_validation"], "unverified")

    def test_fetch_bridge_returns_safe_validation_error(self):
        result = json.loads(native_api.brs_api_fetch_json("symbol", ""))
        self.assertFalse(result["ok"])
        self.assertIn("نماد", result["error"])
        self.assertNotIn("TEST_BRS_SECRET_123456789", json.dumps(result))


if __name__ == "__main__":
    unittest.main()
