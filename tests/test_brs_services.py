import json
import sqlite3
from io import BytesIO
from email.message import Message
from urllib.error import HTTPError
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "src" / "main" / "python"))
import brs_services

TEST_KEY = "TEST_BRS_SECRET_123456789"


class BrsRequestBuilderTests(unittest.TestCase):
    def test_catalog_includes_all_requested_service_families(self):
        expected = {
            "all_symbols", "index", "index_otc", "index_selected", "symbol", "nav",
            "tsetmc_option", "transaction", "history_price", "history_flow",
            "candles_intraday", "candles_raw", "candles_adjusted", "shareholder",
            "codal", "ime_futures", "ime_option", "ime_certificate", "ime_fund", "ime_physical"
        }
        self.assertTrue(expected.issubset(set(brs_services.API_CATALOG)))

    def test_all_symbols_url_and_no_secret_in_safe_params(self):
        url, safe = brs_services.build_request("all_symbols", key=TEST_KEY)
        parsed = urlparse(url)
        self.assertEqual(parsed.path, "/Tsetmc/AllSymbols.php")
        self.assertEqual(parse_qs(parsed.query)["type"], ["1"])
        self.assertEqual(parse_qs(parsed.query)["key"], [TEST_KEY])
        self.assertNotIn(TEST_KEY, json.dumps(safe))

    def test_symbol_required_and_normalized(self):
        with self.assertRaises(ValueError):
            brs_services.build_request("symbol", key=TEST_KEY)
        url, _ = brs_services.build_request("symbol", key=TEST_KEY, symbol="شتران")
        self.assertEqual(parse_qs(urlparse(url).query)["l18"], ["شتران"])

    def test_history_types_and_candlestick_count(self):
        price, _ = brs_services.build_request("history_price", key=TEST_KEY, symbol="فولاد")
        flow, _ = brs_services.build_request("history_flow", key=TEST_KEY, symbol="فولاد")
        candles, _ = brs_services.build_request("candles_adjusted", key=TEST_KEY, symbol="فولاد", count=99999)
        self.assertEqual(parse_qs(urlparse(price).query)["type"], ["0"])
        self.assertEqual(parse_qs(urlparse(flow).query)["type"], ["1"])
        self.assertEqual(parse_qs(urlparse(candles).query)["count"], ["2000"])

    def test_transaction_date_and_shareholder_routes(self):
        tx, _ = brs_services.build_request("transaction", key=TEST_KEY, symbol="شتران", date="1405-09-20")
        sh, _ = brs_services.build_request("shareholder", key=TEST_KEY, symbol="شتران", date="1405-09-20")
        self.assertEqual(parse_qs(urlparse(tx).query)["date"], ["1405-09-20"])
        self.assertIn("/Tsetmc/Shareholder.php", sh)

    def test_codal_filters_and_date_field(self):
        url, safe = brs_services.build_request(
            "codal", key=TEST_KEY, symbol="شتران", title="افزایش سرمایه",
            date_start="1405-08-01", date_end="1405-09-01", page=2,
            date_field="date_publish"
        )
        params = parse_qs(urlparse(url).query)
        self.assertEqual(params["l18"], ["شتران"])
        self.assertEqual(params["title"], ["افزایش سرمایه"])
        self.assertEqual(params["date_start"], ["1405-08-01"])
        self.assertEqual(params["date_end"], ["1405-09-01"])
        self.assertEqual(params["page"], ["2"])
        self.assertEqual(params["date_field"], ["date_publish"])
        self.assertNotIn("key", safe)

    def test_codal_date_validation(self):
        with self.assertRaises(ValueError):
            brs_services.build_request("codal", key=TEST_KEY, date_start="1405/01/01")
        with self.assertRaises(ValueError):
            brs_services.build_request("codal", key=TEST_KEY, date_start="1405-09-01", date_end="1405-08-01")
        with self.assertRaises(ValueError):
            brs_services.build_request("codal", key=TEST_KEY, date_field="invalid")
        # Official BrsApi documentation permits either date bound independently.
        start_only, _ = brs_services.build_request("codal", key=TEST_KEY, date_start="1405-08-01")
        end_only, _ = brs_services.build_request("codal", key=TEST_KEY, date_end="1405-08-30")
        self.assertEqual(parse_qs(urlparse(start_only).query)["date_start"], ["1405-08-01"])
        self.assertNotIn("date_end", parse_qs(urlparse(start_only).query))
        self.assertEqual(parse_qs(urlparse(end_only).query)["date_end"], ["1405-08-30"])
        self.assertNotIn("date_start", parse_qs(urlparse(end_only).query))

    def test_persian_date_digits_are_normalized(self):
        url, _ = brs_services.build_request("transaction", key=TEST_KEY, symbol="شتران", date="۱۴۰۵-۰۹-۲۰")
        self.assertEqual(parse_qs(urlparse(url).query)["date"], ["1405-09-20"])

    def test_ime_routes_have_expected_paths(self):
        expected = {
            "ime_futures": "/IME/Futures.php",
            "ime_option": "/IME/Option.php",
            "ime_certificate": "/IME/Certificate.php",
            "ime_fund": "/IME/Fund.php",
            "ime_physical": "/IME/Physical.php",
            "nav": "/Tsetmc/Nav.php",
            "tsetmc_option": "/Tsetmc/Option.php",
        }
        for dataset, path in expected.items():
            with self.subTest(dataset=dataset):
                extra = {"symbol": "شتران"} if dataset == "nav" else {}
                url, _ = brs_services.build_request(dataset, key=TEST_KEY, date_start="1405-01-01", date_end="1405-01-02", **extra)
                self.assertEqual(urlparse(url).path, path)

    def test_ime_physical_date_filters_are_independently_optional(self):
        start_only, _ = brs_services.build_request("ime_physical", key=TEST_KEY, date_start="1405-01-01")
        end_only, _ = brs_services.build_request("ime_physical", key=TEST_KEY, date_end="1405-01-30")
        self.assertEqual(parse_qs(urlparse(start_only).query)["date_start"], ["1405-01-01"])
        self.assertNotIn("date_end", parse_qs(urlparse(start_only).query))
        self.assertEqual(parse_qs(urlparse(end_only).query)["date_end"], ["1405-01-30"])
        self.assertNotIn("date_start", parse_qs(urlparse(end_only).query))
        with self.assertRaises(ValueError):
            brs_services.build_request("ime_physical", key=TEST_KEY, date_start="1405-02-01", date_end="1405-01-30")
        both, _ = brs_services.build_request("ime_physical", key=TEST_KEY, date_start="1405-01-01", date_end="1405-01-30")
        self.assertEqual(parse_qs(urlparse(both).query)["date_end"], ["1405-01-30"])


