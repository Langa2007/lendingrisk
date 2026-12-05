# Phase 4: liquidity, run risk and concentration (Python)

Goal: cover the failure modes that are not about prices: a reserve running out of cash, depositors the system depends on,
and which accounts cause the damage in a stress. Exit criteria (PHASES.md): a historical reserve with a high-utilization
episode shows rising run risk BEFORE the episode; the whale-decomposition tool prints "top-1 account accounts for X% of
stress bad debt". Tag `v0.4.0`.

## What exists

```
engine/tahadhari/
  stats/        ewma.py (EWMA, z-score) | cusum.py (two-sided CUSUM) | trend.py (OLS, Theil-Sen, time-to-threshold)
  liquidity/    rates.py      Aave rate curve, utilization, strategy parsers (v1 ray, v2 bps)
                snapshot.py   ReserveLiquidity (one reserve at one block) + check_rate_model (golden check)
                runs.py       withdrawal scenarios, withdrawal capacity, run score with breakdown
                concentration.py  honest shares, HHI, per-reserve concentration, stress decomposition per account
                status.py     trend/runway/z/CUSUM + flags + run score per reserve     params.py   parameter-change diff
                liq_volume.py hourly liquidation volume features     replay.py   no-look-ahead replay of a past episode
                cli.py        tahadhari liquidity snapshot|status|verify|runs|series|backfill|replay|publish|watch|params,
                              tahadhari concentration, tahadhari stress-whales
  market.py     ChainReader.liquidity_snapshot (data provider, caps, paused, strategy, underlying cash) + decode_rate_params
db/migrations/0005_liquidity.sql   liquidity_snapshot, param_change, liquidity_status
config/alerts.liquidity.yaml       rules for the Phase 6 alert service
scripts/mock_rpc.py                fake node now has reserve totals, rate strategies, caps, a USDC depositor, a liquidation,
                                   /admin/drift  /admin/liquidity  /admin/param (governance, freeze, pause, misread)
docs/methodology/liquidity-and-runs.md  concentration.md     docs/adr/0007-...
```
No Rust change in this phase: the indexer from Phase 3 is unchanged.

## How it works
1. **Snapshot** (`liquidity snapshot`): at the indexer's cursor block, via one Multicall3 per batch, read for every reserve:
   totals (aToken supply, debt), cash (`underlying.balanceOf(aToken)`), caps, paused/frozen/active, reserve factor, LTV/LT/bonus
   and the rate-strategy parameters. Compare with the previous snapshot and log any parameter change.
2. **Golden check** (`liquidity verify`): does OUR rate formula, fed the strategy parameters we read, reproduce the borrow rate
   the protocol reports? If not, the parameters were misread and the reserve is flagged.
3. **Status** (`liquidity status`): utilization vs kink, rates, cash, cap usage, trend and runway to 99% utilization
   (Theil-Sen), EWMA z-score and CUSUM drift, depositor concentration against the chain total, flags, run score.
4. **Scenarios** (`liquidity runs`): 10/30/50% of deposits leave, and the largest indexed depositor leaves alone.
5. **Concentration and stress** (`concentration`, `stress-whales`): exact top-1 share, lower-bound top-5 and HHI, coverage; and the
   per-account decomposition of a stress scenario that ties back to the Phase 2 depth curve.
6. **History** (`liquidity backfill` on an archive RPC, then `liquidity replay`): rolling-window features with no look-ahead,
   and how many minutes before the episode each signal first fired.

## Setup
```bash
cd ~/Projects/lendingrisk
tar xzf ~/Downloads/phase4.tar.gz
echo 'include make/phase4.mk' >> Makefile
make up && make migrate                     # applies 0005 (idempotent)
source engine/.venv/bin/activate && pip install -e "engine[dev]"
make phase4-check                           # ruff + 98 tests (4 need `make up`)
```

## 1. Prove it without an RPC key (fake node)
```bash
# terminal A
python scripts/mock_rpc.py
# terminal B (indexer)
export RPC_URL=http://127.0.0.1:8545 CHAIN_ID=31337
cargo run -p indexer -- run --start-block 1
# terminal C (same exports)
tahadhari snapshot                       # Phase 2 market snapshot (prices, indices) used for balances
tahadhari liquidity snapshot
tahadhari liquidity verify               # PASS: our rate formula reproduces the on-chain rate for all 3 reserves
tahadhari liquidity status               # USDC at its 90% kink, one 40% depositor, both caps near: run score 45
curl -X POST "localhost:8545/admin/drift?asset=USDC&debt=2000"      # borrowers keep borrowing: +2,000 USDC per block
for i in $(seq 12); do curl -s -X POST "localhost:8545/admin/mine?n=1" >/dev/null; sleep 0.7; tahadhari liquidity snapshot >/dev/null; done
tahadhari liquidity series --asset USDC  # trend +0.12 util/hour, runway to 99% about 0.7 h, CUSUM alarm
tahadhari liquidity runs --asset USDC --withdraw 0.05 0.1 0.3        # 5% is payable; 10% and 30% leave depositors stuck
curl -X POST "localhost:8545/admin/param?asset=USDC&field=lt&value=7500"     # governance: LT 7800 -> 7500
curl -X POST "localhost:8545/admin/param?asset=USDC&field=freeze&value=1"
curl -X POST "localhost:8545/admin/mine?n=1"; sleep 1; tahadhari liquidity snapshot   # prints each PARAM CHANGE
curl -X POST "localhost:8545/admin/param?asset=USDC&field=misread_slope2&value=0.5"  # simulate a misread strategy
curl -X POST "localhost:8545/admin/mine?n=1"; sleep 1; tahadhari liquidity snapshot; tahadhari liquidity verify   # FAIL, exit 1
tahadhari concentration
tahadhari stress-whales --asset WETH --move 0.5       # the top-1 account accounts for 100% of stress bad debt (one borrower)
tahadhari liquidity publish              # metrics, liquidity_status, liquidation volume (the mock has one liquidation)
```
Historical replay on the fake node (the run-up is very fast, so it demonstrates the mechanism, not a meaningful lead):
```bash
curl -X POST "localhost:8545/admin/drift?asset=USDC&debt=20000"; curl -X POST "localhost:8545/admin/mine?n=45"
tahadhari liquidity backfill --from-block 40 --to-block 85 --step 1 --reserve USDC
tahadhari liquidity replay --asset USDC --window 6
```
In my own runs the numbers matched hand calculations (USDC: debt 4.5M of 5.0M supply = 90%; Dave's 1.9M scaled USDC at index
1.05 = 1,995,000 = 39.9% of supply; stress shortfall for Alice at -50% WETH = $1,830 = 100%).

