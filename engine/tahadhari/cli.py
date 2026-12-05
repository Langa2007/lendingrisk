"""tahadhari CLI:  snapshot | hf | depth | crosscheck | verify | publish | run | status | oracle ... | liquidity ... | concentration | stress-whales"""
from __future__ import annotations

import argparse
import random
import sys
import time

import numpy as np

from . import db
from .book import build_book
from .depth import MODES, depth_curve, exposure_by_asset, format_depth
from .health import exact_account_data
from .priority import PriorityIndex
from .publish import compute_metrics, publish
from .report import format_histogram, format_whales, hf_histogram, whales
from .settings import Settings


def _reader(st: Settings):
    from web3 import Web3

    from .market import ChainReader
    st.require("rpc_url")
    return ChainReader(Web3(Web3.HTTPProvider(st.rpc_url, request_kwargs={"timeout": 60})), st.addresses_provider,
                       st.emode_scan)


def _conn(st: Settings):
    st.require("database_url")
    return db.connect(st.database_url)


def _load_book(conn, st: Settings):
    market = db.load_market(conn, st.protocol, st.chain_id)
    if market is None:
        raise SystemExit("No market snapshot yet. Run:  tahadhari snapshot")
    accounts = db.load_accounts(conn, st.protocol, st.chain_id)
    book = build_book(accounts, market)
    return market, accounts, book


def cmd_status(args, st: Settings) -> int:
    conn = _conn(st)
    cur = db.cursor_block(conn, st.chain_id)
    market = db.load_market(conn, st.protocol, st.chain_id)
    print(f"indexer cursor : {cur[0] if cur else 'none (run the indexer)'}")
    print(f"market snapshot: {market.block_number if market else 'none (run: tahadhari snapshot)'}")
    if cur and market:
        print(f"snapshot is {cur[0] - market.block_number} blocks behind the indexer cursor")
    return 0


def cmd_snapshot(args, st: Settings) -> int:
    conn = _conn(st)
    cur = db.cursor_block(conn, st.chain_id)
    if not cur:
        raise SystemExit("processed_block is empty: run the indexer first.")
    tokens = db.reserve_tokens(conn, st.protocol, st.chain_id)
    if not tokens:
        raise SystemExit("reserve_token is empty: the indexer has not initialised.")
    block = cur[0]
    market = _reader(st).snapshot(block, tokens)
    db.save_market(conn, st.protocol, st.chain_id, market)
    conn.commit()
    print(f"snapshot @ block {block}: {len(market.assets)} assets, {len(market.emodes)} eMode categories")
    for a in sorted(market.assets.values(), key=lambda x: x.symbol):
        print(f"  {a.symbol:<8} price ${a.price / 1e8:>12,.2f}  LTV {a.ltv / 100:>5.1f}%  LT {a.liq_threshold / 100:>5.1f}%  "
              f"bonus {(a.liq_bonus - 10000) / 100:>4.1f}%  eMode {a.emode_category}")
    for c in market.emodes.values():
        print(f"  eMode {c.category} '{c.label}': LT {c.liq_threshold / 100:.1f}%  "
              f"{'bitmap(' + str(len(c.collateral_assets)) + ' assets)' if c.collateral_assets is not None else 'legacy'}")
    return 0


def cmd_hf(args, st: Settings) -> int:
    conn = _conn(st)
    market, accounts, book = _load_book(conn, st)
    hf = book.hf()
    idx = PriorityIndex(hf)
    print(f"block {market.block_number} | {len(accounts)} accounts, {int(book.with_debt().sum())} with debt | "
          f"debt ${book.dsum.sum():,.0f} | collateral ${book.csum.sum():,.0f}")
    print("tiers:", idx.tiers(), "\n")
    print(format_histogram(hf_histogram(book)), "\n")
    print(format_whales(whales(book, args.top, redact=args.redact)))
    return 0


def cmd_depth(args, st: Settings) -> int:
    conn = _conn(st)
    market, _, book = _load_book(conn, st)
    moves = np.arange(0, args.max_move + 1e-9, args.step)
    assets = [args.asset] if args.asset else [s for s, _, _ in exposure_by_asset(book)[:3]]
    for sym in assets:
        print(format_depth(sym, args.mode, depth_curve(book, sym, moves, args.mode, st.close_factor)), "\n")
    return 0


