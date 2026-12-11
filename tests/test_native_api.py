import json
import tempfile
import unittest
import threading
import zipfile
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "src" / "main" / "python"))
import native_api
import boursek_intelligence as intelligence


class NativeApiContractTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name) / "Boursek"
        native_api.configure(str(self.home), "TEST_BRS_KEY_0123456789", "")

    def tearDown(self):
        native_api.stop_monitor()
        self.temp.cleanup()

    def test_android_runtime_is_configured_without_plaintext_secret_file(self):
        result = json.loads(native_api.health_json())
        self.assertTrue(result["ok"])
        self.assertEqual(result["runtime"], "android-native")
        self.assertTrue((self.home / "data" / "boursek.sqlite3").exists())
        self.assertFalse((self.home / "secrets.local.json").exists())
        self.assertFalse((self.home / "secrets.dpapi").exists())

    def test_dashboard_contracts_return_json(self):
        summary = json.loads(native_api.summary_json())
        self.assertEqual(summary["runtime"]["mode"], "android-native")
        self.assertIn("instruments", summary["counts"])
        self.assertIsInstance(json.loads(native_api.symbols_json("", 10)), list)
        self.assertIsInstance(json.loads(native_api.opportunities_json(10)), list)
        portfolio = json.loads(native_api.portfolio_json(""))
        self.assertIn("positions", portfolio)

    def test_symbol_detail_returns_safe_not_found_contract(self):
        result = json.loads(native_api.symbol_detail_json("نماد-ناموجود"))
        self.assertEqual(result.get("error"), "symbol_not_found")
        self.assertEqual(result.get("symbol"), "نماد-ناموجود")

    def test_backup_restore_roundtrip(self):
        backup = Path(self.temp.name) / "backup.sqlite3"
        native_api.backup_database(str(backup))
        self.assertTrue(backup.is_file())
        result = native_api.restore_database(str(backup))
        self.assertTrue(result.endswith("boursek.sqlite3"))
        self.assertEqual(json.loads(native_api.health_json())["integrity"], "ok")

    def test_report_export_and_monitor_controls_have_safe_contract(self):
        status = json.loads(native_api.monitor_json())
        self.assertIn("status", status)
        self.assertEqual(json.loads(native_api.monitor_active_json())["active"], False)
        self.assertEqual(json.loads(native_api.stop_monitor())["ok"], True)
        report = Path(self.temp.name) / "report.zip"
        native_api.export_report(str(report), 7)
        self.assertTrue(report.is_file())
        with zipfile.ZipFile(report) as archive:
            self.assertTrue(archive.namelist())

    def test_monitor_stop_event_exits_without_network_call(self):
        stop = threading.Event()
        stop.set()
        self.assertEqual(intelligence.monitor_loop({"brs_api_key": "dummy"}, stop_event=stop), 0)
        self.assertFalse(native_api.monitor_active())


if __name__ == "__main__":
    unittest.main()
