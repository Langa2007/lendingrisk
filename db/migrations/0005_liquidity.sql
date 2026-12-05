-- Phase 4: liquidity snapshots, parameter-change log, per-reserve status. Idempotent.

-- One row per (reserve, block): totals, cash, rates, caps, strategy parameters, flags. Written by `tahadhari liquidity snapshot`.
CREATE TABLE IF NOT EXISTS liquidity_snapshot (
  protocol        text             NOT NULL,
  chain_id        bigint           NOT NULL,
  block_number    bigint           NOT NULL,
  ts              timestamptz      NOT NULL,
  asset           text             NOT NULL,
  symbol          text             NOT NULL,
  decimals        integer          NOT NULL,
  total_supply    numeric          NOT NULL,   -- aToken total supply, token units
  total_debt      numeric          NOT NULL,
  cash            numeric          NOT NULL,   -- underlying held by the aToken: withdrawable now
  utilization     double precision NOT NULL,
  borrow_rate     double precision NOT NULL,   -- annual fraction, as stored by the protocol
  supply_rate     double precision NOT NULL,
  supply_cap      numeric          NOT NULL,   -- whole tokens, 0 = none
  borrow_cap      numeric          NOT NULL,
  optimal_usage   double precision,            -- NULL when the strategy could not be read
  base_rate       double precision,
  slope1          double precision,
  slope2          double precision,
  reserve_factor  double precision,
  rate_model      text             NOT NULL DEFAULT 'unknown',
  ltv             integer          NOT NULL,
  liq_threshold   integer          NOT NULL,
  liq_bonus       integer          NOT NULL,
  is_active       boolean          NOT NULL,
  is_frozen       boolean          NOT NULL,
  is_paused       boolean          NOT NULL,
  PRIMARY KEY (protocol, chain_id, asset, block_number)
);
CREATE INDEX IF NOT EXISTS liquidity_snapshot_ts_idx ON liquidity_snapshot (protocol, chain_id, asset, ts DESC);
CREATE INDEX IF NOT EXISTS liquidity_snapshot_block_idx ON liquidity_snapshot (protocol, chain_id, block_number DESC);

-- Governance (or a guardian) changed something about a reserve: found by diffing consecutive snapshots.
CREATE TABLE IF NOT EXISTS param_change (
  protocol     text        NOT NULL,
  chain_id     bigint      NOT NULL,
  block_number bigint      NOT NULL,
  ts           timestamptz NOT NULL,
  asset        text        NOT NULL,
  symbol       text        NOT NULL,
  field        text        NOT NULL,
  old_value    text        NOT NULL,
  new_value    text        NOT NULL,
  PRIMARY KEY (protocol, chain_id, asset, field, block_number)
);
CREATE INDEX IF NOT EXISTS param_change_ts_idx ON param_change (protocol, chain_id, ts DESC);

-- Latest evaluation per reserve (replaced on every publish)
CREATE TABLE IF NOT EXISTS liquidity_status (
  protocol      text             NOT NULL,
  chain_id      bigint           NOT NULL,
  asset         text             NOT NULL,
  symbol        text             NOT NULL,
  block_number  bigint           NOT NULL,
  evaluated_at  timestamptz      NOT NULL,
  utilization   double precision NOT NULL,
  run_score     double precision NOT NULL,
  runway_hours  double precision,
  details       jsonb            NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY (protocol, chain_id, asset)
);