def cmd_crosscheck(args, st: Settings) -> int:
    """Fast vectorised depth curve vs the slow exact-integer recomputation (shock price -> exact HF per account)."""
    from .crosscheck import exact_depth
    conn = _conn(st)
    market, accounts, book = _load_book(conn, st)
    moves = np.arange(0, args.max_move + 1e-9, args.step)
    fast = depth_curve(book, args.asset, moves, "price", st.close_factor)
    asset_addr = book.assets[book.col(args.asset)]
    slow = exact_depth(accounts, market, asset_addr, moves)
    bad = 0
    print(f"{'move':>6} {'fast $':>16} {'exact $':>16} {'accts f/e':>10}  result")
    for f, e in zip(fast, slow):
        ok = abs(f.liquidatable_debt_usd - e.liquidatable_debt_usd) <= 1e-6 * max(1.0, e.liquidatable_debt_usd) \
            and f.accounts == e.accounts
        bad += not ok
        print(f"{f.move * 100:>5.0f}% {f.liquidatable_debt_usd:>16,.2f} {e.liquidatable_debt_usd:>16,.2f} "
              f"{f.accounts:>4}/{e.accounts:<5}  {'ok' if ok else 'MISMATCH'}")
    print("PASS" if not bad else f"FAIL: {bad} points differ (a boundary account can differ by float rounding; investigate)")
    return 1 if bad else 0


def cmd_verify(args, st: Settings) -> int:
    """Golden test: our exact calculation vs Pool.getUserAccountData, at the snapshot block."""
    conn = _conn(st)
    market, accounts, _ = _load_book(conn, st)
    with_debt = [a for a in accounts if any(p.scaled_debt for p in a.positions)]
    random.Random(args.seed).shuffle(with_debt)
    sample = with_debt[: args.sample]
    truth = _reader(st).user_account_data([a.address for a in sample], market.block_number)
    stats = {"exact": 0, "close": 0, "mismatch": 0}
    emode_bad = other_bad = 0
    shown = 0
    for a in sample:
        ours, theirs = exact_account_data(a, market), truth[a.address]
        if (ours.total_collateral_base, ours.total_debt_base, ours.health_factor_wad) == (
                theirs.total_collateral_base, theirs.total_debt_base, theirs.health_factor_wad):
            stats["exact"] += 1
            continue
        rel = abs(ours.hf - theirs.hf) / max(theirs.hf, 1e-12) if np.isfinite(theirs.hf) else 0.0
        if rel < 1e-6:
            stats["close"] += 1
            continue
        stats["mismatch"] += 1
        emode_bad += bool(a.emode)
        other_bad += not a.emode
        if shown < 10:
            shown += 1
            print(f"  MISMATCH {a.address} eMode={a.emode}\n    ours   coll={ours.total_collateral_base} debt={ours.total_debt_base} "
                  f"HF={ours.hf:.6f}\n    chain  coll={theirs.total_collateral_base} debt={theirs.total_debt_base} HF={theirs.hf:.6f}")
    n = len(sample)
    emode_n = sum(1 for a in sample if a.emode)
    print(f"block {market.block_number}: {n} accounts checked ({emode_n} in eMode)")
    print(f"  exact {stats['exact']}   within 1e-6 {stats['close']}   mismatch {stats['mismatch']} "
          f"(eMode {emode_bad}, non-eMode {other_bad})")
    if other_bad:
        print("FAIL: non-eMode mismatches mean positions/prices/indices are wrong or stale (indexer lag? missed events?).")
        return 1
    if emode_bad:
        print("WARN: eMode mismatches: the eMode strategy for your Aave version is not matched yet. "
              "These accounts are UNVERIFIED; paste the output above to me.")
        return 1 if args.strict else 0
    print("PASS")
    return 0


