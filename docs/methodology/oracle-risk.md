# Oracle risk: methodology

A lending protocol is only as safe as the price it reads. Most oracle failures are not "the oracle was hacked": the
price was STALE, LAGGING the market, MASKING a depeg, unusable because the L2 sequencer was down, or an absurd
number (zero, negative, stuck at a floor). This monitor looks for each one separately and combines them into a score.

## What Chainlink guarantees (and does not)
A feed updates when the market moves by the **deviation threshold** OR when the **heartbeat** expires, whichever comes
first. So: a gap between oracle and market up to the deviation threshold is NORMAL; an update older than the heartbeat
means the feed stopped. Heartbeat and deviation are published on data.chain.link, not on-chain: they live in
`config/feeds.yaml` and are cross-checked against history by `tahadhari oracle history`.

## Detectors
| Detector | Definition | States / flags |
|---|---|---|
| **Staleness** | `ratio = (now - updatedAt) / heartbeat` | ok (<=1.0), late (<=1.5), stale (<=3.0), dead (>3.0); thresholds configurable |
| **Deviation vs market** | `dev_bps = (oracle - market)/market x 1e4`, market = median of the reference sources | ok (<= threshold), drift (<= 3x), `oracle_lag` (> 3x); `persistent_lag` if every sample in the last `persistence_s` is beyond 3x |
| **Oracle peg deviation** | `(oracle - peg)/peg x 1e4` | `peg_warn` (>= 50 bps), `depeg` (>= 200 bps) |
| **Market peg deviation** | same, using the market reference | `market_peg_warn`, `market_depeg` |
| **Masking** | market is off its peg (warn or depeg) while the ORACLE is still at the peg (ok) | `masking_depeg` (critical) |
| **Derived ratio** | `price(A/USD) / price(B/USD)` vs a peg, e.g. stETH/ETH | `ratio_warn`, `ratio_depeg`, `market_ratio_*` |
| **Invalid answer** | `answer <= 0` | `invalid_answer` (score 0) |
| **L2 sequencer** | feed answer 0 = up, 1 = down; `startedAt` = when the status began | down; grace (up for <= `grace_s`); ok |
| **Unconfigured** | feed not in `feeds.yaml` | `unconfigured` (defaults used; do not trust staleness numbers) |

### Why masking is the dangerous one
During a stablecoin depeg the protocol keeps valuing the collateral at par for as long as the oracle says 1.00. Borrowers
can then borrow real assets against collateral the market already prices at 0.88, and liquidations do not trigger
because the protocol's health factors still look fine. The monitor therefore compares the oracle to an INDEPENDENT
market view, not just to its own history.

## Health score (0-100, with a breakdown)
`score = max(0, 100 - sum(penalties))`. Every penalty is reported in `breakdown`, nothing is hidden.

| Penalty | Rule | Max |
|---|---|---|
| staleness | linear from 0 at `late_at` (1.0x) to max at `dead_at` (3.0x) | 60 |
| deviation | linear from 0 at the feed's own threshold to max at `lag_factor` x threshold | 25 |
| peg | warn = half, depeg = full | 30 |
| masking | flat | 40 |
| invalid answer | flat | 100 |
| sequencer | down = 100, grace = 50 | 100 |

Property-tested: the score is always in [0, 100], and increasing staleness never raises it.

## Reference sources
- `http`: any JSON price endpoint (CEX ticker, your own service).
- `univ3`: time-weighted average price from a Uniswap v3 pool's own oracle (`observe`), arithmetic-mean tick over the window.
  Manipulation-resistant over the window, lags by about half the window, needs no archive node.
- Several sources are combined by the MEDIAN so one bad source cannot move the result. A deviation is EVIDENCE, not proof:
  a CEX can glitch and a TWAP lags in fast markets.

## Limitations (read before trusting an alert)
1. **Heartbeat/deviation come from config.** A wrong heartbeat gives false alerts (too short) or missed ones (too long).
2. **Time base.** Age is measured against the indexer's last processed block time. If the indexer lags, ages are
   understated; alert on indexer lag separately. `--wall-clock` uses the real clock instead.
3. **Stablecoin references.** A CEX that quotes USDC/USD at par is useless as a depeg reference; use an on-chain pool
   (TWAP) or a market where the stablecoin floats.
4. **Not covered yet:** aggregators' `minAnswer`/`maxAnswer` circuit-breaker bounds (a feed can get STUCK at its floor
   while the real price keeps falling: the Terra/LUNA failure mode); proxy `aggregator()` upgrades; oracle-extractable
   value and update-tx ordering; Aave's own price caps/adapters (CAPO) for LSTs. These are the natural Phase 3b.
5. **Historical oracle rows** exist only from the moment the indexer ran live; use `scripts/chainlink_history.py`
   for the past (current phase only).
