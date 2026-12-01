# Phase 3: oracle monitor (Rust recording + Python detection + Solidity lab)

Goal: detect when the prices the protocol uses are wrong, or at risk of being wrong, before that becomes bad debt.
Exit criteria (PHASES.md): a stale feed triggers a staleness flag within one block; a replay of a depeg shows the
deviation rising before or during the event. Tag `v0.3.0`.

## What exists

```
indexer/src (Rust)
  rpc.rs      load_feeds (Aave oracle getSourceOfAsset + EXTRA_FEEDS), read_feeds (latestRoundData for all feeds, one Multicall3)
  indexer.rs  records a row when a feed's round changes (live mode); reloads "last round" after every reorg
  store.rs    oracle_update rows + oracle_feed; rolled back with the block; emit.rs -> stream:oracle_update (oracle_update.v1)
db/migrations/0004_oracle.sql      oracle_feed, oracle_status, started_at, rollback indexes
engine/tahadhari/oracle (Python)
  staleness.py deviation.py depeg.py sequencer.py score.py     the detectors (pure functions)
  reference.py   HttpPriceSource, UniV3TwapSource (+ tick maths), median       config.py  feeds.yaml loader
  monitor.py     FeedSnapshot -> FeedStatus (flags + health score)             replay.py  history replay, synthetic depeg
  cli.py         tahadhari oracle status | publish | watch | history | replay
config/feeds.yaml (mainnet starting point: VERIFY values) | feeds.mock.yaml | alerts.oracle.yaml (rules for Phase 6)
scripts/chainlink_history.py     download recent rounds of a feed (getRoundData; no archive node) -> replay CSV
scripts/mock_rpc.py              fake node now has Chainlink feeds, an L2 sequencer feed, freeze/mine/ref/sequencer switches
contracts/src + test/oracle      MockAggregator, MockSequencerFeed, OracleGuard (+ naive consumer): 11 Foundry tests
docs/methodology/oracle-risk.md  the model     docs/adr/0006-poll-feeds-each-block.md   why per-block polling
learning/02-erc20-vault/test/Vault.invariant.t.sol   CORRECTED invariant test (see "A correction" below)
```

## A correction to Phase 0
In Phase 0 I told you to delete `balances[msg.sender] -= amount` from the vault and "watch the invariant fail". When I
ran that experiment for real, the invariants **passed**: they only compared totals, which that bug does not break. The
test is fixed: a new invariant, `invariant_SumOfUserBalancesEqualsTotalDeposits`, adds up every user's balance and fails
with the bug (I verified that it passes on the healthy vault and fails when either bug is introduced). Overwrite your copy
of `learning/02-erc20-vault/test/Vault.invariant.t.sol` with the one in this package and redo the exercise.

## How it works
1. **Recording (Rust).** Every live block, one Multicall3 call reads `latestRoundData()` of every watched feed (the
   Chainlink proxy behind each Aave reserve, plus `EXTRA_FEEDS`). If a feed's round id differs from the last one recorded,
   a row goes into `oracle_update` in the same transaction as the block. Reorgs delete the rows with the block and reload
   the last-seen rounds, so a round that exists on both forks is recorded again for the new fork (tested).
2. **Detecting (Python).** `oracle status` loads the latest round per feed and evaluates, at the indexer's block time:
   staleness vs heartbeat, deviation vs a market reference, peg deviation (oracle and market), masking, L2 sequencer
   state, invalid answers. It produces flags and a 0-100 health score with a breakdown.
3. **Publishing.** `oracle publish|watch` writes `oracle_status`, `risk_snapshot` metrics and `stream:metric` (metric.v1).
4. **Lab (Solidity).** `OracleGuard` is the set of checks a protocol should run on every read; `NaivePriceConsumer` shows
   the failure; tests prove each guard and mutation-testing proved the tests (removing any check makes one fail).

