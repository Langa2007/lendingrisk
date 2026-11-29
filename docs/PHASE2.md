# Phase 2: health engine and liquidation depth (Python)

Goal: turn the indexer's positions into risk numbers: health factors, a liquidation depth curve per asset, a whale
watchlist, and metrics published for the alert service. Exit criteria (PHASES.md): ETH depth curve matches an
independent calculation on a snapshot; `tahadhari depth --asset WETH` prints a table; golden tests pass. Tag `v0.2.0`.

## What exists

```
engine/tahadhari/
  aave_math.py   Aave's ray/wad/percent math and interest indices, exactly (Python ints)
  models.py      AssetParams, EModeCategory, Market, Account, AccountData
  health.py      exact_account_data = port of GenericLogic.calculateUserAccountData (+ eMode rules)
  book.py        Book: every account as dense USD matrices W (LT-weighted collateral), C (collateral), D (debt)
  depth.py       liquidation depth curves (3 modes), close-factor policy, naive shortfall
  report.py      HF histogram, distance to liquidation (uniform + closed form per asset), whale watchlist
  priority.py    provably-safe skip bound HF >= (1+m)/(1-m), tiers, nearest-to-liquidation
  crosscheck.py  slow independent recomputation of depth (shock price -> exact HF per account)
  market.py      chain reader: parameters, prices, indices, eMode at ONE pinned block via Multicall3; golden reads
  db.py          Postgres access     publish.py  metrics -> risk_snapshot + Redis stream:metric (metric.v1)
  settings.py    env/.env config     cli.py      tahadhari status|snapshot|hf|depth|crosscheck|verify|publish|run
engine/tests/    37 tests (unit, property-based with hypothesis, DB round-trips when TEST_DATABASE_URL is set)
db/migrations/0003_market_snapshot.sql   market_snapshot, emode_category_snapshot, account_health
scripts/mock_rpc.py                      extended fake Aave node (prices, parameters, eMode, getUserAccountData)
docs/methodology/liquidation-depth.md    the maths   docs/adr/0005-...   why exact ints + float matrices
```

## How it works (read before the code)
1. **Snapshot.** `tahadhari snapshot` reads, at the indexer's cursor block, each reserve's LTV/LT/bonus, oracle price,
   and the *normalized* supply/debt indices (so interest that accrued with no event is included), plus eMode
   categories. It stores them in `market_snapshot`.
2. **Exact health factor** (`health.py`). Real balance = scaled balance x normalized index (half-up ray rounding);
   USD base = price x balance / 10^decimals (integer division); weighted LT is averaged with integer division;
   HF = percentMul(collateral, avgLT) / debt (wadDiv). Same steps as the contract.
3. **The Book.** The same integers become float matrices so a scenario is a matrix product:
   `HF(m) = (W @ m) / (D @ m)`. A liquidatable account is one where `W@m < D@m`.
4. **Depth.** For asset A and each move g: shock the matrices, count accounts with HF < 1, sum their debt, apply the
   close factor (50%, 100% below HF 0.95 or for small positions), sum their collateral. Modes: `price`
   (collateral and debt of A both revalued), `collateral_only`, `debt_up` (A rises, borrowers of A hurt).
5. **Two independent checks.** `tahadhari verify` compares the exact calculation with `Pool.getUserAccountData`
   (golden test against the protocol). `tahadhari crosscheck` compares the fast depth curve with a slow exact
   recomputation. Property tests (hypothesis) prove: depth is monotone in the move, HF is monotone in collateral
   price, the closed-form distance is the exact liquidation boundary, and the priority skip-bound never skips an
   account that could cross HF = 1.

## Setup
```bash
cd ~/Projects/lendingrisk                      # your repo
tar xzf ~/Downloads/phase2.tar.gz              # adds engine/ (replaces the Phase 0 stub), make/, scripts/, docs/, db/...
echo 'include make/phase2.mk' >> Makefile
make migrate                                   # applies 0003 (idempotent)
source engine/.venv/bin/activate               # your existing venv
pip install -e "engine[dev]"                   # installs the tahadhari command + web3, numpy, hypothesis...
make phase2-check                              # ruff + 37 tests (the 2 DB tests need `make up`)
```
Optional `.env` lines (defaults shown): `CLOSE_FACTOR_DEFAULT=0.5`, `CLOSE_FACTOR_FULL_BELOW_HF=0.95`,
`CLOSE_FACTOR_DUST_USD=2000`, `EMODE_SCAN=25`, `REDIS_URL=redis://localhost:6379`.

