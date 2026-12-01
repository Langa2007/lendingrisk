# ADR 0006: Record Chainlink rounds by polling each block, not by decoding AnswerUpdated logs

Date: 2026-12-01 | Status: accepted

## Context
Two ways to learn that a feed updated: (a) decode the aggregator's `AnswerUpdated` log; (b) call the feed proxy's
`latestRoundData()` every block and notice the round changed. Aave's oracle reads exactly what (b) returns.

## Decision
Live mode polls `latestRoundData()` of every watched feed once per block (one Multicall3 call for all feeds, pinned
to the block hash) and records a row when the round id differs from the last recorded round.

## Why
- It records what the PROTOCOL sees (the proxy), including aggregator upgrades behind the proxy, which change the
  emitting contract and would silently break a log filter.
- It works for feeds that are adapters or composites (several Aave assets are priced by wrappers that emit no
  AnswerUpdated event).
- It is reorg-safe by the same mechanism as positions: rows are keyed by block and deleted on rollback; after a
  rollback the last recorded round is reloaded from the database.
- Staleness needs no row at all: a feed that stops updating simply has an old `updated_at`.

## Consequences
- One extra eth_call per block (cheap, batched). Backfill does NOT record oracle rows (it would need a historical call
  per block per feed); history comes from `scripts/chainlink_history.py` (getRoundData, no archive needed) or Phase 9 data.
- The first block seen live records a baseline row per feed.
- A feed whose call reverts is skipped and counted (`oracle_read_errors_total`), never fatal.
