# Liquidity and run risk: methodology

## The mechanism in one paragraph
Depositors supply an asset; borrowers take part of it. The borrowed part is NOT in the vault, so the amount that can be
withdrawn at any moment is only the **cash** left. If everyone tried to leave, the cash would run out and the rest would be
stuck until borrowers repay or liquidations return funds. Aave leans on one automatic defence: as utilization rises, the
borrow rate climbs (gently up to a kink, steeply after it), which should pull borrowers into repaying and attract new
deposits. This phase measures how close each reserve is to that wall, how fast it is approaching, and how exposed it is to a
few large depositors.

## Definitions
| Quantity | Formula | Notes |
|---|---|---|
| Utilization `U` | `debt / (debt + cash)` | `cash` = underlying held by the aToken (`balanceOf(aToken)`) |
| Borrow rate | `base + slope1 * U/opt` for `U <= opt`; `base + slope1 + slope2 * (U-opt)/(1-opt)` above | the kink is `opt` (Aave `OPTIMAL_USAGE_RATIO`) |
| Supply rate | `borrow * U * (1 - reserve_factor)` | |
| Withdrawal capacity | `cash / total_supply` | fraction of all deposits that could leave right now |
| Cap usage | `total_supply / supply_cap` and `total_debt / borrow_cap` | caps are in whole tokens; 0 = no cap |

## Trend, runway and drift
- **Trend**: Theil-Sen slope of utilization over the last `--hours` of snapshots (median of pairwise slopes: one bad
  snapshot cannot move it; OLS is available but is not used for the headline).
- **Runway**: hours until utilization reaches 99% at the current trend; 0 if it is already there; none if it is flat or falling.
- **EWMA z-score** of the latest utilization against the exponentially weighted baseline (clipped at +-100): "is this
  unusual compared with recent history?".
- **CUSUM** (two-sided, k = 0.5 sigma, h = 5): detects small, persistent shifts a z-score misses. Never alarms inside its own
  baseline window.
These are screening signals. They flag candidates for a human; they are not forecasts.

## Run scenarios
`liquidity runs` applies a withdrawal request `W` to a reserve: `paid = min(W, cash)`, `stuck = W - paid`,
`cash_after = cash - paid`, new utilization and the rates at that utilization. It answers "how many depositors cannot
exit?" for: 10/30/50% of all deposits, and the largest indexed depositor leaving alone. It does NOT model borrowers
repaying in response (that dynamic is Phase 12's agent-based simulation); the rate jump shown is the incentive, not the outcome.

## Run score (0-100, higher = more fragile)
Not a probability: Phase 9 backtests are what could calibrate it. Every component is listed in the breakdown.
| Component | Max | Rule |
|---|---|---|
| utilization | 35 | ramp from the kink to 100% |
| whale deposit share | 25 | top-1 share of TOTAL supply (5% to 30%) 15 + top-5 share (20% to 60%) 10 |
| cash cover | 25 | top depositor's balance / cash, ramp 0.25 to 1.0; no cash at all = full |
| runway | 15 | 72 h or more = 0, 6 h or less = full |
Property-tested: bounded to [0, 100] and monotone in utilization.

## Parameter changes
Governance and guardians can change LTV, liquidation threshold/bonus, caps, active/frozen/paused flags, reserve factor and
the rate curve at any time, and a change can make healthy positions suddenly unhealthy (a lower LT) or lock a market
(freeze/pause). `liquidity snapshot` diffs each snapshot against the previous one and records every changed field in
`param_change` (published as `param.change`).

## Liquidation volume
`liq.volume_usd_last_hour` sums recorded `LiquidationCall` debt repaid per hour (USD at the snapshot's prices) and compares the
last hour with the EWMA baseline (`liq.volume_zscore`). Liquidations cluster in stress, so a spike is an early confirmation.

## Self-checks
`tahadhari liquidity verify` re-derives each reserve's borrow rate from the strategy parameters we read and compares it with
the rate the protocol reports (tolerance 2% relative or 5 bps absolute, because the stored rate is as of the protocol's last
state change). A mismatch means the parameters were read wrongly; the reserve gets the flag `rate_model_mismatch`.

## Limitations
1. Depositor data covers only accounts the indexer has seen (see concentration.md for how shares stay honest).
2. Utilization history begins at the first snapshot; use `backfill` (archive RPC) for the past.
3. Stable-rate debt is read as part of total debt but its rate is not modelled; supply rate ignores unbacked/portal mints.
4. Aave v3.2+ rate strategies (v2) are decoded best-effort; unreadable strategies give `rate_params_unknown`, never guesses.
5. The runway assumes the recent linear trend continues. Real runs are not linear: treat it as a lower-quality early hint.
6. Withdrawals by depositors who also have debt are limited by their health factor; this phase ignores that (it makes real
   withdrawal capacity somewhat smaller than `cash / supply` suggests only for accounts using the asset as collateral).
