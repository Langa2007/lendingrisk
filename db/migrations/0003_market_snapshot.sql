-- Phase 2: reference data the engine needs to turn scaled balances into USD, plus per-account results. Idempotent.

-- One row per (block, asset): parameters, oracle price and normalized indices read from the chain at that block.
CREATE TABLE IF NOT EXISTS market_snapshot (
  protocol           text        NOT NULL,
  chain_id           bigint      NOT NULL,
  block_number       bigint      NOT NULL,
  ts                 timestamptz NOT NULL,
  asset              text        NOT NULL,
  symbol             text        NOT NULL,
  decimals           integer     NOT NULL,
  ltv                integer     NOT NULL,   -- basis points
  liq_threshold      integer     NOT NULL,   -- basis points
  liq_bonus          integer     NOT NULL,   -- basis points, 10500 = 5% bonus
  price_usd8         numeric     NOT NULL,   -- Aave base currency: USD x 1e8
  norm_income        numeric     NOT NULL,   -- ray: real supply   = scaled x norm_income
  norm_debt          numeric     NOT NULL,   -- ray: real var debt = scaled x norm_debt
  emode_category     integer     NOT NULL DEFAULT 0,
  active             boolean     NOT NULL DEFAULT true,
  frozen             boolean     NOT NULL DEFAULT false,
  PRIMARY KEY (protocol, chain_id, block_number, asset)
);
CREATE INDEX IF NOT EXISTS market_snapshot_latest_idx ON market_snapshot (protocol, chain_id, block_number DESC);

CREATE TABLE IF NOT EXISTS emode_category_snapshot (
  protocol          text    NOT NULL,
  chain_id          bigint  NOT NULL,
  block_number      bigint  NOT NULL,
  category          integer NOT NULL,
  ltv               integer NOT NULL,
  liq_threshold     integer NOT NULL,
  liq_bonus         integer NOT NULL,
  label             text    NOT NULL DEFAULT '',
  price_usd8        numeric,                 -- legacy price-source price, NULL if none
  collateral_assets text[],                  -- v3.2+ bitmap strategy, NULL for legacy
  PRIMARY KEY (protocol, chain_id, block_number, category)
);

-- Latest computed health per account (replaced on every run). Powers the whale list and dashboards.
CREATE TABLE IF NOT EXISTS account_health (
  protocol        text             NOT NULL,
  chain_id        bigint           NOT NULL,
  account         text             NOT NULL,
  block_number    bigint           NOT NULL,
  health_factor   double precision,            -- NULL = no debt
  collateral_usd  double precision NOT NULL,
  weighted_collateral_usd double precision NOT NULL,
  debt_usd        double precision NOT NULL,
  emode           integer          NOT NULL DEFAULT 0,
  PRIMARY KEY (protocol, chain_id, account)
);
CREATE INDEX IF NOT EXISTS account_health_hf_idx ON account_health (protocol, chain_id, health_factor) WHERE health_factor IS NOT NULL;
