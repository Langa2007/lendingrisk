# ADR 0007: Liquidity from periodic snapshots (Python), concentration against the chain total

Date: 2026-12-02 | Status: accepted

## Context
Run risk needs three things the indexer does not record: reserve TOTALS (supply, debt, cash), a TIME SERIES of them (for
trend and runway), and DEPOSITOR concentration. The indexer only knows accounts it has touched since its start block, so a
share computed "among indexed accounts" can be badly wrong.

## Decision
1. **Snapshots, not events.** `tahadhari liquidity snapshot` reads every reserve at one block (data provider + underlying
   `balanceOf(aToken)` for cash + strategy getters) via Multicall3 and stores a row per (reserve, block). The series is
   built by repeating this (live: `watch`; history: `backfill` on an archive RPC). No Rust change.
2. **Parameter changes by diffing** consecutive snapshots (LTV, LT, bonus, caps, flags, rate curve): no governance-event
   decoding, and nothing is missed if the event shape changes.
3. **Self-verifying rate model.** The strategy parameters are read from whichever strategy version is deployed (v1 getters
   in ray, v2 in bps, best effort). `liquidity verify` checks that OUR formula reproduces the protocol's reported borrow
   rate; a mismatch is flagged and every number derived from the parameters is untrusted.
4. **Concentration against the TRUE total.** Shares are `account balance / chain total` (from the snapshot), so the top-1
   share is EXACT for that account; top-N and HHI are LOWER BOUNDS; `coverage` reports how much of the total the indexed
   accounts explain, and `partial_coverage` is raised below 50%.
5. **A run score with a breakdown, not a probability.** 0-100, every component listed. Calibration is Phase 9's job.

## Consequences
+ Works with the data we have, and says plainly when it does not know.
- A snapshot costs ~6 calls per reserve (one multicall). Backfill needs archive state.
- Whale share needs the indexer to have seen the whale; the lower-bound language is what keeps that honest.
- Utilization history only exists from the first snapshot (or a backfill).
