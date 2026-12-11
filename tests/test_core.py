import os
import tempfile
import unittest
from pathlib import Path

os.environ['LOCALAPPDATA'] = tempfile.mkdtemp(prefix='boursek-test-')
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app' / 'src' / 'main' / 'python'))
import boursek_core as core


class FakeBRS(core.BRSClient):
    def __init__(self, key):
        self.key = key
    def all_symbols(self):
        return ([{
            'l18': 'فولاد', 'l30': 'فولاد مبارکه اصفهان', 'isin': 'IR0000000001', 'id': 123,
            'cs': 'فلزات اساسی', 'cs_id': 12, 'time': '12:30:00', 'pl': 6140, 'plc': 70, 'plp': 1.15, 'pc': 6100, 'pcc': 60, 'pcp': 1.0,
            'z': 1000000000, 'bvol': 5000000, 'mv': 6100000000000, 'eps': 908, 'pe': 4.98, 'tmin': 5600, 'tmax': 6200,
            'py': 5970, 'pf': 5940, 'pmax': 6140, 'pmin': 5890, 'tvol': 1000000,
            'tval': 6100000000, 'tno': 120, 'Buy_CountI': 10, 'Sell_CountI': 8,
            'Buy_CountN': 1, 'Sell_CountN': 2, 'Buy_I_Volume': 600000,
            'Sell_I_Volume': 400000, 'Buy_N_Volume': 400000, 'Sell_N_Volume': 600000,
            'pd1': 6090, 'qd1': 12000, 'zd1': 2, 'po1': 6110, 'qo1': 9000
        }], 10.0)
    def history(self, symbol, history_type):
        if history_type == 0:
            return ([{'date':'1405-09-11','time':'12:29:58','tno':120,'tvol':1000000,'tval':6100000000,
                     'pmin':5890,'pmax':6140,'py':5970,'pf':5940,'pl':6140,'pc':6100}], 10.0)
        return ([{'date':'1405-09-11','Buy_CountI':10,'Buy_CountN':1,'Sell_CountI':8,'Sell_CountN':2,
                 'Buy_I_Volume':600000,'Buy_N_Volume':400000,'Sell_I_Volume':400000,'Sell_N_Volume':600000,
                 'Buy_I_Value':3600000000,'Sell_I_Value':2400000000,'Buy_N_Value':2400000000,'Sell_N_Value':3600000000}], 10.0)