## Setup
```bash
cd ~/Projects/lendingrisk
tar xzf ~/Downloads/phase3.tar.gz
echo 'include make/phase3.mk' >> Makefile
make migrate                      # applies 0004 (idempotent)
rustup update stable              # if rustc < 1.88
source engine/.venv/bin/activate && pip install -e "engine[dev]"
make phase3-check                 # forge oracle tests + cargo fmt/clippy + ruff + pytest
```
`.env` additions: `EXTRA_FEEDS=0x<sequencer feed>:sequencer,0x<other feed>` (indexer), `FEEDS_CONFIG=config/feeds.yaml`.
`make indexer-test` needs `make up` for its 4 Postgres tests (they skip otherwise).

## 1. Prove it without an RPC key (fake node)
```bash
# terminal A: fake node (40 blocks; WETH/USDC/wstETH feeds, heartbeat 60 s, deviation 50 bps; sequencer feed 0x...fe0f)
python scripts/mock_rpc.py
# terminal B: the indexer, in LIVE mode, recording the sequencer feed too
export RPC_URL=http://127.0.0.1:8545 CHAIN_ID=31337 EXTRA_FEEDS=0x000000000000000000000000000000000000fe0f:sequencer
cargo run -p indexer -- run --start-block 1
# terminal C
export RPC_URL=http://127.0.0.1:8545 CHAIN_ID=31337 FEEDS_CONFIG=config/feeds.mock.yaml
tahadhari oracle status                                   # everything ok, score 100
curl -X POST "localhost:8545/admin/freeze?asset=WETH"     # the ETH/USD feed stops updating
for i in $(seq 18); do curl -s -X POST "localhost:8545/admin/mine?n=1" >/dev/null; sleep 0.6; tahadhari oracle status | grep ETH/USD; done
#   -> ok until +5 blocks, late at +6 (72 s), stale at +8 (96 s), dead at +16 (192 s): flips in the SAME block
curl -X POST "localhost:8545/admin/price?asset=WETH&usd=2400"   # market jumps 20% while the feed is frozen
tahadhari oracle status                                   # ETH/USD: oracle_lag, deviation -1667 bps
curl -X POST "localhost:8545/admin/unfreeze?asset=WETH"; curl -X POST "localhost:8545/admin/mine?n=1"; tahadhari oracle status
curl -X POST "localhost:8545/admin/ref?asset=USDC&usd=0.88"     # a DEX says USDC = 0.88, Chainlink still 1.00
tahadhari oracle status                                   # USDC/USD: market_depeg, masking_depeg, score 35
curl -X POST "localhost:8545/admin/sequencer?status=down"       # every price feed: sequencer_down, score 0
curl -X POST "localhost:8545/admin/sequencer?status=up"         # grace: score capped at 50 until grace_s (90 s) passes
tahadhari oracle publish && tahadhari oracle history --feed "ETH / USD" --hours 1   # heartbeat estimate matches config
tahadhari oracle replay --demo usdc-masked                # synthetic depeg timeline (NOT real data)
```
`POST /admin/price` now moves the MARKET price and mines one block (the feed reacts if the move exceeds its deviation
threshold). Wait a second for the indexer before running engine commands. This replaces the Phase 2 mock behaviour,
and the Phase 2 demo still works with that one-second wait.

## 2. Run it on real Aave
1. Indexer live: `make indexer-run` (oracle rows are recorded from the first live block; backfill does not record them).
   On an L2 add the sequencer uptime feed address to `EXTRA_FEEDS` and to `config/feeds.yaml`.
2. `tahadhari oracle status --no-ref`: lists every feed Aave uses. Feeds missing from `config/feeds.yaml` show the flag
   `unconfigured`: copy heartbeat/deviation from data.chain.link, add them, rerun.
3. Add market references (`refs:`): a CEX ticker for volatile assets; an on-chain Uniswap v3 pool TWAP for stablecoins
   and LSTs (verify the pool address and token order yourself).
