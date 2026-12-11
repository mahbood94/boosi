import json
import os
import sqlite3
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app' / 'src' / 'main' / 'python'))
import boursek_core as core
import boursek_intelligence as intel


class IntelligenceTests(unittest.TestCase):
    def setUp(self):
        os.environ['LOCALAPPDATA'] = tempfile.mkdtemp(prefix='boursek-intel-test-')
        core.init_db()
        self.con = core.connect_db()
        self.brs_id = core.source_id(self.con, 'BRS')

    def tearDown(self):
        self.con.close()

    def add_instrument(self, symbol='فولاد'):
        return core.get_or_upsert_instrument(self.con, 'BRS', {
            'l18': symbol, 'l30': symbol, 'isin': 'IR0000000001' if symbol == 'فولاد' else None,
            'cs': 'فلزات اساسی', 'id': 12345,
        })

    def test_extension_schema_and_runtime(self):
        tables = {r[0] for r in self.con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertIn('strategy_decisions', tables)
        self.assertIn('decision_outcomes', tables)
        self.assertIn('monitor_cycles', tables)
        self.assertIn('portfolio_transactions', tables)
        self.assertIn('monitor_runtime', tables)
        status = intel.latest_monitor_status(self.con)
        self.assertFalse(status['runtime']['is_running'])

    def test_fifo_portfolio_ledger_and_export_report(self):
        iid = self.add_instrument()
        intel.add_portfolio_transaction(self.con, symbol='فولاد', side='BUY', quantity=100,
                                        unit_price=100, fees=10, taxes=0, mode='real',
                                        currency='IRT', price_unit='IRT', executed_at='2026-12-01T10:00:00+03:30')
        intel.add_portfolio_transaction(self.con, symbol='فولاد', side='SELL', quantity=40,
                                        unit_price=120, fees=5, taxes=0, mode='real',
                                        currency='IRT', price_unit='IRT', executed_at='2026-12-02T10:00:00+03:30')
        positions = intel.reconstruct_positions(self.con)
        self.assertEqual(len(positions['positions']), 1)
        self.assertAlmostEqual(positions['positions'][0]['quantity'], 60)
        self.assertEqual(len(positions['realized_trades']), 1)
        self.assertGreater(positions['summary']['realized_pnl'], 0)
        report_path = intel.export_report_bundle(self.con, days=30,
                         output=str(Path(os.environ['LOCALAPPDATA']) / 'test-report.zip'))
        self.assertTrue(report_path.exists())
        with zipfile.ZipFile(report_path) as zf:
            names = set(zf.namelist())
            self.assertIn('report.json', names)
            self.assertIn('decisions.csv', names)
            payload = json.loads(zf.read('report.json').decode('utf-8'))
            self.assertEqual(payload['performance']['portfolio']['by_mode']['real']['closed_matches'], 1)
            self.assertIn('forward_signal_outcomes_by_horizon', payload['performance'])
            self.assertIn('decision_outcomes.csv', names)
            self.assertIn('rotation_outcomes.csv', names)
            self.assertIn('پیشرو نامزدهای خرید', zf.read('report.html').decode('utf-8'))
            self.assertNotIn('brs_api_key', zf.read('report.json').decode('utf-8'))

    def test_market_scanner_scores_and_forward_outcomes(self):
        iid = self.add_instrument()
        now = datetime.now(timezone.utc).isoformat(timespec='seconds')
        # 60 rising historical sessions, newest first query order will be handled by scanner.
        for n in range(60):
            date = f'1405-07-{n+1:02d}'
            close = 1000 + n * 5
            self.con.execute("""
              INSERT INTO daily_bars(instrument_id,trade_date,trade_date_calendar,source_id,price_basis,
                open_price,high_price,low_price,close_price,last_price,volume,price_unit,value_unit,
                unit_validation,quality_status,fetched_at)
              VALUES(?,?,'jalali',?,'raw',?,?,?,?,?,?, 'provider_native','provider_native','unverified','basic_validated',?)
            """, (iid, date, self.brs_id, close-2, close+5, close-5, close, close, 100000, now))
        # Add a fresh current market snapshot. Source time is required for eligibility;
        # fetch time alone must not make an old provider quote look current.
        source_time = datetime.now(intel.IRAN_TZ).strftime('%H:%M:%S')
        self.con.execute("""
          INSERT INTO quote_snapshots(instrument_id,source_id,quote_time,last_price,close_price,previous_close,
            volume,traded_value,trade_count,status,source_time_text,fetched_at)
          VALUES(?,?,?,1305,1300,1290,250000,325000000,1000,'market_snapshot',?,?)
        """, (iid, self.brs_id, now, source_time, now))
        self.con.execute("""
          INSERT INTO client_type_snapshots(instrument_id,source_id,observed_at,individual_buy_count,individual_sell_count,
            individual_buy_volume,individual_sell_volume,value_unit,unit_validation,source_time_text)
          VALUES(?,?,?,?,?,?,?,'provider_native','unverified',?)
        """, (iid, self.brs_id, now, 100, 100, 150000, 50000, source_time))
        self.con.execute("""
          INSERT INTO client_type_daily(instrument_id,trade_date,source_id,individual_buy_count,individual_sell_count,
            individual_buy_volume,individual_sell_volume,individual_net_flow_native,value_unit,unit_validation)
          VALUES(?,? ,?,100,100,150000,50000,100000000,'provider_native','unverified')
        """, (iid, '1405-07-60', self.brs_id))
        self.con.commit()
        result = intel.scan_market(self.con, stale_minutes=120)
        self.assertEqual(result['scored'], 1)
        self.assertEqual(len(result['eligible']), 1)
        # Without a provider timestamp, a freshly fetched but stale quote must be excluded.
        self.con.execute("UPDATE quote_snapshots SET source_time_text=NULL WHERE instrument_id=?", (iid,))
        self.con.commit()
        stale_result = intel.scan_market(self.con, stale_minutes=120, create_decisions=False)
        self.assertEqual(len(stale_result['eligible']), 0)
        decision = self.con.execute("SELECT decision_id,signal_trade_date FROM strategy_decisions WHERE decision_type='BUY_CANDIDATE'").fetchone()
        self.assertIsNotNone(decision)
        # Add 20 future sessions to evaluate 5/10/20-session outcomes.
        for n in range(20):
            date = f'1405-08-{n+1:02d}'
            close = 1300 + n * 4
            self.con.execute("""
              INSERT INTO daily_bars(instrument_id,trade_date,trade_date_calendar,source_id,price_basis,
                open_price,high_price,low_price,close_price,last_price,volume,price_unit,value_unit,
                unit_validation,quality_status,fetched_at)
              VALUES(?,?,'jalali',?,'raw',?,?,?,?,?,?, 'provider_native','provider_native','unverified','basic_validated',?)
            """, (iid, date, self.brs_id, close-1, close+3, close-3, close, close, 110000, now))
        intel._update_decision_outcomes(self.con, self.brs_id)
        outcomes = self.con.execute("SELECT horizon_sessions,return_pct FROM decision_outcomes WHERE decision_id=? ORDER BY horizon_sessions", (decision['decision_id'],)).fetchall()
        self.assertEqual([x['horizon_sessions'] for x in outcomes], [5, 10, 20])


    def test_bounded_history_backfill_queue(self):
        iid1 = self.add_instrument('فولاد')
        iid2 = core.get_or_upsert_instrument(self.con, 'BRS', {'l18':'فملی','l30':'ملی مس ایران','isin':'IR0000000002','cs':'فلزات اساسی','id':12346})
        now = intel.utc_now()
        for iid, value in ((iid1, 2000000), (iid2, 1000000)):
            self.con.execute("INSERT INTO quote_snapshots(instrument_id,source_id,quote_time,last_price,volume,traded_value,fetched_at) VALUES(?,?,?,?,?,?,?)",
                             (iid,self.brs_id,now,1000,10000,value,now))
        self.con.commit()
        old = core.sync_brs_history
        old_session = intel.market_session_state
        core.sync_brs_history = lambda keys, symbol: {'price_rows': 500, 'flow_rows': 400, 'inserted_total_rows': 900}
        intel.market_session_state = lambda con: {'is_trading_day': True}
        try:
            result = intel.backfill_history_batch({'brs_api_key':'not-real'}, max_symbols=1, min_bars=20, request_gap_seconds=0)
        finally:
            core.sync_brs_history = old
            intel.market_session_state = old_session
        self.assertEqual(result['selected'], 1)
        self.assertEqual(result['succeeded'], 1)
        row = self.con.execute("SELECT status,price_rows,flow_rows FROM history_backfill_state").fetchone()
        self.assertEqual(tuple(row), ('success',500,400))

    def test_rotation_outcomes_compare_replacement_with_held_stock(self):
        held_id = self.add_instrument('فولاد')
        candidate_id = core.get_or_upsert_instrument(self.con, 'BRS', {
            'l18': 'فملی', 'l30': 'ملی مس ایران', 'isin': 'IR0000000002', 'cs': 'فلزات اساسی', 'id': 12346,
        })
        cur = self.con.execute("""
          INSERT INTO rotation_reviews(observed_at,held_instrument_id,candidate_instrument_id,held_score,candidate_score,
            score_gap,estimated_round_trip_cost_pct,proposed_fraction_pct,persistence_cycles,status,rationale_json,model_version)
          VALUES(?, ?, ?, 55, 80, 25, 1.5, 25, 3, 'persistent_candidate', '{}', 'test')
        """, (intel.utc_now(), held_id, candidate_id))
        rotation_id = cur.lastrowid
        self.con.execute("""
          INSERT INTO rotation_trade_references(rotation_id,held_trade_date,candidate_trade_date,
            held_reference_price,candidate_reference_price,source_id,captured_at)
          VALUES(?, '1405-07-01','1405-07-01',100,200,?,?)
        """, (rotation_id, self.brs_id, intel.utc_now()))
        for n in range(1, 21):
            date = f'1405-07-{n+1:02d}'
            for iid, close in ((held_id, 100 + n), (candidate_id, 200 + n * 4)):
                self.con.execute("""
                  INSERT INTO daily_bars(instrument_id,trade_date,trade_date_calendar,source_id,price_basis,
                    open_price,high_price,low_price,close_price,last_price,volume,price_unit,value_unit,
                    unit_validation,quality_status,fetched_at)
                  VALUES(?,?,'jalali',?,'raw',?,?,?,?,?,?, 'provider_native','provider_native','unverified','basic_validated',?)
                """, (iid, date, self.brs_id, close-1, close+2, close-2, close, close, 100000, intel.utc_now()))
        self.con.commit()
        updated = intel._update_rotation_outcomes(self.con, self.brs_id)
        self.assertEqual(updated, 3)
        row = self.con.execute("SELECT relative_outperformance_pct,relative_after_cost_pct FROM rotation_outcomes WHERE rotation_id=? AND horizon_sessions=5", (rotation_id,)).fetchone()
        self.assertAlmostEqual(row['relative_outperformance_pct'], 5.0)
        self.assertAlmostEqual(row['relative_after_cost_pct'], 3.5)

    def test_monitor_refuses_duplicate_live_process(self):
        now = intel.utc_now()
        self.con.execute("UPDATE monitor_runtime SET process_id=?,heartbeat_at=?,interval_seconds=300,state='waiting' WHERE singleton_id=1",
                         (__import__('os').getpid(), now))
        self.con.commit()
        with self.assertRaisesRegex(RuntimeError, 'نمونه دیگر'):
            intel.monitor_loop({'brs_api_key':'not-called'}, interval_seconds=300, once=True)

    def test_sell_cannot_exceed_recorded_long_position(self):
        iid = self.add_instrument()
        intel.add_portfolio_transaction(self.con, symbol='فولاد', side='BUY', quantity=10,
                                        unit_price=100, mode='real', currency='IRT', price_unit='IRT')
        with self.assertRaises(ValueError):
            intel.add_portfolio_transaction(self.con, symbol='فولاد', side='SELL', quantity=11,
                                            unit_price=110, mode='real', currency='IRT', price_unit='IRT')


if __name__ == '__main__':
    unittest.main(verbosity=2)