def cmd_publish(args, st: Settings, conn=None) -> int:
    conn = conn or _conn(st)
    market, _, book = _load_book(conn, st)
    metrics = compute_metrics(book, st.close_factor)
    redis_client = None
    if st.redis_url:
        import redis
        redis_client = redis.Redis.from_url(st.redis_url)
    n = publish(st, conn, book, metrics, redis_client)
    hf = book.hf()
    rows = [(a, float(h) if np.isfinite(h) else None, float(book.csum[i]), float(book.wsum[i]), float(book.dsum[i]),
             int(book.emode[i])) for i, (a, h) in enumerate(zip(book.accounts, hf))]
    db.replace_account_health(conn, st.protocol, st.chain_id, market.block_number, rows)
    print(f"published {n} metrics and {len(rows)} account_health rows @ block {market.block_number}"
          f"{' (+ Redis stream:metric)' if redis_client else ''}")
    return 0


def cmd_run(args, st: Settings) -> int:
    """Poll: when the indexer cursor has moved `--every-blocks`, re-snapshot and republish."""
    conn = _conn(st)
    reader = _reader(st)
    last = -10**9
    print(f"watching the indexer cursor; refresh every {args.every_blocks} blocks (Ctrl-C to stop)")
    while True:
        try:
            cur = db.cursor_block(conn, st.chain_id)
            if cur and cur[0] - last >= args.every_blocks:
                tokens = db.reserve_tokens(conn, st.protocol, st.chain_id)
                market = reader.snapshot(cur[0], tokens)
                db.save_market(conn, st.protocol, st.chain_id, market)
                conn.commit()
                cmd_publish(args, st, conn)
                last = cur[0]
        except KeyboardInterrupt:
            return 0
        except Exception as e:  # keep running; the next tick retries
            print(f"refresh failed: {e!r}", file=sys.stderr)
            conn.rollback()
        try:
            time.sleep(args.poll)
        except KeyboardInterrupt:
            return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tahadhari", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="indexer cursor vs market snapshot").set_defaults(fn=cmd_status)
    sub.add_parser("snapshot", help="read parameters, prices and indices from the chain at the indexer cursor"
                   ).set_defaults(fn=cmd_snapshot)
    h = sub.add_parser("hf", help="health factor distribution, tiers, whale watchlist")
    h.add_argument("--top", type=int, default=15)
    h.add_argument("--redact", action="store_true", help="shorten addresses (for anything public)")
    h.set_defaults(fn=cmd_hf)
    d = sub.add_parser("depth", help="liquidation depth curve")
    d.add_argument("--asset", help="symbol or address (default: top 3 by collateral)")
    d.add_argument("--mode", choices=MODES, default="price")
    d.add_argument("--max-move", type=float, default=0.6)
    d.add_argument("--step", type=float, default=0.05)
    d.set_defaults(fn=cmd_depth)
    x = sub.add_parser("crosscheck", help="fast depth curve vs slow exact recomputation (price mode)")
    x.add_argument("--asset", default="WETH")
    x.add_argument("--max-move", type=float, default=0.6)
    x.add_argument("--step", type=float, default=0.05)
    x.set_defaults(fn=cmd_crosscheck)
    v = sub.add_parser("verify", help="golden test against Pool.getUserAccountData")
    v.add_argument("--sample", type=int, default=200)
    v.add_argument("--seed", type=int, default=1)
    v.add_argument("--strict", action="store_true", help="eMode mismatches also fail the run")
    v.set_defaults(fn=cmd_verify)
    sub.add_parser("publish", help="compute metrics; write risk_snapshot, account_health, Redis stream:metric"
                   ).set_defaults(fn=cmd_publish)
    r = sub.add_parser("run", help="keep snapshot + metrics fresh as the indexer advances")
    r.add_argument("--every-blocks", type=int, default=5)
    r.add_argument("--poll", type=float, default=5.0)
    r.set_defaults(fn=cmd_run)
    from .liquidity.cli import add_parser as add_liquidity
    from .oracle.cli import add_parser as add_oracle
    add_oracle(sub)
    add_liquidity(sub)
    args = p.parse_args(argv)
    return int(args.fn(args, Settings.from_env()) or 0)


if __name__ == "__main__":
    sys.exit(main())
