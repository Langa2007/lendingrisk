# Concentration: methodology

## The question
Who would break the system if they moved? Two versions: (1) which depositors/borrowers does a reserve depend on, and
(2) in a stress scenario, which accounts cause the loss?

## Honest shares
The indexer only knows accounts it has touched since its start block. A share "among indexed accounts" would therefore
overstate concentration whenever coverage is partial. So every share is computed against the reserve's TRUE total read
from the chain (`aToken total supply`, `total debt`):

    share_i = balance_i / chain_total            (balance_i is exact: scaled balance x current index)

- **top-1 share**: EXACT for the largest indexed account (its true share of the whole reserve).
- **top-5 share, HHI**: LOWER BOUNDS (an un-indexed whale can only make real concentration higher).
- **coverage** = indexed total / chain total; below 50% the reserve gets `partial_coverage`.
- HHI = sum of squared shares (0 = perfectly spread, 1 = one holder). Only indexed accounts contribute, hence ">=".

## What is reported
`tahadhari concentration`: per reserve and side (deposit/borrow): holders seen, coverage, top-1 share, top-5, HHI lower
bound, top-1 account (`--redact` shortens addresses for anything public). Plus system-wide DEBT concentration in USD.

## Whale decomposition of stress loss
`tahadhari stress-whales --asset WETH --move 0.5 --mode price` shocks one asset and attributes the result to accounts, using
exactly the quantities of the Phase 2 depth curve (their per-account values sum to the depth curve's totals, which a test
enforces):
- **liquidatable debt**: debt of accounts with HF < 1 at the shocked prices
- **repayable debt**: that debt times the close factor
- **shortfall** (the default metric): `max(0, debt - collateral)` per account at the shocked prices, with zero slippage and
  no liquidation bonus. A LOWER BOUND on bad debt: Phase 5 models slippage, bonus, liquidator capacity and cascades.
The headline is "the top-1 account accounts for X% of stress bad debt", plus top-5, HHI and a ranked table.
If one account causes most of the loss, the fix is different (limits, monitoring that account) from when many small
accounts each contribute a little.

## Limitations
- Indexer coverage (above). `coverage` is always printed next to the shares; read it.
- Only the accounts' own positions are attributed; contagion through collateral prices is Phase 5.
- Contracts (treasuries, vaults, routers) are accounts too: a top "whale" can be a protocol that aggregates many users.
- Addresses are not clustered: one entity using several addresses looks like several small holders (Phase 11 experiments).
- Sensitive: a ranked list of accounts closest to causing damage is a target list. Use `--redact` publicly.
