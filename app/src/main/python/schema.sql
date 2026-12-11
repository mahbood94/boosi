-- Boursek DataCore v0.1.0 - normalized SQLite schema
-- Design artifact only: it does not modify an existing application database.
-- Store raw provider payloads alongside normalized records; never discard provenance.
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS schema_meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('schema_version', '0.1.0');

CREATE TABLE IF NOT EXISTS data_sources (
  source_id INTEGER PRIMARY KEY,
  code TEXT NOT NULL UNIQUE,
  display_name TEXT NOT NULL,
  source_class TEXT NOT NULL,        -- exchange, regulator, vendor, official_macro, reference
  authority_tier TEXT NOT NULL,      -- primary, secondary, unofficial, user_input
  base_url TEXT,
  access_method TEXT,                -- api, web, file, stream
  license_status TEXT NOT NULL DEFAULT 'review_required',
  reliability_notes TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS instruments (
  instrument_id INTEGER PRIMARY KEY,
  isin TEXT UNIQUE,
  symbol TEXT NOT NULL,
  name TEXT,
  market TEXT,
  board TEXT,
  instrument_type TEXT NOT NULL DEFAULT 'equity', -- equity, right, etf, option, future, bond, index
  sector_code TEXT,
  sector_name TEXT,
  industry_code TEXT,
  industry_name TEXT,
  base_volume REAL,
  tick_size REAL,
  lot_size REAL,
  currency TEXT NOT NULL DEFAULT 'IRR',
  status TEXT,
  valid_from TEXT,
  valid_to TEXT,
  first_seen_at TEXT,
  last_seen_at TEXT,
  UNIQUE(symbol, market, instrument_type)
);
CREATE INDEX IF NOT EXISTS idx_instruments_symbol ON instruments(symbol);
CREATE INDEX IF NOT EXISTS idx_instruments_sector ON instruments(sector_code, industry_code);

CREATE TABLE IF NOT EXISTS instrument_identifiers (
  identifier_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  identifier_type TEXT NOT NULL,     -- insCode, provider_symbol_id, ISIN, etc.
  identifier_value TEXT NOT NULL,
  valid_from TEXT,
  valid_to TEXT,
  UNIQUE(source_id, identifier_type, identifier_value)
);

CREATE TABLE IF NOT EXISTS raw_records (
  raw_record_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  dataset TEXT NOT NULL,
  instrument_id INTEGER REFERENCES instruments(instrument_id),
  provider_record_id TEXT,
  event_time TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  payload_hash TEXT NOT NULL,
  raw_payload TEXT NOT NULL,
  UNIQUE(source_id, dataset, payload_hash)
);
CREATE INDEX IF NOT EXISTS idx_raw_records_dataset_time ON raw_records(dataset, event_time);

CREATE TABLE IF NOT EXISTS daily_bars (
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  trade_date TEXT NOT NULL,          -- Provider-native date string; never silently convert calendars
  trade_date_calendar TEXT NOT NULL DEFAULT 'source_native', -- jalali, gregorian, source_native
  trade_date_gregorian TEXT,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  price_basis TEXT NOT NULL DEFAULT 'raw', -- raw or adjusted
  adjustment_method TEXT,
  open_price REAL,
  high_price REAL,
  low_price REAL,
  close_price REAL,
  last_price REAL,
  previous_close REAL,
  volume REAL,
  traded_value REAL,
  trade_count INTEGER,
  currency TEXT NOT NULL DEFAULT 'IRR',
  price_unit TEXT NOT NULL DEFAULT 'provider_native',
  value_unit TEXT NOT NULL DEFAULT 'provider_native',
  unit_validation TEXT NOT NULL DEFAULT 'unverified',
  source_updated_at TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  quality_status TEXT NOT NULL DEFAULT 'unchecked',
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  PRIMARY KEY(instrument_id, trade_date, source_id, price_basis)
);
CREATE INDEX IF NOT EXISTS idx_daily_bars_date ON daily_bars(trade_date);

CREATE TABLE IF NOT EXISTS quote_snapshots (
  snapshot_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  quote_time TEXT NOT NULL,
  last_price REAL,
  close_price REAL,
  previous_close REAL,
  open_price REAL,
  high_price REAL,
  low_price REAL,
  volume REAL,
  traded_value REAL,
  trade_count INTEGER,
  status TEXT,
  source_market_date TEXT,
  source_time_text TEXT,
  source_stale INTEGER,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  UNIQUE(instrument_id, source_id, quote_time)
);
CREATE INDEX IF NOT EXISTS idx_quotes_instrument_time ON quote_snapshots(instrument_id, quote_time);

-- BRS AllSymbols valuation and security facts. Monetary fields are stored in
-- provider-native units until their rial/toman convention is independently verified.
CREATE TABLE IF NOT EXISTS brs_security_metrics (
  metrics_snapshot_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  observed_at TEXT NOT NULL,
  source_time_text TEXT,
  shares_outstanding REAL,
  base_volume REAL,
  market_value_native REAL,
  eps_native REAL,
  pe_ratio REAL,
  last_price_change REAL,
  last_price_change_pct REAL,
  close_price_change REAL,
  close_price_change_pct REAL,
  allowed_min_price REAL,
  allowed_max_price REAL,
  metrics_unit TEXT NOT NULL DEFAULT 'provider_native',
  unit_validation TEXT NOT NULL DEFAULT 'unverified',
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  UNIQUE(instrument_id, source_id, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_brs_security_metrics_latest
  ON brs_security_metrics(instrument_id, observed_at DESC);

CREATE TABLE IF NOT EXISTS orderbook_levels (
  snapshot_id INTEGER NOT NULL REFERENCES quote_snapshots(snapshot_id) ON DELETE CASCADE,
  side TEXT NOT NULL CHECK(side IN ('bid','ask')),
  level INTEGER NOT NULL CHECK(level BETWEEN 1 AND 10),
  price REAL,
  quantity REAL,
  order_count INTEGER,
  PRIMARY KEY(snapshot_id, side, level)
);

CREATE TABLE IF NOT EXISTS client_type_daily (
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  trade_date TEXT NOT NULL,
  trade_date_calendar TEXT NOT NULL DEFAULT 'source_native',
  trade_date_gregorian TEXT,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  individual_buy_count INTEGER,
  individual_sell_count INTEGER,
  institutional_buy_count INTEGER,
  institutional_sell_count INTEGER,
  individual_buy_volume REAL,
  individual_sell_volume REAL,
  institutional_buy_volume REAL,
  institutional_sell_volume REAL,
  individual_buy_value REAL,
  individual_sell_value REAL,
  institutional_buy_value REAL,
  institutional_sell_value REAL,
  individual_buy_value_close REAL,
  individual_sell_value_close REAL,
  institutional_buy_value_close REAL,
  institutional_sell_value_close REAL,
  individual_buy_value_traded REAL,
  individual_sell_value_traded REAL,
  institutional_buy_value_traded REAL,
  institutional_sell_value_traded REAL,
  individual_buy_per_trader REAL,
  individual_sell_per_trader REAL,
  individual_buyer_power REAL,
  individual_net_flow_rial REAL,
  individual_net_flow_native REAL,
  net_flow_basis TEXT,
  value_basis TEXT NOT NULL DEFAULT 'traded_value', -- traded_value vs close_price_estimate
  value_unit TEXT NOT NULL DEFAULT 'provider_native',
  unit_validation TEXT NOT NULL DEFAULT 'unverified',
  price_reference REAL,
  null_reason TEXT,
  currency TEXT NOT NULL DEFAULT 'IRR',
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  PRIMARY KEY(instrument_id, trade_date, source_id)
);

CREATE TABLE IF NOT EXISTS trade_ticks (
  tick_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  trade_time TEXT NOT NULL,
  trade_price REAL,
  trade_quantity REAL,
  trade_value REAL,
  trade_side TEXT,
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  UNIQUE(instrument_id, source_id, trade_time, trade_price, trade_quantity)
);

CREATE TABLE IF NOT EXISTS market_indices (
  index_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  provider_index_id TEXT,
  index_code TEXT UNIQUE,
  index_name TEXT NOT NULL,
  market TEXT,
  index_type TEXT
);
CREATE TABLE IF NOT EXISTS index_observations (
  index_id INTEGER NOT NULL REFERENCES market_indices(index_id),
  observed_at TEXT NOT NULL,
  value REAL,
  change_value REAL,
  change_percent REAL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(index_id, observed_at, source_id)
);

CREATE TABLE IF NOT EXISTS corporate_actions (
  action_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  action_type TEXT NOT NULL,        -- dividend, capital_increase, split, right_issue, adjustment
  announcement_date TEXT,
  effective_date TEXT,
  record_date TEXT,
  cash_dividend_per_share REAL,
  capital_increase_percent REAL,
  adjustment_factor REAL,
  description TEXT,
  filing_id INTEGER,
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id)
);

CREATE TABLE IF NOT EXISTS codal_filings (
  filing_id INTEGER PRIMARY KEY,
  instrument_id INTEGER REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  provider_filing_id TEXT,
  title TEXT NOT NULL,
  filing_type TEXT,
  importance_level TEXT,
  sent_at TEXT,
  published_at TEXT,
  fiscal_period TEXT,
  landing_url TEXT,
  attachment_url TEXT,
  content_text TEXT,
  content_hash TEXT,
  classification_status TEXT NOT NULL DEFAULT 'unclassified',
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  UNIQUE(source_id, provider_filing_id)
);
CREATE INDEX IF NOT EXISTS idx_filings_symbol_date ON codal_filings(instrument_id, published_at);

CREATE TABLE IF NOT EXISTS financial_periods (
  period_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  filing_id INTEGER REFERENCES codal_filings(filing_id),
  period_start TEXT,
  period_end TEXT NOT NULL,
  period_type TEXT NOT NULL,        -- monthly, quarterly, semiannual, annual
  statement_type TEXT,              -- income, balance_sheet, cash_flow
  audited INTEGER,
  consolidated INTEGER,
  is_restatement INTEGER NOT NULL DEFAULT 0,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  UNIQUE(instrument_id, period_end, period_type, statement_type, source_id, filing_id)
);
CREATE TABLE IF NOT EXISTS financial_metrics (
  metric_id INTEGER PRIMARY KEY,
  period_id INTEGER NOT NULL REFERENCES financial_periods(period_id) ON DELETE CASCADE,
  metric_code TEXT NOT NULL,
  metric_label TEXT,
  metric_value REAL,
  unit TEXT,
  currency TEXT,
  source_line TEXT,
  UNIQUE(period_id, metric_code, source_line)
);

CREATE TABLE IF NOT EXISTS monthly_operating_reports (
  report_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  filing_id INTEGER REFERENCES codal_filings(filing_id),
  report_month TEXT NOT NULL,
  product_code TEXT,
  product_name TEXT,
  production_quantity REAL,
  sales_quantity REAL,
  sales_value REAL,
  average_sale_price REAL,
  unit TEXT,
  currency TEXT DEFAULT 'IRR',
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  UNIQUE(instrument_id, report_month, product_code, source_id)
);

CREATE TABLE IF NOT EXISTS shareholders (
  shareholder_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  provider_holder_id TEXT,
  shareholder_name TEXT NOT NULL,
  national_or_company_id TEXT,
  shareholder_type TEXT,
  UNIQUE(source_id, provider_holder_id)
);
CREATE TABLE IF NOT EXISTS shareholder_positions (
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  shareholder_id INTEGER NOT NULL REFERENCES shareholders(shareholder_id),
  as_of_date TEXT NOT NULL,
  shares REAL,
  ownership_percent REAL,
  change_shares REAL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(instrument_id, shareholder_id, as_of_date, source_id)
);

CREATE TABLE IF NOT EXISTS funds (
  fund_id INTEGER PRIMARY KEY,
  instrument_id INTEGER UNIQUE REFERENCES instruments(instrument_id),
  fund_name TEXT NOT NULL,
  fund_category TEXT,
  manager_name TEXT,
  inception_date TEXT,
  redemption_type TEXT,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id)
);
CREATE TABLE IF NOT EXISTS fund_nav_history (
  fund_id INTEGER NOT NULL REFERENCES funds(fund_id),
  nav_date TEXT NOT NULL,
  nav_issue REAL,
  nav_redeem REAL,
  nav_statistical REAL,
  units_outstanding REAL,
  aum REAL,
  currency TEXT DEFAULT 'IRR',
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(fund_id, nav_date, source_id)
);
CREATE TABLE IF NOT EXISTS fund_holdings (
  fund_id INTEGER NOT NULL REFERENCES funds(fund_id),
  holding_date TEXT NOT NULL,
  underlying_instrument_id INTEGER REFERENCES instruments(instrument_id),
  asset_class TEXT,
  quantity REAL,
  market_value REAL,
  weight_percent REAL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(fund_id, holding_date, underlying_instrument_id, asset_class, source_id)
);

CREATE TABLE IF NOT EXISTS derivative_contracts (
  contract_id INTEGER PRIMARY KEY,
  underlying_instrument_id INTEGER REFERENCES instruments(instrument_id),
  contract_symbol TEXT NOT NULL UNIQUE,
  derivative_type TEXT NOT NULL,    -- option, future
  option_type TEXT,                 -- call, put
  strike_price REAL,
  expiry_date TEXT,
  contract_size REAL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id)
);
CREATE TABLE IF NOT EXISTS derivative_snapshots (
  contract_id INTEGER NOT NULL REFERENCES derivative_contracts(contract_id),
  observed_at TEXT NOT NULL,
  last_price REAL,
  bid_price REAL,
  ask_price REAL,
  volume REAL,
  open_interest REAL,
  implied_volatility REAL,
  delta REAL,
  gamma REAL,
  theta REAL,
  vega REAL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(contract_id, observed_at, source_id)
);