4. After a day: `tahadhari oracle history --feed "ETH / USD" --hours 24` checks that your heartbeat matches reality.
5. `tahadhari oracle watch` keeps `oracle_status` and the metric stream fresh.
6. Real replay of a past event: `python scripts/chainlink_history.py 0x<feed> --rounds 1000 --grid 60 --ref market.csv
   --out hist.csv` then `tahadhari oracle replay --csv hist.csv --symbol "USDC / USD"`. You must supply the market
   series (`ts,ref`), e.g. a Dune export of a pool's price: the script cannot invent it, and it only reaches back as far
   as the feed's CURRENT phase.

## Exit-criteria checklist
- [ ] `make contracts-oracle-test` -> 11 tests pass (mutation check: remove a guard in OracleGuard.sol and watch one fail)
- [ ] fake-node demo: staleness flips within one block of crossing 1.5x heartbeat; reorg leaves no dead-fork oracle rows
- [ ] mainnet: `oracle status` shows no `unconfigured` feeds after you complete the config; `history` agrees with your heartbeats
- [ ] a replay of a depeg (synthetic now, real once you supply data) shows `market_depeg`/`masking_depeg` BEFORE the oracle moves
- [ ] `make phase3-check` clean; `git tag v0.3.0`

## What was and was NOT tested
Tested: all detectors, scores (property-based), config, reference sources (incl. an HTTP source against a local
server), replay; Rust recording incl. reorg re-recording, restart, failing feeds, no recording in backfill (7 new tests,
40 total) and the Postgres SQL on real PostgreSQL 16; the whole pipeline on the fake node (staleness transitions,
oracle lag, masking, sequencer down/grace, publish, heartbeat estimate, reorg rollback), 30 oracle_update and 20 metric
messages from a real Redis validated against the JSON schemas; the history downloader and replay on the fake node;
the Solidity lab with 11 tests, mutation-checked, and the Phase 0 vault exercise (9 tests) run for the first time.
**Not tested:** real Chainlink feeds or real Aave oracle adapters (several Aave assets are priced by wrapper contracts:
`getSourceOfAsset` may return an adapter whose `description()` differs from data.chain.link's name, which is why
unknown feeds surface as `unconfigured`); `UniV3TwapSource` against a real pool (only the tick maths is tested);
the default values in `config/feeds.yaml`; the Coinbase endpoint; behaviour at mainnet block rates and load.

## Known gaps
See "Limitations" in docs/methodology/oracle-risk.md: min/max answer bounds, aggregator upgrades, OEV, price-cap adapters.
Also: the persistence flag needs published history (`oracle watch` builds it); `oracle status` alone only sees what
earlier publishes wrote.

## Troubleshooting
| Symptom | Fix |
|---|---|
| `No Chainlink rounds recorded yet` | the indexer must run in LIVE mode (`indexer run`); backfill does not record oracle rows |
| every feed `unconfigured` | `description()` of the real feeds differs from `feeds.yaml`: copy the names printed by `oracle status` |
| `dead` on every feed at start | indexer cursor is old (block time is stale): catch the indexer up, or use `--wall-clock` only on a synced node |
| `reference ... failed` | a reference URL is unreachable; the feed is still evaluated without it |
| `getSourceOfAsset` errors in the indexer log | the Aave oracle on this chain exposes a different ABI: paste the error |
| `unknown feed` in `oracle history` | use the exact description printed by `oracle status` |

## Rust / Python / Solidity concepts to study here
Rust: `async_trait` default methods and a new trait method rippling through impls (`ChainSource`, `Store`, `Emitter`);
why `last_round` lives in the indexer and is reloaded after a rollback (cache invalidation); `I256`. Python: small pure
functions + dataclasses, config-driven behaviour, hypothesis properties on a score. Solidity: `library` with `internal`
functions and custom errors, `vm.warp`, fuzz bounds, `vm.expectRevert(abi.encodeWithSelector(...))`, mutation testing.
Exercises: (1) add `minAnswer`/`maxAnswer` detection (`proxy.aggregator()` then `minAnswer()`); (2) implement a Curve
`price_oracle` reference; (3) record feed rounds by `AnswerUpdated` logs for backfill; (4) write a Foundry invariant
test that a lending pool using `OracleGuard` can never borrow against a stale price.