class BrsResponseAndStorageTests(unittest.TestCase):
    def test_extract_single_root_index_record(self):
        payload = {"date": "2026-12-11", "time": "12:30:00", "state": "open",
                   "index": 2500000, "index_change": 12500,
                   "index_equalWeight": 900000, "index_equalWeight_change": 3500}
        rows = brs_services._extract_rows(payload)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["index"], 2500000)

    def test_existing_metrics_table_gets_additive_change_columns(self):
        db = sqlite3.connect(":memory:")
        try:
            db.execute("""CREATE TABLE brs_security_metrics (
                metrics_snapshot_id INTEGER PRIMARY KEY, instrument_id INTEGER, source_id INTEGER,
                observed_at TEXT, shares_outstanding REAL, pe_ratio REAL)""")
            brs_services.ensure_tables(db)
            cols = {row[1] for row in db.execute("PRAGMA table_info(brs_security_metrics)")}
            self.assertTrue({"last_price_change", "last_price_change_pct",
                             "close_price_change", "close_price_change_pct"}.issubset(cols))
        finally:
            db.close()

    def test_rate_limited_requests_are_serialized_until_response_finishes(self):
        import threading
        import time
        old_interval = brs_services.MIN_REQUEST_INTERVAL_SECONDS
        active = 0
        max_active = 0
        state_lock = threading.Lock()
        def request():
            nonlocal active, max_active
            with state_lock:
                active += 1
                max_active = max(max_active, active)
            time.sleep(0.03)
            with state_lock:
                active -= 1
            return "ok"
        results = []
        try:
            brs_services.MIN_REQUEST_INTERVAL_SECONDS = 0
            threads = [threading.Thread(target=lambda: results.append(brs_services.run_rate_limited(request))) for _ in range(3)]
            for thread in threads: thread.start()
            for thread in threads: thread.join(timeout=2)
            self.assertEqual(results, ["ok", "ok", "ok"])
            self.assertEqual(max_active, 1)
        finally:
            brs_services.MIN_REQUEST_INTERVAL_SECONDS = old_interval

    def test_extract_rows_and_quota(self):
        payload = {
            "successful": True,
            "status": "success",
            "data": [{"l18": "شتران", "pc": 4529}],
            "account": {"usage_today": 5, "usage_today_limit": 100, "usage_5min": 7,
                        "usage_5min_limit": 300, "request_block": 0}
        }
        self.assertEqual(brs_services._extract_rows(payload)[0]["l18"], "شتران")
        self.assertEqual(brs_services._quota(payload)["usage_5min_limit"], 300)

    def test_no_data_response_is_valid(self):
        with patch.object(brs_services, "run_rate_limited", side_effect=lambda fn: fn()):
            with patch.object(brs_services, "_http_json", return_value=({"status": "no_data", "successful": False, "data": []}, 200, 30.0)):
                result = brs_services.request_json("codal", key=TEST_KEY)
        self.assertTrue(result["ok"])
        self.assertTrue(result["no_data"])
        self.assertEqual(result["row_count"], 0)

    def test_fetch_persists_payload_without_api_key(self):
        payload = {
            "successful": True, "status": "success",
            "data": [{"l18": "شتران", "pc": 4529, "api_key": TEST_KEY}],
            "account": {"usage_today": 3, "usage_today_limit": 20, "usage_5min": 4,
                        "usage_5min_limit": 300, "request_block": 0}
        }
        db = sqlite3.connect(":memory:")
        try:
            with patch.object(brs_services, "run_rate_limited", side_effect=lambda fn: fn()):
                with patch.object(brs_services, "_http_json", return_value=(payload, 200, 42.5)):
                    result = brs_services.fetch_and_store(db, "symbol", key=TEST_KEY, symbol="شتران")
            self.assertTrue(result["ok"])
            self.assertEqual(result["row_count"], 1)
            stored = db.execute("SELECT payload_json,quota_json FROM brs_api_snapshots").fetchone()
            self.assertNotIn(TEST_KEY, stored[0])
            self.assertIn("[REDACTED]", stored[0])
            self.assertNotIn(TEST_KEY, stored[1])
            self.assertEqual(result["snapshot_id"], 1)
        finally:
            db.close()

    def test_account_usage_summary(self):
        db = sqlite3.connect(":memory:")
        try:
            brs_services.ensure_tables(db)
            self.assertEqual(brs_services.usage_summary(db)["snapshot_count"], 0)
        finally:
            db.close()


    def test_http_429_exposes_quota_without_secret(self):
        error_payload = {
            "successful": False, "status": "rate_limit", "message_error": "rate limited",
            "account": {"usage_today": 20, "usage_today_limit": 20,
                        "usage_5min": 300, "usage_5min_limit": 300, "request_block": 2}
        }
        headers = Message()
        http_error = HTTPError("https://api.brsapi.ir/private?key=" + TEST_KEY, 429,
                               "Too Many Requests", headers,
                               BytesIO(json.dumps(error_payload).encode("utf-8")))

        class FailingOpener:
            def open(self, request, timeout=0):
                raise http_error

        with patch.object(brs_services, "build_opener", return_value=FailingOpener()):
            with self.assertRaises(brs_services.BRSServiceError) as ctx:
                brs_services._http_json("https://api.brsapi.ir/private?key=" + TEST_KEY, TEST_KEY)
        self.assertEqual(ctx.exception.http_status, 429)
        self.assertEqual(ctx.exception.response_status, "rate_limit")
        self.assertEqual(ctx.exception.quota["request_block"], 2)
        self.assertNotIn(TEST_KEY, str(ctx.exception))


    def test_external_all_symbols_snapshot_is_metadata_only(self):
        db = sqlite3.connect(":memory:")
        try:
            payload = {"successful": True, "status": "success",
                       "data": [{"l18": "شتران", "pc": 4529}, {"l18": "فولاد", "pc": 3210}],
                       "account": {"usage_today": 4, "usage_today_limit": 100, "request_block": 0}}
            brs_services.store_external_snapshot(db, "all_symbols", payload,
                                                 key=TEST_KEY, latency_ms=27.3)
            row = db.execute("SELECT row_count,payload_json,payload_hash FROM brs_api_snapshots").fetchone()
            self.assertEqual(row[0], 2)
            self.assertIn("metadata_only", row[1])
            self.assertNotIn("شتران", row[1])
            self.assertEqual(len(row[2]), 64)
        finally:
            db.close()

    def test_quota_event_is_saved_for_later_display(self):
        db = sqlite3.connect(":memory:")
        try:
            quota = {"usage_today": 20, "usage_today_limit": 20, "request_block": 1}
            brs_services.store_quota_event(db, "all_symbols", quota,
                                           http_status=429, response_status="rate_limit")
            summary = brs_services.usage_summary(db)
            self.assertEqual(summary["quota"]["request_block"], 1)
            self.assertEqual(summary["latest"]["response_status"], "rate_limit")
        finally:
            db.close()

    def test_url_or_key_is_not_in_error_output(self):
        with patch.object(brs_services, "run_rate_limited", side_effect=lambda fn: fn()):
            with patch.object(brs_services, "_http_json", side_effect=brs_services.BRSServiceError("request failed")):
                with self.assertRaises(brs_services.BRSServiceError) as ctx:
                    brs_services.request_json("symbol", key=TEST_KEY, symbol="شتران")
        self.assertNotIn(TEST_KEY, str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
