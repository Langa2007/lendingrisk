# Liquidation depth: methodology

## Question
If the price of asset A moves by g, how much debt becomes liquidatable, and how much can liquidators actually repay?

## Per-account model
For account i and asset k (USD): W[i,k] = collateral value x liquidation threshold, C[i,k] = raw collateral value,
D[i,k] = debt value. With price multipliers m (1 = no move):

    HF_i(m) = sum_k W[i,k] m_k / sum_k D[i,k] m_k          liquidatable  <=>  HF_i < 1  <=>  sum(W m) < sum(D m)

This is exact for Aave v3 except that the protocol's weighted-average LT is integer-rounded; `tahadhari verify`
proves the baseline (m = 1) equals the protocol bit for bit, and the unit tests prove the float matrix agrees with
the exact calculation to ~1e-9.

## Scenario modes
| Mode | What moves | Use |
|---|---|---|
| `price` | asset price falls by g: its collateral AND its debt are revalued | realistic market move |
| `collateral_only` | only that asset's collateral value falls | isolate collateral exposure |
| `debt_up` | asset price RISES by g: debt in that asset grows | squeeze on borrowers of that asset |

## Outputs per point
- **liquidatable debt**: sum of debt (at shocked prices) of accounts with HF < 1
- **repayable debt**: liquidatable debt x close factor. Aave v3: 50% by default, 100% when HF < 0.95, and (v3.3+)
  100% for small positions. The policy is configurable (`CLOSE_FACTOR_*` in `.env`). **Verify it against the
  `LiquidationLogic.sol` of the Aave version you monitor**: I could not check the live contract.
- **collateral at risk**: raw collateral of those accounts
- **naive shortfall (LOWER BOUND on bad debt)**: sum of max(0, debt - collateral) with zero slippage and no bonus.
  Phase 5 replaces this with a real model (DEX impact, liquidator capacity, cascades).

## Per-account distance to liquidation
- Uniform collateral drop: `1 - 1/HF`.
- Single asset k (collateral side), closed form: `g_k = (W - D) / W_k`, reachable only if g_k <= 1. Tested as the
  exact boundary (a hair below is safe, a hair above is liquidatable).

## Priority bound (which accounts need exact recomputation)
If collateral can fall and debt can rise by at most m: `HF' >= HF (1 - m)/(1 + m)`. So accounts with
`HF >= (1 + m)/(1 - m)` cannot cross 1 and are skipped. Property-tested: every account that crosses is a candidate.

## eMode
Legacy (v3.0/3.1): assets in the user's category use the category LT (and category price source if set), on both
collateral and debt sides. Bitmap (v3.2+): the category LT applies only to collateral assets in the category bitmap;
this strategy reads reserve ids via `getReserveData` and is **experimental** (not yet verified against a live pool).
Accounts whose exact HF disagrees with `getUserAccountData` are reported by `tahadhari verify` as UNVERIFIED.

## Limitations
- Positions are as of the indexer cursor; prices/indices as of the snapshot block (they are read at the same block).
- Shocks are instantaneous: no liquidation feedback (Phase 5), no oracle lag (Phase 3), no gas or liquidator limits.
- eMode price sources are assumed to move with the shocked asset in `crosscheck`; the fast path shocks columns only.
- Isolation mode, siloed borrowing, and stable-rate debt are not modelled.
