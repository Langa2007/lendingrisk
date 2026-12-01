-- Phase 3: oracle monitoring. Idempotent.

-- oracle_update already exists (0001). Add the round's start time (for the L2 sequencer feed it is when the
-- current status began) and indexes that make reorg rollback and "latest round per feed" cheap.
ALTER TABLE oracle_update ADD COLUMN IF NOT EXISTS started_at timestamptz;
CREATE INDEX IF NOT EXISTS oracle_update_block_idx ON oracle_update (chain_id, block_number);
CREATE INDEX IF NOT EXISTS oracle_update_feed_idx   ON oracle_update (chain_id, feed, block_number DESC);

-- Which Chainlink feeds the indexer watches (resolved from the Aave oracle + EXTRA_FEEDS)
CREATE TABLE IF NOT EXISTS oracle_feed (
  protocol      text    NOT NULL,
  chain_id      bigint  NOT NULL,
  feed          text    NOT NULL,
  asset         text,                      -- reserve it prices (NULL for extra feeds)
  kind          text    NOT NULL,          -- price | sequencer
  description   text    NOT NULL,
  decimals      integer NOT NULL,
  updated_block bigint  NOT NULL,
  PRIMARY KEY (protocol, chain_id, feed)
);

-- Latest computed status per feed (replaced on every run of `tahadhari oracle publish`)
CREATE TABLE IF NOT EXISTS oracle_status (
  protocol        text             NOT NULL,
  chain_id        bigint           NOT NULL,
  feed            text             NOT NULL,
  block_number    bigint           NOT NULL,
  evaluated_at    timestamptz      NOT NULL,
  symbol          text             NOT NULL,
  state           text             NOT NULL,   -- ok | late | stale | dead | down | grace
  age_seconds     double precision,
  staleness_ratio double precision,
  deviation_bps   double precision,
  health_score    double precision NOT NULL,
  details         jsonb            NOT NULL DEFAULT '{}'::jsonb,
  PRIMARY KEY (protocol, chain_id, feed)
);