CREATE TABLE IF NOT EXISTS commodity_series (
  commodity_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  series_code TEXT NOT NULL,
  commodity_name TEXT NOT NULL,
  benchmark TEXT,
  unit TEXT,
  currency TEXT,
  frequency TEXT,
  UNIQUE(source_id, series_code)
);
CREATE TABLE IF NOT EXISTS commodity_prices (
  commodity_id INTEGER NOT NULL REFERENCES commodity_series(commodity_id),
  observation_date TEXT NOT NULL,
  price REAL,
  source_vintage TEXT,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(commodity_id, observation_date, source_id)
);

CREATE TABLE IF NOT EXISTS macro_series (
  macro_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  series_code TEXT NOT NULL,
  series_name TEXT NOT NULL,
  country_code TEXT DEFAULT 'IRN',
  frequency TEXT,
  unit TEXT,
  base_period TEXT,
  UNIQUE(source_id, series_code)
);
CREATE TABLE IF NOT EXISTS macro_observations (
  macro_id INTEGER NOT NULL REFERENCES macro_series(macro_id),
  observation_period TEXT NOT NULL,
  value REAL,
  release_date TEXT,
  source_vintage TEXT,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  PRIMARY KEY(macro_id, observation_period, source_id)
);

CREATE TABLE IF NOT EXISTS market_calendar (
  calendar_date TEXT PRIMARY KEY,
  jalali_date TEXT,
  is_trading_day INTEGER NOT NULL,
  session_open TEXT,
  session_close TEXT,
  market_note TEXT
);