class CoreTests(unittest.TestCase):
    def setUp(self):
        os.environ['LOCALAPPDATA'] = tempfile.mkdtemp(prefix='boursek-test-case-')

    def test_schema_init_and_registry(self):
        path = core.init_db()
        self.assertTrue(path.exists())
        con = core.connect_db()
        self.assertGreaterEqual(con.execute('select count(*) from data_sources').fetchone()[0], 10)
        self.assertGreaterEqual(con.execute("select count(*) from sqlite_master where type='table'").fetchone()[0], 40)
        con.close()

    def test_ingest_brs_market_and_history(self):
        old = core.BRSClient
        core.BRSClient = FakeBRS
        try:
            keys = {'brs_api_key':'not-real-test-key', 'fundai_api_key':'not-used'}
            received, inserted = core.sync_brs_market(keys)
            self.assertEqual(received, 1)
            self.assertEqual(inserted, 1)
            result = core.sync_brs_history(keys, 'فولاد')
            self.assertEqual(result['price_rows'], 1)
            self.assertEqual(result['flow_rows'], 1)
            self.assertEqual(result['inserted_total_rows'], 2)
            con = core.connect_db()
            self.assertEqual(con.execute('select count(*) from instruments').fetchone()[0], 1)
            self.assertEqual(con.execute('select count(*) from daily_bars').fetchone()[0], 1)
            self.assertEqual(con.execute('select count(*) from client_type_daily').fetchone()[0], 1)
            self.assertEqual(con.execute('select count(*) from client_type_snapshots').fetchone()[0], 1)
            self.assertEqual(con.execute('select count(*) from brs_security_metrics').fetchone()[0], 1)
            metrics = con.execute('select shares_outstanding,base_volume,market_value_native,eps_native,pe_ratio,last_price_change,last_price_change_pct,close_price_change,close_price_change_pct,allowed_min_price,allowed_max_price,unit_validation from brs_security_metrics').fetchone()
            self.assertEqual(tuple(metrics), (1000000000,5000000,6100000000000,908,4.98,70,1.15,60,1.0,5600,6200,'unverified'))
            buyer_power = con.execute('select individual_buyer_power from client_type_snapshots').fetchone()[0]
            self.assertAlmostEqual(buyer_power, 1.2)
            self.assertEqual(con.execute('select base_volume from instruments').fetchone()[0], 5000000)
            self.assertEqual(con.execute('select count(*) from orderbook_levels').fetchone()[0], 2)
            breadth = con.execute('select total_symbols,traded_symbols,advancers,decliners,unchanged from market_breadth_snapshots').fetchone()
            self.assertEqual(tuple(breadth), (1, 1, 1, 0, 0))
            breadth_units = con.execute('select total_traded_value_native,traded_value_unit,traded_value_unit_validation from market_breadth_snapshots').fetchone()
            self.assertEqual(breadth_units['total_traded_value_native'], 6100000000)
            self.assertEqual(breadth_units['traded_value_unit'], 'provider_native')
            self.assertEqual(breadth_units['traded_value_unit_validation'], 'unverified')
            flow_units = con.execute('select value_unit,unit_validation from client_type_daily').fetchone()
            self.assertEqual(tuple(flow_units), ('provider_native', 'unverified'))
            flow_value = con.execute('select individual_net_flow_rial,individual_net_flow_native from client_type_daily').fetchone()
            self.assertIsNone(flow_value['individual_net_flow_rial'])
            self.assertEqual(flow_value['individual_net_flow_native'], 1200000000)
            con.close()
        finally:
            core.BRSClient = old

    def test_fundai_price_mapping_and_credit_header(self):
        class FakeFundai:
            def __init__(self, key): pass
            def get(self, path, params=None):
                if path == '/me/': return ({'data': {'credits': 97}}, {}, 1.0)
                if path == '/datasets/': return ({'data': [{'key':'prices','path':'/companies/{company}/prices/','cost':1,'per_rows':10,'available':True}]}, {}, 1.0)
                if path == '/companies/foulad/prices/':
                    row = {'date':'2026-12-03','date_jalali':'1405-09-12','close_rial':6100,'last_rial':6140,
                           'open_rial':5940,'high_rial':6140,'low_rial':5890,'previous_close_rial':5970,
                           'volume':1000000,'value_rial':6100000000,'trades':120,
                           'individual_buyers':10,'individual_sellers':8,'institutional_buyers':1,'institutional_sellers':2,
                           'individual_buy_volume':600000,'individual_sell_volume':400000,
                           'institutional_buy_volume':400000,'institutional_sell_volume':600000,
                           'individual_buy_value_rial':3660000000,'individual_sell_value_rial':2440000000,
                           'institutional_buy_value_rial':2440000000,'institutional_sell_value_rial':3660000000,
                           'individual_buy_traded_value_rial':3600000000,'individual_sell_traded_value_rial':2400000000,
                           'institutional_buy_traded_value_rial':2400000000,'institutional_sell_traded_value_rial':3600000000,
                           'individual_buy_per_trader_rial':1000,'individual_sell_per_trader_rial':500,
                           'individual_buyer_power':2,'individual_net_flow_rial':1200000000}
                    return ({'data':[row], 'meta':{'updated_at':'2026-12-03T12:40:00+03:30'}}, {'x-credits-charged':'3'}, 2.0)
                raise AssertionError(path)
        old_client = core.FundaiClient
        core.FundaiClient = FakeFundai
        import builtins
        old_input = builtins.input
        builtins.input = lambda _: 'بله'
        try:
            result = core.sync_fundai_prices({'brs_api_key':'not-used','fundai_api_key':'test'}, 'foulad', 30)
            self.assertEqual(result['rows'], 1)
            self.assertEqual(result['credits_charged'], 3)
            con = core.connect_db()
            row = con.execute('select close_price,currency,unit_validation,source_updated_at from daily_bars').fetchone()
            self.assertEqual(row['close_price'], 6100)
            self.assertEqual(row['currency'], 'IRR')
            flow = con.execute('select individual_buy_value,individual_buy_value_close,individual_buy_value_traded,individual_buyer_power,value_basis from client_type_daily').fetchone()
            self.assertEqual(flow['individual_buy_value_traded'], 3600000000)
            self.assertEqual(flow['individual_buyer_power'], 2)
            self.assertEqual(flow['value_basis'], 'traded_value')
            con.close()
        finally:
            core.FundaiClient = old_client
            builtins.input = old_input

    def test_extract_rows(self):
        self.assertEqual(core.extract_rows({'data':[{'x':1}]})[0]['x'], 1)
        self.assertEqual(core.extract_rows([{'y':2}])[0]['y'], 2)


if __name__ == '__main__':
    unittest.main(verbosity=2)
