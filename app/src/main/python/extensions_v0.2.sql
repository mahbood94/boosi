-- Boursek DataCore v0.2 extension: performance audit + continuous monitoring
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS portfolio_transactions (
  transaction_id INTEGER PRIMARY KEY,
  instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  executed_at TEXT NOT NULL,
  side TEXT NOT NULL CHECK(side IN ('BUY','SELL')),
  quantity REAL NOT NULL CHECK(quantity > 0),
  unit_price REAL NOT NULL CHECK(unit_price > 0),
  fees REAL NOT NULL DEFAULT 0 CHECK(fees >= 0),
  taxes REAL NOT NULL DEFAULT 0 CHECK(taxes >= 0),
  currency TEXT NOT NULL DEFAULT 'IRR',
  price_unit TEXT NOT NULL DEFAULT 'user_entered',
  mode TEXT NOT NULL DEFAULT 'real' CHECK(mode IN ('real','paper')),
  broker_label TEXT,
  note TEXT,
  source_file_hash TEXT,
  external_ref TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  UNIQUE(mode, external_ref)
);
CREATE INDEX IF NOT EXISTS idx_portfolio_transactions_symbol_time
ON portfolio_transactions(instrument_id, mode, executed_at);

CREATE TABLE IF NOT EXISTS strategy_decisions (
  decision_id INTEGER PRIMARY KEY,
  model_version TEXT NOT NULL,
  rule_set_version TEXT NOT NULL,
  decision_at TEXT NOT NULL,
  decision_type TEXT NOT NULL CHECK(decision_type IN ('WATCH','BUY_CANDIDATE','HOLD','ROTATION_REVIEW','PARTIAL_TAKE_PROFIT','EXIT_CANDIDATE','NO_ACTION')),
  instrument_id INTEGER REFERENCES instruments(instrument_id),
  related_instrument_id INTEGER REFERENCES instruments(instrument_id),
  score REAL,
  related_score REAL,
  score_gap REAL,
  reference_price REAL,
  signal_trade_date TEXT,
  confidence REAL,
  data_coverage_pct REAL,
  data_freshness TEXT,
  rationale_json TEXT NOT NULL,
  action_status TEXT NOT NULL DEFAULT 'proposed' CHECK(action_status IN ('proposed','accepted','rejected','executed','expired','ignored')),
  user_note TEXT,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_strategy_decisions_time ON strategy_decisions(decision_at, decision_type);
CREATE INDEX IF NOT EXISTS idx_strategy_decisions_symbol ON strategy_decisions(instrument_id, decision_at);

CREATE TABLE IF NOT EXISTS decision_outcomes (
  decision_id INTEGER NOT NULL REFERENCES strategy_decisions(decision_id) ON DELETE CASCADE,
  horizon_sessions INTEGER NOT NULL CHECK(horizon_sessions IN (5,10,20)),
  signal_trade_date TEXT NOT NULL,
  outcome_trade_date TEXT NOT NULL,
  entry_price REAL NOT NULL,
  outcome_price REAL NOT NULL,
  return_pct REAL NOT NULL,
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  quality_status TEXT NOT NULL DEFAULT 'basic_validated',
  evaluated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(decision_id,horizon_sessions)
);
CREATE INDEX IF NOT EXISTS idx_decision_outcomes_horizon ON decision_outcomes(horizon_sessions,return_pct);

CREATE TABLE IF NOT EXISTS rotation_reviews (
  rotation_id INTEGER PRIMARY KEY,
  observed_at TEXT NOT NULL,
  held_instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  candidate_instrument_id INTEGER NOT NULL REFERENCES instruments(instrument_id),
  held_score REAL,
  candidate_score REAL,
  score_gap REAL,
  candidate_momentum_5d REAL,
  candidate_momentum_20d REAL,
  held_momentum_5d REAL,
  held_momentum_20d REAL,
  estimated_round_trip_cost_pct REAL,
  proposed_fraction_pct REAL NOT NULL DEFAULT 25,
  persistence_cycles INTEGER NOT NULL DEFAULT 1,
  status TEXT NOT NULL DEFAULT 'watch' CHECK(status IN ('watch','persistent_candidate','cost_unconfigured','stale_data','insufficient_history','dismissed')),
  rationale_json TEXT NOT NULL,
  model_version TEXT NOT NULL,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_rotation_reviews_time ON rotation_reviews(observed_at, status);
CREATE INDEX IF NOT EXISTS idx_rotation_pair_time ON rotation_reviews(held_instrument_id,candidate_instrument_id,observed_at);

CREATE TABLE IF NOT EXISTS history_backfill_state (
  instrument_id INTEGER PRIMARY KEY REFERENCES instruments(instrument_id),
  status TEXT NOT NULL DEFAULT 'queued' CHECK(status IN ('queued','success','partial','failed')),
  price_rows INTEGER NOT NULL DEFAULT 0,
  flow_rows INTEGER NOT NULL DEFAULT 0,
  attempt_count INTEGER NOT NULL DEFAULT 0,
  last_attempted_at TEXT,
  last_success_at TEXT,
  next_retry_at TEXT,
  error_message TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_history_backfill_status ON history_backfill_state(status,next_retry_at);

CREATE TABLE IF NOT EXISTS monitor_cycles (
  cycle_id INTEGER PRIMARY KEY,
  started_at TEXT NOT NULL,
  finished_at TEXT,
  mode TEXT NOT NULL DEFAULT 'brs_polling',
  market_state TEXT NOT NULL,
  source_code TEXT NOT NULL DEFAULT 'BRS',
  rows_received INTEGER NOT NULL DEFAULT 0,
  instruments_scored INTEGER NOT NULL DEFAULT 0,
  eligible_candidates INTEGER NOT NULL DEFAULT 0,
  rotation_reviews INTEGER NOT NULL DEFAULT 0,
  stale_instruments INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  error_message TEXT,
  duration_ms REAL
);
CREATE INDEX IF NOT EXISTS idx_monitor_cycles_started ON monitor_cycles(started_at);

CREATE TABLE IF NOT EXISTS monitor_runtime (
  singleton_id INTEGER PRIMARY KEY CHECK(singleton_id=1),
  process_id INTEGER,
  started_at TEXT,
  heartbeat_at TEXT,
  interval_seconds INTEGER NOT NULL DEFAULT 300,
  state TEXT NOT NULL DEFAULT 'stopped' CHECK(state IN ('running','waiting','stopped','error')),
  last_error TEXT
);
INSERT OR IGNORE INTO monitor_runtime(singleton_id,state) VALUES (1,'stopped');

CREATE TABLE IF NOT EXISTS strategy_daily_metrics (
  metric_date TEXT NOT NULL,
  model_version TEXT NOT NULL,
  decision_count INTEGER NOT NULL DEFAULT 0,
  rotation_count INTEGER NOT NULL DEFAULT 0,
  accepted_count INTEGER NOT NULL DEFAULT 0,
  rejected_count INTEGER NOT NULL DEFAULT 0,
  executed_count INTEGER NOT NULL DEFAULT 0,
  recorded_realized_pnl REAL,
  recorded_fees REAL NOT NULL DEFAULT 0,
  notes TEXT,
  updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(metric_date, model_version)
);

CREATE TABLE IF NOT EXISTS report_exports (
  export_id INTEGER PRIMARY KEY,
  created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  report_from TEXT,
  report_to TEXT,
  report_file TEXT,
  included_decisions INTEGER NOT NULL DEFAULT 0,
  included_rotations INTEGER NOT NULL DEFAULT 0,
  included_transactions INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL,
  warning_count INTEGER NOT NULL DEFAULT 0
);

INSERT OR IGNORE INTO app_settings(setting_key,setting_value) VALUES
 ('monitor_interval_seconds','300'),
 ('monitor_market_open','09:00'),
 ('monitor_market_close','12:30'),
 ('monitor_timezone_offset_minutes','210'),
 ('monitor_stale_after_minutes','20'),
 ('rotation_min_score','65'),
 ('rotation_min_score_gap','15'),
 ('rotation_persistence_cycles','3'),
 ('rotation_fraction_pct','25'),
 ('rotation_round_trip_cost_pct',''),
 ('monitor_auto_fundai','0'),
 ('strategy_model_version','boursek-hybrid-0.1'),
 ('strategy_rule_set_version','rotation-guarded-0.1');

INSERT OR IGNORE INTO schema_migrations(version,description)
VALUES ('0.2.0','Performance audit exports, portfolio ledger and continuous BRS polling monitor');

-- v0.2.1 additive extension: forward evaluation of capital-rotation reviews
CREATE TABLE IF NOT EXISTS rotation_trade_references (
  rotation_id INTEGER PRIMARY KEY REFERENCES rotation_reviews(rotation_id) ON DELETE CASCADE,
  held_trade_date TEXT NOT NULL,
  candidate_trade_date TEXT NOT NULL,
  held_reference_price REAL NOT NULL CHECK(held_reference_price > 0),
  candidate_reference_price REAL NOT NULL CHECK(candidate_reference_price > 0),
  source_id INTEGER NOT NULL REFERENCES data_sources(source_id),
  captured_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rotation_outcomes (
  rotation_id INTEGER NOT NULL REFERENCES rotation_reviews(rotation_id) ON DELETE CASCADE,
  horizon_sessions INTEGER NOT NULL CHECK(horizon_sessions IN (5,10,20)),
  held_outcome_date TEXT NOT NULL,
  candidate_outcome_date TEXT NOT NULL,
  held_outcome_price REAL NOT NULL,
  candidate_outcome_price REAL NOT NULL,
  held_return_pct REAL NOT NULL,
  candidate_return_pct REAL NOT NULL,
  relative_outperformance_pct REAL NOT NULL,
  estimated_round_trip_cost_pct REAL,
  relative_after_cost_pct REAL,
  quality_status TEXT NOT NULL DEFAULT 'same_source_native_returns',
  evaluated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY(rotation_id, horizon_sessions)
);
CREATE INDEX IF NOT EXISTS idx_rotation_outcomes_horizon ON rotation_outcomes(horizon_sessions, relative_outperformance_pct);

INSERT OR IGNORE INTO schema_migrations(version,description)
VALUES ('0.2.1','Forward evaluation of rotation decisions over 5, 10 and 20 sessions');