CREATE TABLE IF NOT EXISTS derived_signals (
  signal_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  signal_time TEXT NOT NULL,
  horizon TEXT,
  signal_code TEXT NOT NULL,
  score REAL,
  direction TEXT,
  confidence REAL,
  calculation_version TEXT NOT NULL,
  input_hash TEXT,
  explanation_json TEXT,
  invalidation_rule TEXT,
  UNIQUE(instrument_id, signal_time, horizon, signal_code, calculation_version)
);

CREATE TABLE IF NOT EXISTS watchlists (
  watchlist_id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS watchlist_items (
  watchlist_id INTEGER NOT NULL REFERENCES watchlists(watchlist_id) ON DELETE CASCADE,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  added_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  note TEXT,
  PRIMARY KEY(watchlist_id, instrument_id)
);
CREATE TABLE IF NOT EXISTS alerts (
  alert_id INTEGER PRIMARY KEY,
  instrument_id INTEGER REFERENCES instruments(instrument_id),
  alert_name TEXT NOT NULL,
  rule_json TEXT NOT NULL,
  is_enabled INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  last_triggered_at TEXT
);

CREATE TABLE IF NOT EXISTS ingestion_runs (
  run_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  dataset TEXT NOT NULL,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  status TEXT NOT NULL,
  request_count INTEGER DEFAULT 0,
  rows_received INTEGER DEFAULT 0,
  rows_inserted INTEGER DEFAULT 0,
  credits_before REAL,
  credits_after REAL,
  error_message TEXT
);
CREATE TABLE IF NOT EXISTS data_quality_issues (
  issue_id INTEGER PRIMARY KEY,
  run_id INTEGER REFERENCES ingestion_runs(run_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  dataset TEXT NOT NULL,
  instrument_id INTEGER REFERENCES instruments(instrument_id),
  issue_code TEXT NOT NULL,
  severity TEXT NOT NULL,
  details TEXT,
  detected_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_quality_open ON data_quality_issues(severity, resolved_at);

-- Seed data-source registry; endpoints should be configured only after access and licensing review.
INSERT OR IGNORE INTO data_sources(code, display_name, source_class, authority_tier, base_url, access_method, license_status, reliability_notes) VALUES
('BRS', 'BRS API', 'vendor', 'secondary', 'https://brsapi.ir/', 'api', 'account_terms_review', 'Connectivity and endpoint tests were reported by user; validate semantics and freshness. Some endpoints are undocumented or subject to quotas.'),
('FUNDAI', 'Fundai API', 'vendor', 'secondary', 'https://fundai.ir/', 'api_stream', 'account_terms_review', 'Use metered endpoints and streams only after cost controls and sample validation.'),
('TSETMC', 'TSETMC public data', 'exchange', 'primary_unofficial_api', 'https://www.tsetmc.com/', 'web_api', 'terms_and_stability_review', 'Useful discovery surface; undocumented endpoints may change or block requests.'),
('CODAL', 'Codal', 'regulator', 'primary', 'https://www.codal.ir/', 'web_api_or_web', 'public_site_terms_review', 'Issuer disclosures and financial statements; preserve original filing and attachment.'),
('FIPIRAN', 'FIPIRAN', 'official_data', 'primary', 'https://www.fipiran.ir/', 'web_or_api', 'public_site_terms_review', 'Fund master data, returns, NAV and portfolio facts where published.'),
('FUNDBASE', 'Fundbase', 'vendor', 'secondary', 'https://app.fundbase.ir/', 'web', 'permission_required', 'Useful for cross-checking fund classifications, flows, holdings and overlap; not assumed to be a public API.'),
('IME', 'Iran Mercantile Exchange', 'exchange', 'primary', 'https://www.ime.co.ir/', 'web_or_file', 'public_site_terms_review', 'Commodity exchange trading, product prices and volumes; confirm published data fields.'),
('WORLD_BANK', 'World Bank Commodity Markets', 'official_macro', 'primary', 'https://www.worldbank.org/en/research/commodity-markets', 'file', 'cc_by_4_0_verify', 'Monthly benchmark commodity series; not an intraday trading feed.'),
('IMF_PCPS', 'IMF Primary Commodity Price System', 'official_macro', 'primary', 'https://data.imf.org/en/Datasets/PCPS', 'api_or_file', 'imf_terms_review', 'Fuel and non-fuel commodity price indices and actual prices; monthly/quarterly/annual.'),
('TGJU', 'TGJU', 'reference', 'secondary_unofficial', 'https://www.tgju.org/', 'web', 'terms_and_source_review', 'Possible contextual market quotes only; record quote type and never merge with official FX series.'),
('SCI', 'Statistical Center of Iran', 'official_macro', 'primary', 'https://www.amar.org.ir/', 'web_or_file', 'public_site_terms_review', 'Potential source for monthly CPI and official economic statistics; store base year and vintage.'),
('CBI', 'Central Bank of Iran', 'official_macro', 'primary', 'https://www.cbi.ir/', 'web_or_file', 'public_site_terms_review', 'Potential source for monetary, banking and selected FX/economic series; validate definitions and update frequency.'),
('SENA', 'Securities and Exchange News Agency', 'news', 'secondary', 'https://www.sena.ir/', 'web', 'public_site_terms_review', 'Market news context only; never let unverified sentiment override price/flow data.'),
('TINDEX', 'Tindex Terminal', 'vendor', 'secondary', 'https://tindex.app/terminal/pro/', 'api', 'commercial_license_required', 'Feature and data-coverage reference; API is a separate service/plan, not assumed free to ingest.');

-- Provider catalog and auditability additions for the operational data engine.
CREATE TABLE IF NOT EXISTS provider_dataset_catalog (
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  dataset_key TEXT NOT NULL,
  http_method TEXT NOT NULL DEFAULT 'GET',
  endpoint_path TEXT NOT NULL,
  dataset_kind TEXT,
  unit_name TEXT,
  cost_credits REAL,
  per_units INTEGER,
  max_limit INTEGER,
  available INTEGER,
  last_checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  raw_definition TEXT,
  PRIMARY KEY(source_id, dataset_key)
);

CREATE TABLE IF NOT EXISTS market_breadth_snapshots (
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  observed_at TEXT NOT NULL,
  market_code TEXT NOT NULL DEFAULT 'all',
  total_symbols INTEGER,
  traded_symbols INTEGER,
  advancers INTEGER,
  decliners INTEGER,
  unchanged INTEGER,
  buy_queues INTEGER,
  sell_queues INTEGER,
  market_value_rial REAL,
  total_traded_value_native REAL,
  traded_value_unit TEXT NOT NULL DEFAULT 'provider_native',
  traded_value_unit_validation TEXT NOT NULL DEFAULT 'unverified',
  total_traded_volume REAL,
  individual_net_flow_rial REAL,
  source_updated_at TEXT,
  fetched_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  PRIMARY KEY(source_id, observed_at, market_code)
);

CREATE TABLE IF NOT EXISTS source_health_checks (
  health_id INTEGER PRIMARY KEY,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  checked_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  dns_ok INTEGER,
  tcp_ok INTEGER,
  tls_ok INTEGER,
  http_status INTEGER,
  latency_ms REAL,
  success INTEGER NOT NULL,
  error_code TEXT,
  error_message TEXT
);

CREATE TABLE IF NOT EXISTS schema_migrations (
  migration_id INTEGER PRIMARY KEY,
  version TEXT NOT NULL UNIQUE,
  applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  description TEXT
);
INSERT OR IGNORE INTO schema_migrations(version, description) VALUES ('0.1.0', 'Initial Boursek DataCore schema');


CREATE TABLE IF NOT EXISTS client_type_snapshots (
  snapshot_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  observed_at TEXT NOT NULL,
  individual_buy_count INTEGER,
  individual_sell_count INTEGER,
  institutional_buy_count INTEGER,
  institutional_sell_count INTEGER,
  individual_buy_volume REAL,
  individual_sell_volume REAL,
  institutional_buy_volume REAL,
  institutional_sell_volume REAL,
  individual_buy_value REAL,
  individual_sell_value REAL,
  individual_net_flow_rial REAL,
  individual_buyer_power REAL,
  value_unit TEXT NOT NULL DEFAULT 'provider_native',
  unit_validation TEXT NOT NULL DEFAULT 'unverified',
  source_time_text TEXT,
  raw_record_id INTEGER REFERENCES raw_records(raw_record_id),
  UNIQUE(instrument_id, source_id, observed_at)
);
CREATE INDEX IF NOT EXISTS idx_client_snapshots_time ON client_type_snapshots(observed_at);

CREATE TABLE IF NOT EXISTS app_settings (
  setting_key TEXT PRIMARY KEY,
  setting_value TEXT NOT NULL,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
INSERT OR IGNORE INTO app_settings(setting_key, setting_value) VALUES
 ('display_currency', 'IRT'),
 ('display_price_divisor', '10'),
 ('timezone', 'Asia/Tehran'),
 ('data_mode', 'local_only');

CREATE TABLE IF NOT EXISTS field_dictionary (
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  dataset TEXT NOT NULL,
  source_field TEXT NOT NULL,
  canonical_field TEXT NOT NULL,
  unit TEXT,
  semantic_status TEXT NOT NULL DEFAULT 'documented',
  notes TEXT,
  PRIMARY KEY(source_id, dataset, source_field)
);


-- Canonical field dictionary. BRS native units remain unverified until cross-source/unit validation.
WITH field_map(dataset, source_field, canonical_field, unit, semantic_status, notes) AS (VALUES
 ('all_symbols','l18','symbol','text','documented','نماد معاملاتی ارائه‌دهنده'),
 ('all_symbols','l30','instrument_name','text','documented','نام ابزار/شرکت'),
 ('all_symbols','isin','isin','text','documented','شناسه ISIN'),
 ('all_symbols','id','provider_instrument_id','provider_native','documented','شناسه داخلی BRS؛ با insCode یکی فرض نشود'),
 ('all_symbols','cs_id','sector_or_group_code','provider_native','needs_validation','کد گروه/صنعت ارائه‌دهنده؛ طبقه‌بندی کامل باید تطبیق شود'),
 ('all_symbols','cs','sector_or_group_name','text','needs_validation','عنوان گروه/صنعت یا نوع ابزار در خروجی ارائه‌دهنده'),
 ('all_symbols','pl','last_price','provider_native','needs_unit_validation','آخرین قیمت؛ واحد عددی BRS نیازمند تطبیق'),
 ('all_symbols','pc','close_price','provider_native','needs_unit_validation','قیمت پایانی؛ واحد عددی BRS نیازمند تطبیق'),
 ('all_symbols','py','previous_close','provider_native','needs_unit_validation','قیمت پایانی قبلی'),
 ('all_symbols','pf','open_price','provider_native','needs_unit_validation','قیمت آغازین'),
 ('all_symbols','pmax','day_high','provider_native','needs_unit_validation','بیشترین قیمت روز'),
 ('all_symbols','pmin','day_low','provider_native','needs_unit_validation','کمترین قیمت روز'),
 ('all_symbols','tvol','traded_volume','shares','documented','حجم معاملات؛ نوع واحد از راهنمای ارائه‌دهنده بررسی شود'),
 ('all_symbols','tval','traded_value','provider_native','needs_unit_validation','ارزش معاملات؛ تبدیل ریال/تومان بدون سند انجام نشود'),
 ('all_symbols','tno','trade_count','count','documented','تعداد معاملات'),
 ('all_symbols','Buy_CountI','individual_buyers','count','documented','تعداد خریداران حقیقی'),
 ('all_symbols','Sell_CountI','individual_sellers','count','documented','تعداد فروشندگان حقیقی'),
 ('all_symbols','Buy_CountN','institutional_buyers','count','documented','تعداد خریداران حقوقی'),
 ('all_symbols','Sell_CountN','institutional_sellers','count','documented','تعداد فروشندگان حقوقی'),
 ('all_symbols','Buy_I_Volume','individual_buy_volume','shares','documented','حجم خرید حقیقی'),
 ('all_symbols','Sell_I_Volume','individual_sell_volume','shares','documented','حجم فروش حقیقی'),
 ('all_symbols','Buy_N_Volume','institutional_buy_volume','shares','documented','حجم خرید حقوقی'),
 ('all_symbols','Sell_N_Volume','institutional_sell_volume','shares','documented','حجم فروش حقوقی'),
 ('all_symbols','pd1..pd5','bid_price_levels','provider_native','needs_unit_validation','پنج سطح قیمت خرید؛ ترتیب سطح باید با snapshot مرجع بررسی شود'),
 ('all_symbols','qd1..qd5','bid_volume_levels','shares','needs_validation','پنج سطح حجم خرید'),
 ('all_symbols','zd1..zd5','bid_order_counts','count','needs_validation','پنج سطح تعداد سفارش خرید'),
 ('all_symbols','po1..po5','ask_price_levels','provider_native','needs_unit_validation','پنج سطح قیمت فروش'),
 ('all_symbols','qo1..qo5','ask_volume_levels','shares','needs_validation','پنج سطح حجم فروش'),
 ('all_symbols','zo1..zo5','ask_order_counts','count','needs_validation','پنج سطح تعداد سفارش فروش'),
 ('history_price','date','trade_date','jalali_or_source_native','documented','تاریخ خام منبع حفظ شود'),
 ('history_price','pc','close_price','provider_native','needs_unit_validation','قیمت پایانی خام'),
 ('history_price','pl','last_price','provider_native','needs_unit_validation','آخرین قیمت ثبت‌شده'),
 ('history_price','pf','open_price','provider_native','needs_unit_validation','قیمت آغازین'),
 ('history_price','pmax','day_high','provider_native','needs_unit_validation','بیشترین قیمت روز'),
 ('history_price','pmin','day_low','provider_native','needs_unit_validation','کمترین قیمت روز'),
 ('history_price','tvol','traded_volume','shares','documented','حجم معاملات'),
 ('history_price','tval','traded_value','provider_native','needs_unit_validation','واحد ارزش معاملات BRS هنوز قطعی نشده'),
 ('history_price','tno','trade_count','count','documented','تعداد معاملات'),
 ('history_flow','Buy_I_Value','individual_buy_traded_value','provider_native','needs_unit_validation','ارزش واقعی معاملات خرید حقیقی؛ واحد نیازمند تأیید'),
 ('history_flow','Sell_I_Value','individual_sell_traded_value','provider_native','needs_unit_validation','ارزش واقعی معاملات فروش حقیقی؛ واحد نیازمند تأیید'),
 ('history_flow','Buy_N_Value','institutional_buy_traded_value','provider_native','needs_unit_validation','ارزش واقعی معاملات خرید حقوقی'),
 ('history_flow','Sell_N_Value','institutional_sell_traded_value','provider_native','needs_unit_validation','ارزش واقعی معاملات فروش حقوقی'),
 ('history_flow','Buy_I_Volume','individual_buy_volume','shares','documented','حجم خرید حقیقی'),
 ('history_flow','Sell_I_Volume','individual_sell_volume','shares','documented','حجم فروش حقیقی'),
 ('history_flow','Buy_CountI','individual_buyers','count','documented','تعداد خریداران حقیقی'),
 ('history_flow','Sell_CountI','individual_sellers','count','documented','تعداد فروشندگان حقیقی'),
 ('prices','close_rial','close_price','IRR','documented','قیمت پایانی صریحاً برحسب ریال'),
 ('prices','last_rial','last_price','IRR','documented','آخرین قیمت صریحاً برحسب ریال'),
 ('prices','open_rial','open_price','IRR','documented','قیمت آغازین صریحاً برحسب ریال'),
 ('prices','high_rial','day_high','IRR','documented','بیشترین قیمت صریحاً برحسب ریال'),
 ('prices','low_rial','day_low','IRR','documented','کمترین قیمت صریحاً برحسب ریال'),
 ('prices','previous_close_rial','previous_close','IRR','documented','قیمت پایانی قبلی صریحاً برحسب ریال'),
 ('prices','value_rial','traded_value','IRR','documented','ارزش معاملات صریحاً برحسب ریال'),
 ('prices','volume','traded_volume','shares','documented','حجم معاملات'),
 ('prices','trades','trade_count','count','documented','تعداد معاملات'),
 ('prices','individual_buy_traded_value_rial','individual_buy_traded_value','IRR','documented','ارزش واقعی معامله‌شده؛ ممکن است پیش از به‌روزرسانی شبانه null باشد'),
 ('prices','individual_sell_traded_value_rial','individual_sell_traded_value','IRR','documented','ارزش واقعی معامله‌شده؛ ممکن است پیش از به‌روزرسانی شبانه null باشد'),
 ('prices','individual_buy_value_rial','individual_buy_value_close_estimate','IRR','documented','برآورد مبتنی بر قیمت پایانی؛ با ارزش معامله‌شده یکی نیست'),
 ('prices','individual_sell_value_rial','individual_sell_value_close_estimate','IRR','documented','برآورد مبتنی بر قیمت پایانی؛ با ارزش معامله‌شده یکی نیست'),
 ('prices','individual_buyer_power','individual_buyer_power','ratio','provider_calculated','فرمول ارائه‌دهنده؛ در کنترل کیفیت با فرمول داخلی مقایسه شود'),
 ('prices','individual_net_flow_rial','individual_net_flow','IRR','provider_calculated','خالص جریان طبق فرمول ارائه‌دهنده؛ مبنای فرمول جداگانه ثبت شود'),
 ('history_flow','Buy_I_Value - Sell_I_Value','individual_net_flow_native','provider_native','derived_unverified_unit','اختلاف ارزش واقعی خرید و فروش حقیقی در واحد خام BRS؛ تا تأیید واحد به Rial/Toman تبدیل نشود')
)
INSERT OR IGNORE INTO field_dictionary(source_id,dataset,source_field,canonical_field,unit,semantic_status,notes)
SELECT ds.source_id, fm.dataset, fm.source_field, fm.canonical_field, fm.unit, fm.semantic_status, fm.notes
FROM field_map fm JOIN data_sources ds ON ds.code=CASE WHEN fm.dataset='prices' THEN 'FUNDAI' ELSE 'BRS' END;