## 2. Run it on real Aave
1. Indexer running (Phase 1) and `tahadhari snapshot` done (Phase 2).
2. `tahadhari liquidity snapshot && tahadhari liquidity verify`. **This is the first real test of the data-provider functions and
   the strategy getters.** All reserves should PASS. A MISMATCH or `rate_params_unknown` means the deployed Aave version's ABI
   differs (v3.2+ strategies are decoded best-effort): paste me the output.
3. `tahadhari liquidity status` and `tahadhari concentration` (read `coverage`: with a short indexer history it will be low).
4. Keep collecting: `tahadhari liquidity watch` (a snapshot every 30 s by default). Utilization history exists only from now.
5. **The exit-criterion check on real history** (needs an archive-capable RPC for old blocks):
   pick a reserve and a past window that contained a high-utilization episode (for example a stablecoin reserve in a
   market panic), then
   ```bash
   tahadhari liquidity backfill --from-block <A> --to-block <B> --step 300 --reserve USDC    # ~hourly snapshots
   tahadhari liquidity replay --asset USDC --window 8
   ```
   It prints, for each signal (runway below 24 h, CUSUM alarm, above-kink, partial score over 20), how many minutes before
   utilization first reached 99% it fired. The replay uses only the data available at each point. I cannot tell you in
   advance whether a given real episode shows a lead: report what you find, including episodes with no warning.
6. `tahadhari stress-whales --asset WETH --move 0.5` for the "top-1 account = X% of stress bad debt" statement.

## Exit-criteria checklist
- [ ] `tahadhari liquidity verify` PASS on mainnet (every reserve)
- [ ] `tahadhari stress-whales` prints the top-1 share of stress bad debt, with coverage understood
- [ ] a real replay run (archive RPC): lead times written down in `docs/postmortems/` whether good or bad
- [ ] `make phase4-check` clean; `git tag v0.4.0`

## What was and was NOT tested
Tested: all maths (rate curve continuity/monotonicity, CUSUM, Theil-Sen, run score bounds, concentration lower-bound
semantics, decomposition sums equal to the Phase 2 depth curve in every mode), parameter diff, strategy decoding (v1, v2 bps,
v2 ray, garbage), replay has no look-ahead (truncating the future never changes earlier rows), Postgres round-trips on a
real PostgreSQL 16, the whole pipeline on the fake node (snapshot, golden check pass and fail, trend and runway matching hand
calculation, run scenarios, parameter changes, concentration, stress decomposition, publish, backfill and replay, Redis
messages validated against metric.v1), and Phase 2 and Phase 3 still pass on the extended mock.
**Not tested:** real Aave data-provider/strategy ABIs (`getReserveData`, `getReserveCaps`, `getPaused`,
`getInterestRateStrategyAddress`, strategy getters) on any real deployment; the v2 (bps) strategy decode on a real strategy
(unit-tested on synthetic bytes only); archive backfill on a real node; the run score's usefulness on real episodes
(uncalibrated by design); behaviour at mainnet reserve counts and snapshot rates.

## Known gaps
See "Limitations" in the two methodology docs. In short: indexer coverage limits depositor data; utilization history starts at
the first snapshot; no borrower-response dynamics (Phase 12); runway is a linear extrapolation; stable debt rate not modelled.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `No liquidity snapshot yet` | `tahadhari liquidity snapshot` |
| `rate_params_unknown` / verify MISMATCH | the strategy ABI of your Aave version is not matched: paste the output |
| `partial_coverage` everywhere | the indexer has only seen part of the deposits: widen its window or accept lower bounds |
| `need >= 4 snapshots` / runway `-` | run `liquidity watch` for a while, or `liquidity backfill` |
| backfill errors on old blocks | the RPC is not archive-capable for that range |
| `no depositor data` | run `tahadhari snapshot` (needs the Phase 2 market snapshot) |

## Python concepts to study here
`numpy` percentiles and robust statistics (why median-of-slopes beats least squares), CUSUM as a sequential test,
dataclasses with derived properties, a golden test that checks a MODEL against its source of truth, property tests that
assert monotonicity and boundedness, and the "no look-ahead" test pattern (truncate the future, results must not change).
Exercises: (1) add a Curve/Balancer-style reserve model; (2) make `runs` simulate borrowers repaying as the rate jumps;
(3) cluster addresses that always move together into one entity for concentration; (4) calibrate the run score on a
labelled set of past episodes.