## 1. Prove it without an RPC key (fake Aave node)
Terminals: A = fake node, B = indexer (Phase 1 binary), C = engine.
```bash
# A
python scripts/mock_rpc.py                                   # 40-block chain, 3 reserves, one eMode account
# B
export RPC_URL=http://127.0.0.1:8545 CHAIN_ID=31337
cargo run -p indexer -- run --start-block 1
# C  (same exports)
tahadhari snapshot                    # 3 assets, 1 eMode category
tahadhari verify --sample 50          # PASS: exact calculation == Pool.getUserAccountData (incl. the eMode account)
tahadhari hf --top 5                  # ALICE HF 1.278, CAROL (eMode 1) HF 1.339
tahadhari depth --asset WETH          # ALICE liquidatable between -20% and -25% (hand calc: -21.7%)
tahadhari depth --asset WETH --mode debt_up     # CAROL (borrowed WETH) liquidatable at about +34%
tahadhari crosscheck --asset WETH     # PASS: fast == exact at every point
curl -X POST "localhost:8545/admin/price?asset=WETH&usd=1500"
tahadhari snapshot && tahadhari verify && tahadhari hf --top 3      # ALICE now HF 0.958: liquidatable
tahadhari publish                     # metrics -> risk_snapshot, account_health (+ Redis stream:metric if REDIS_URL set)
```
In my own run of exactly this flow the numbers matched my hand calculations (ALICE: 6 WETH at index 1.02 x $2,000 x
83% = $10,159 against 7,500 USDC at index 1.06 = $7,950, HF 1.278; liquidatable at -21.7%).

## 2. Run it on real Aave
After Phase 1 has indexed a recent window (`make verify-state` PASS):
```bash
tahadhari snapshot                    # prices, parameters, indices, eMode categories
tahadhari verify --sample 200         # THE golden test. Non-eMode must be 100% exact.
tahadhari hf --top 20
tahadhari depth --asset WETH
tahadhari crosscheck --asset WETH
tahadhari publish
```
`verify` prints a per-account diff for any mismatch. Read the outcome like this:
| Result | Meaning |
|---|---|
| all exact | state, prices, indices and the HF port are all right |
| non-eMode mismatch | stale/missed indexer state (run `make verify-state`), snapshot older than the indexer, or a real bug: paste me the diff |
| only eMode mismatches | the eMode strategy for your Aave version is not matched yet (v3.2+ bitmaps are experimental): paste me the output |

## Exit-criteria checklist
- [ ] `tahadhari verify --sample 200` on mainnet data: non-eMode 100% exact (eMode exact or flagged UNVERIFIED)
- [ ] `tahadhari crosscheck --asset WETH` PASS
- [ ] `tahadhari depth --asset WETH` prints a table you can sanity-check by hand for one account
- [ ] `make phase2-check` clean
- [ ] `git add -A && git commit -m "feat(engine): phase 2 health and depth" && git tag v0.2.0`

## What was and was NOT tested
Tested: all math and invariants (37 tests incl. property-based); Postgres round-trips on a real PostgreSQL 16;
the whole pipeline (indexer -> snapshot -> verify -> hf -> depth -> crosscheck -> publish) against the fake node,
including a price change; 66 published messages validated against `schemas/json/metric.v1.json` and read back from a
real Redis; legacy eMode with exact agreement.
**Not tested:** real Aave contracts or a real node (the golden test against YOUR real pool is the first real test of
the parameter/price reads and of the eMode rules); eMode **bitmap** strategy (v3.2+) beyond unit tests; the
`getEModeCategoryData` ABI of every Aave version; the close-factor policy against the live contract; TimescaleDB.

## Known gaps
- eMode on Aave v3.2+ (bitmap) is experimental. Accounts that do not match are reported, never silently trusted.
- Isolation mode, siloed borrowing, stable-rate debt are not modelled. Position values are as of the indexer cursor.
- `run` polls the DB cursor every few seconds (not a Redis consumer group yet) and re-snapshots every N blocks;
  Phase 3 replaces point-in-time prices with a streaming oracle monitor.
- The whale list is sensitive: use `--redact` for anything public (the alert service redacts by default in Phase 6).
- `crosscheck` only validates `price` mode; the other modes are covered by property tests.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `No market snapshot yet` | run `tahadhari snapshot` (needs the indexer to have a cursor) |
| `rpc ... eth_call` errors at old blocks | snapshot reads at the indexer cursor; if far behind head use an archive-capable RPC |
| many non-eMode mismatches | indexer lag or missed events: `make verify-state`; re-snapshot right after the indexer catches up |
| `getEModeCategoryData` decode warning | newer ABI: eMode accounts are flagged; paste the warning |
| `ModuleNotFoundError: tahadhari` | `pip install -e "engine[dev]"` inside the venv |

## Python concepts to study here
`dataclasses` (frozen vs mutable) -> `aave_math.py` (integer arithmetic, why `//` not `/`) -> `health.py` (domain rules as
code) -> `book.py` (numpy: broadcasting, `@`, `np.where(..., out=, where=)`) -> `depth.py` (vectorising a loop over
scenarios; `np.errstate`) -> `tests/` (pytest fixtures; hypothesis strategies: how properties find edge cases).
Exercises: (1) add a `collateral_only` check to `crosscheck` by revaluing columns; (2) add a `/metrics`-style
`tahadhari status --json`; (3) implement the Aave isolation-mode debt-ceiling check; (4) replace `run`'s polling with a
Redis consumer group on `stream:block_processed`.
