"""`tahadhari liquidity ...`, `tahadhari concentration`, `tahadhari stress-whales`."""
from __future__ import annotations

import json
import sys
import time

import numpy as np

from .. import db
from ..book import build_book
from ..depth import MODES
from ..publish import publish_metrics
from ..settings import Settings
from .concentration import reserve_concentration, stress_decomposition, system_debt_concentration, top_contributors
from .liq_volume import hourly_buckets, volume_features
from .params import diff_params
from .rates import RateParams
from .runs import withdrawal_scenario
from .snapshot import check_rate_model
from .status import ReserveStatus, evaluate_reserve, format_status


def _conn(st: Settings):
    st.require("database_url")
    return db.connect(st.database_url)


def _reader(st: Settings):
    from web3 import Web3

    from ..market import ChainReader
    st.require("rpc_url")
    return ChainReader(Web3(Web3.HTTPProvider(st.rpc_url, request_kwargs={"timeout": 60})), st.addresses_provider, st.emode_scan)


# ---------------------------------------------------------------- snapshot
def take_snapshot(st: Settings, conn, reader=None) -> tuple[int, list, list]:
    cur = db.cursor_block(conn, st.chain_id)
    if not cur:
        raise SystemExit("processed_block is empty: run the indexer first.")
    tokens = db.reserve_tokens(conn, st.protocol, st.chain_id)
    if not tokens:
        raise SystemExit("reserve_token is empty: the indexer has not initialised.")
    rows = (reader or _reader(st)).liquidity_snapshot(cur[0], tokens)
    prev = db.load_liquidity(conn, st.protocol, st.chain_id, before_block=cur[0])
    changes = []
    for r in rows:
        if r.asset in prev:
            changes += diff_params(prev[r.asset], r)
    db.save_liquidity(conn, st.protocol, st.chain_id, rows)
    db.save_param_changes(conn, st.protocol, st.chain_id, cur[2], changes)
    conn.commit()
    return cur[0], rows, changes


def cmd_snapshot(args, st: Settings) -> int:
    conn = _conn(st)
    block, rows, changes = take_snapshot(st, conn)
    print(f"liquidity snapshot @ block {block}: {len(rows)} reserves")
    for c in changes:
        print(f"  PARAM CHANGE {c.symbol}.{c.field}: {c.old} -> {c.new}")
    return 0


# ---------------------------------------------------------------- evaluation shared by status/publish/runs
def _depositors(conn, st: Settings, snaps: dict):
    market = db.load_market(conn, st.protocol, st.chain_id)
    if market is None:
        return None, {}
    accounts = db.load_accounts(conn, st.protocol, st.chain_id)
    totals = {a: (s.tokens(s.total_supply), s.tokens(s.total_debt)) for a, s in snaps.items()}
    return market, accounts and reserve_concentration(accounts, market, totals)


def evaluate_all(st: Settings, conn, hours: float) -> tuple[list[ReserveStatus], dict]:
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    if not snaps:
        raise SystemExit("No liquidity snapshot yet. Run:  tahadhari liquidity snapshot")
    _, conc = _depositors(conn, st, snaps)
    any_snap = next(iter(snaps.values()))
    since = any_snap.ts - int(hours * 3600)
    out = []
    for a, s in sorted(snaps.items(), key=lambda kv: kv[1].symbol):
        series = db.load_liquidity_series(conn, st.protocol, st.chain_id, a, since)
        dep = conc[a][0] if conc and a in conc else None
        out.append(evaluate_reserve(s, series, dep))
    return out, snaps


def cmd_status(args, st: Settings) -> int:
    conn = _conn(st)
    rows, snaps = evaluate_all(st, conn, args.hours)
    if args.json:
        print(json.dumps([r.to_dict() for r in rows], indent=2))
        return 0
    print(f"block {rows[0].block_number} | trend window {args.hours:g} h\n")
    print(format_status(rows))
    print("\nrun score = fragility 0-100 (not a probability). Shares are of the reserve's TRUE total; "
          "see `coverage` for how much of it the indexed accounts explain.")
    return 0


def cmd_verify(args, st: Settings) -> int:
    """Golden check: do the interest-rate parameters we read reproduce the borrow rate the protocol reports?"""
    conn = _conn(st)
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    if not snaps:
        raise SystemExit("No liquidity snapshot yet. Run:  tahadhari liquidity snapshot")
    bad = 0
    print(f"{'reserve':<9} {'model':<7} {'util':>6} {'model APR':>10} {'on-chain APR':>13} {'rel err':>8}  result")
    for s in sorted(snaps.values(), key=lambda x: x.symbol):
        ok, model, chain, rel = check_rate_model(s)
        bad += not ok
        m = f"{model * 100:.3f}%" if model is not None else "-"
        r = f"{rel * 100:.2f}%" if rel is not None else "-"
        print(f"{s.symbol:<9} {s.rate_model:<7} {s.util * 100:>5.1f}% {m:>10} {chain * 100:>12.3f}% {r:>8}  {'ok' if ok else 'MISMATCH'}")
    print("PASS" if not bad else f"FAIL: {bad} reserve(s): the strategy parameters are misread (version/units); "
          "everything derived from them is untrustworthy. Paste this output.")
    return 1 if bad else 0


# ---------------------------------------------------------------- run scenarios
def cmd_runs(args, st: Settings) -> int:
    conn = _conn(st)
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    snap = next((s for s in snaps.values() if s.symbol.lower() == args.asset.lower() or s.asset == args.asset.lower()), None)
    if snap is None:
        raise SystemExit(f"unknown reserve {args.asset!r}; known: {sorted(s.symbol for s in snaps.values())}")
    if snap.params is None:
        raise SystemExit(f"{snap.symbol}: rate parameters unreadable; cannot project rates (see `tahadhari liquidity verify`)")
    supply, debt, cash = snap.tokens(snap.total_supply), snap.tokens(snap.total_debt), snap.tokens(snap.cash)
    scenarios: list[tuple[str, float]] = [(f"{f:.0%} of all deposits leave", f * supply) for f in args.withdraw]
    market, conc = _depositors(conn, st, snaps)
    if conc and snap.asset in conc and conc[snap.asset][0].top1_account:
        d = conc[snap.asset][0]
        scenarios.append((f"largest indexed depositor leaves ({d.top1_share_total:.1%} of supply)", d.top1_amount))
    print(f"{snap.symbol} @ block {snap.block_number}: supply {supply:,.1f}, debt {debt:,.1f}, cash {cash:,.1f}, "
          f"utilization {snap.util:.1%} (kink {snap.params.optimal:.0%}), model '{snap.rate_model}'\n")
    print(f"{'scenario':<52} {'asked':>14} {'paid':>14} {'stuck':>14} {'util after':>10} {'borrow APR':>10}")
    for label, req in scenarios:
        r = withdrawal_scenario(debt, cash, req, snap.params)
        print(f"{label:<52} {req:>14,.1f} {r.withdrawable:>14,.1f} {r.stuck:>14,.1f} {r.util_after:>9.1%} {r.borrow_rate_after:>9.1%}")
    print("\nA withdrawal can only be paid from CASH; 'stuck' depositors cannot exit until borrowers repay. "
          "The rate jump is the protocol's only automatic defence.")
    return 0


# ---------------------------------------------------------------- series
def cmd_series(args, st: Settings) -> int:
    conn = _conn(st)
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    snap = next((s for s in snaps.values() if s.symbol.lower() == args.asset.lower()), None)
    if snap is None:
        raise SystemExit(f"unknown reserve {args.asset!r}")
    series = db.load_liquidity_series(conn, st.protocol, st.chain_id, snap.asset, snap.ts - int(args.hours * 3600))
    print(f"{snap.symbol}: {len(series)} snapshots in the last {args.hours:g} h\n")
    print(f"{'block':>8} {'t+ s':>7} {'util':>7} {'cash':>16} {'borrow APR':>10}")
    t0 = series[0].ts if series else 0
    for r in series[-args.rows:]:
        print(f"{r.block_number:>8} {r.ts - t0:>7} {r.util:>6.2%} {r.tokens(r.cash):>16,.1f} {r.borrow_rate_onchain:>9.2%}")
    from .status import series_features
    f = series_features(series)
    print(f"\ntrend: {f['slope_per_hour']:+.4f} util/hour" if f["slope_per_hour"] is not None else "\ntrend: need >= 4 snapshots")
    if f["runway_hours"] is not None:
        print(f"runway to 99% utilization: {f['runway_hours']:.2f} h at the current trend")
    print(f"EWMA z-score of the last point: {f['z']:+.2f}" if f["z"] is not None else "z-score: n/a",
          "| CUSUM drift alarm:", "YES" if f["cusum"] else "no")
    return 0


# ---------------------------------------------------------------- history: backfill + replay
def cmd_backfill(args, st: Settings) -> int:
    """Snapshot historical blocks (needs an ARCHIVE-capable RPC for old blocks) so a past episode can be replayed."""
    conn = _conn(st)
    tokens = db.reserve_tokens(conn, st.protocol, st.chain_id)
    if not tokens:
        raise SystemExit("reserve_token is empty: the indexer has not initialised.")
    if args.reserve:
        wanted = {r.lower() for r in args.reserve}
        tokens = {a: t for a, t in tokens.items() if t["symbol"].lower() in wanted or a in wanted}
        if not tokens:
            raise SystemExit(f"no reserve matches {args.reserve}")
    reader = _reader(st)
    prev: dict = {}
    n = 0
    for block in range(args.from_block, args.to_block + 1, args.step):
        rows = reader.liquidity_snapshot(block, tokens)
        changes = []
        for r in rows:
            if r.asset in prev:
                changes += diff_params(prev[r.asset], r)
        prev = {r.asset: r for r in rows}
        db.save_liquidity(conn, st.protocol, st.chain_id, rows)
        db.save_param_changes(conn, st.protocol, st.chain_id, rows[0].ts, changes)
        conn.commit()
        n += 1
        if n % 10 == 0:
            print(f"  ... block {block}", file=sys.stderr)
    print(f"backfilled {n} snapshots of {len(tokens)} reserve(s), blocks {args.from_block}..{args.to_block} every {args.step}")
    return 0


def cmd_replay(args, st: Settings) -> int:
    from .replay import episode_start, lead_time, replay_series
    conn = _conn(st)
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    snap = next((s for s in snaps.values() if s.symbol.lower() == args.asset.lower()), None)
    if snap is None:
        raise SystemExit(f"unknown reserve {args.asset!r}")
    series = db.load_liquidity_series(conn, st.protocol, st.chain_id, snap.asset, 0)
    if args.from_block:
        series = [r for r in series if r.block_number >= args.from_block]
    if args.to_block:
        series = [r for r in series if r.block_number <= args.to_block]
    if len(series) < args.window:
        raise SystemExit(f"{len(series)} snapshots, need >= {args.window}: run `tahadhari liquidity backfill` or let `liquidity watch` collect more")
    rows = replay_series(series, args.window)
    t0 = rows[0].ts
    print(f"{snap.symbol}: {len(series)} snapshots, rolling window {args.window}; each row uses ONLY data available at that time\n")
    print(f"{'block':>9} {'t+ s':>8} {'util':>7} {'trend/h':>9} {'runway h':>9} {'z':>6} {'cusum':>5} {'score*':>6}  kink")
    step = max(1, len(rows) // args.rows)
    for r in rows[::step]:
        sl = f"{r.slope_per_hour:+.4f}" if r.slope_per_hour is not None else "-"
        rw = f"{r.runway_hours:.2f}" if r.runway_hours is not None else "-"
        z = f"{r.z:+.1f}" if r.z is not None else "-"
        print(f"{r.block_number:>9} {r.ts - t0:>8} {r.util:>6.1%} {sl:>9} {rw:>9} {z:>6} {'YES' if r.cusum else '-':>5} "
              f"{r.score_partial:>6.0f}  {'above' if r.above_kink else ''}")
    ep = episode_start(series, args.episode_util)
    print("\n* partial score: utilization + runway only (historical depositor concentration is unknown)")
    if ep is None:
        print(f"no episode: utilization never reached {args.episode_util:.0%} in this window")
        return 0
    print(f"\nepisode = first snapshot at or above {args.episode_util:.0%} utilization: block {ep.block_number}")
    lt = lead_time([r for r in rows if r.ts < ep.ts], ep.ts, args.runway_threshold)
    for name, hit in lt.items():
        print(f"  {name:<14} " + (f"first at block {hit['block']}: {hit['lead_seconds'] / 60:.1f} min before the episode"
                                  if hit else "never fired before the episode"))
    return 0


# ---------------------------------------------------------------- publish
def liquidation_features(st: Settings, conn, market, hours: int = 24) -> dict | None:
    """USD liquidation volume per hour from recorded LiquidationCall events (converted at the snapshot's prices)."""
    cur = db.cursor_block(conn, st.chain_id)
    if not cur or market is None:
        return None
    raw = db.load_liquidations(conn, st.protocol, st.chain_id, cur[2] - hours * 3600)
    rows = []
    for ts, asset, amount in raw:
        a = market.assets.get(asset)
        if a:
            rows.append((ts, amount / 10**a.decimals * a.price / 1e8))
    return volume_features(hourly_buckets(rows, cur[2], hours))


def metrics_from(rows: list[ReserveStatus], liq: dict | None, changes: list) -> list[dict]:
    out: list[dict] = []

    def add(metric, value, unit, **params):
        out.append({"metric": metric, "params": params, "value": float(value), "unit": unit})

    for r in rows:
        a = {"asset": r.symbol}
        add("liquidity.utilization", r.util, "ratio", **a)
        if r.kink:
            add("liquidity.utilization_over_kink", max(0.0, r.util - r.kink), "ratio", **a)
        add("liquidity.borrow_apr", r.borrow_apr, "ratio", **a)
        add("liquidity.supply_apr", r.supply_apr, "ratio", **a)
        add("liquidity.withdrawal_capacity", r.withdrawal_capacity, "ratio", **a)
        add("liquidity.run_score", r.run_score, "score", **a)
        add("liquidity.top1_depositor_share", r.top1_depositor_share, "ratio", **a)
        add("liquidity.top5_depositor_share", r.top5_depositor_share, "ratio", **a)
        if r.depositor_coverage is not None:
            add("liquidity.depositor_coverage", r.depositor_coverage, "ratio", **a)
        if r.supply_cap_usage is not None:
            add("liquidity.cap_usage", r.supply_cap_usage, "ratio", cap="supply", **a)
        if r.borrow_cap_usage is not None:
            add("liquidity.cap_usage", r.borrow_cap_usage, "ratio", cap="borrow", **a)
        if r.runway_hours is not None:
            add("liquidity.runway_hours", r.runway_hours, "hours", **a)
        if r.util_z is not None:
            add("liquidity.util_zscore", r.util_z, "z", **a)
        for f in r.flags:
            add("liquidity.flag", 1.0, "bool", flag=f, **a)
    if liq:
        add("liq.volume_usd_last_hour", liq["last_hour_usd"], "usd")
        add("liq.volume_usd_window", liq["total_usd"], "usd")
        if liq["z"] is not None:
            add("liq.volume_zscore", liq["z"], "z")
    for c in changes:
        add("param.change", 1.0, "event", asset=c.symbol, field=c.field, old=c.old, new=c.new)
    return out


def cmd_publish(args, st: Settings) -> int:
    conn = _conn(st)
    cur = db.cursor_block(conn, st.chain_id)
    if not args.no_snapshot:
        take_snapshot(st, conn)
        conn.commit()
    rows, snaps = evaluate_all(st, conn, args.hours)
    market = db.load_market(conn, st.protocol, st.chain_id)
    since = (cur[2] if cur else int(time.time())) - 3600
    changes = []
    for sym, f, old, new in [(c[2], c[3], c[4], c[5]) for c in db.load_param_changes(conn, st.protocol, st.chain_id, since)]:
        changes.append(type("C", (), {"symbol": sym, "field": f, "old": old, "new": new})())
    metrics = metrics_from(rows, liquidation_features(st, conn, market), changes)
    block = rows[0].block_number
    status = [{"asset": r.asset, "symbol": r.symbol, "util": r.util, "run_score": r.run_score, "runway_hours": r.runway_hours,
               "details": {"flags": r.flags, "breakdown": r.breakdown, "top1_depositor_share": r.top1_depositor_share,
                           "coverage": r.depositor_coverage}} for r in rows]
    db.replace_liquidity_status(conn, st.protocol, st.chain_id, block, cur[2] if cur else int(time.time()), status)
    redis_client = None
    if st.redis_url:
        import redis
        redis_client = redis.Redis.from_url(st.redis_url)
    n = publish_metrics(st, conn, block, cur[2] if cur else 0, metrics, redis_client)
    flagged = sum(1 for r in rows if r.flags)
    print(f"published {n} liquidity metrics for {len(rows)} reserves ({flagged} with flags) @ block {block}")
    return 0


def cmd_watch(args, st: Settings) -> int:
    print(f"snapshot + publish every {args.interval}s (Ctrl-C to stop)")
    while True:
        try:
            cmd_publish(args, st)
        except KeyboardInterrupt:
            return 0
        except SystemExit as e:
            print(f"skipped: {e}", file=sys.stderr)
        except Exception as e:  # noqa: BLE001 keep watching; the next tick retries
            print(f"tick failed: {e!r}", file=sys.stderr)
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


def cmd_params(args, st: Settings) -> int:
    conn = _conn(st)
    cur = db.cursor_block(conn, st.chain_id)
    rows = db.load_param_changes(conn, st.protocol, st.chain_id, (cur[2] if cur else int(time.time())) - int(args.hours * 3600))
    if not rows:
        print(f"no parameter changes in the last {args.hours:g} h")
    for block, _, sym, field, old, new in rows:
        print(f"block {block:>9}  {sym}.{field}: {old} -> {new}")
    return 0


# ---------------------------------------------------------------- concentration + whale stress
def cmd_concentration(args, st: Settings) -> int:
    conn = _conn(st)
    snaps = db.load_liquidity(conn, st.protocol, st.chain_id)
    market = db.load_market(conn, st.protocol, st.chain_id)
    if market is None:
        raise SystemExit("No market snapshot yet. Run:  tahadhari snapshot")
    accounts = db.load_accounts(conn, st.protocol, st.chain_id)
    totals = {a: (s.tokens(s.total_supply), s.tokens(s.total_debt)) for a, s in snaps.items()}
    conc = reserve_concentration(accounts, market, totals)
    short = (lambda a: a[:6] + "…" + a[-4:]) if args.redact else (lambda a: a)
    print("Shares are of the reserve's TRUE chain total: top-1 is exact for that account; top-5 and HHI are LOWER BOUNDS "
          "(un-indexed accounts can only raise them).\n")
    print(f"{'reserve':<9} {'side':<9} {'holders':>7} {'coverage':>9} {'top-1 share':>11} {'top-5':>7} {'HHI >=':>8}  top-1 account")
    for a, (sup, debt) in sorted(conc.items(), key=lambda kv: market.assets[kv[0]].symbol):
        for side, c in (("deposit", sup), ("borrow", debt)):
            if c.holders:
                print(f"{market.assets[a].symbol:<9} {side:<9} {c.holders:>7} {c.coverage:>8.1%} {c.top1_share_total:>10.2%} "
                      f"{c.top5_share_total:>6.1%} {c.hhi_lower_bound:>8.4f}  {short(c.top1_account)}")
    book = build_book(accounts, market)
    total_debt_usd = sum(s.tokens(s.total_debt) * market.assets[a].price / 1e8 for a, s in snaps.items() if a in market.assets) or None
    sc = system_debt_concentration(book, total_debt_usd)
    print(f"\nSystem debt (USD): {sc.holders} indexed borrowers explain {sc.coverage:.1%} of the chain total; "
          f"top-1 {sc.top1_share_total:.2%}, top-5 >= {sc.top5_share_total:.2%}, HHI >= {sc.hhi_lower_bound:.4f}")
    return 0


def cmd_stress_whales(args, st: Settings) -> int:
    conn = _conn(st)
    market = db.load_market(conn, st.protocol, st.chain_id)
    if market is None:
        raise SystemExit("No market snapshot yet. Run:  tahadhari snapshot")
    book = build_book(db.load_accounts(conn, st.protocol, st.chain_id), market)
    dec = stress_decomposition(book, args.asset, args.move, args.mode, st.close_factor)
    out = top_contributors(dec, args.metric, args.top, args.redact)
    label = {"shortfall_usd": "stress bad debt (lower bound)", "liquidatable_usd": "liquidatable debt",
             "repayable_usd": "repayable debt"}[args.metric]
    print(f"Scenario: {args.asset} {args.mode} move of {args.move:.0%} | total {label}: ${out['total_usd']:,.0f} "
          f"from {out['contributors']} accounts")
    if out["rows"]:
        print(f"==> the top-1 account accounts for {out['top1_share']:.1%} of {label}; top-5 for {out['top5_share']:.1%}; "
              f"HHI {out['hhi']:.3f}\n")
        print(f"{'#':>3} {'account':<44} {'USD':>14} {'share':>7} {'cumulative':>10}")
        for r in out["rows"]:
            print(f"{r['rank']:>3} {r['account']:<44} {r['usd']:>14,.0f} {r['share']:>6.1%} {r['cumulative_share']:>9.1%}")
    else:
        print("no account contributes in this scenario")
    print("\n(Shortfall = collateral value below debt at the shocked prices, zero slippage and no liquidation bonus: a LOWER "
          "bound. Phase 5 models the real thing.)")
    return 0


def add_parser(sub) -> None:
    liq = sub.add_parser("liquidity", help="utilization, rate model, run scenarios, trend and runway, parameter changes")
    ls = liq.add_subparsers(dest="lcmd", required=True)
    ls.add_parser("snapshot", help="read every reserve's liquidity state at the indexer cursor").set_defaults(fn=cmd_snapshot)
    s = ls.add_parser("status", help="utilization, caps, runway, whale deposit share, run score")
    s.add_argument("--hours", type=float, default=6.0, help="trend window")
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    ls.add_parser("verify", help="golden check of the interest-rate parameters").set_defaults(fn=cmd_verify)
    r = ls.add_parser("runs", help="withdrawal / run scenarios for one reserve")
    r.add_argument("--asset", required=True)
    r.add_argument("--withdraw", type=float, nargs="*", default=[0.1, 0.3, 0.5], help="fractions of total deposits")
    r.set_defaults(fn=cmd_runs)
    se = ls.add_parser("series", help="utilization history with trend, EWMA z-score and CUSUM")
    se.add_argument("--asset", required=True)
    se.add_argument("--hours", type=float, default=6.0)
    se.add_argument("--rows", type=int, default=15)
    se.set_defaults(fn=cmd_series)
    p = ls.add_parser("publish", help="snapshot, evaluate and publish metrics + liquidity_status")
    p.add_argument("--hours", type=float, default=6.0)
    p.add_argument("--no-snapshot", action="store_true")
    p.set_defaults(fn=cmd_publish)
    w = ls.add_parser("watch", help="publish repeatedly")
    w.add_argument("--hours", type=float, default=6.0)
    w.add_argument("--no-snapshot", action="store_true")
    w.add_argument("--interval", type=float, default=15.0)
    w.set_defaults(fn=cmd_watch)
    bf = ls.add_parser("backfill", help="snapshot a historical block range (archive RPC) to replay a past episode")
    bf.add_argument("--from-block", type=int, required=True)
    bf.add_argument("--to-block", type=int, required=True)
    bf.add_argument("--step", type=int, default=300, help="blocks between snapshots (300 = about 1 hour)")
    bf.add_argument("--reserve", nargs="*", help="limit to these symbols (default: all)")
    bf.set_defaults(fn=cmd_backfill)
    rp = ls.add_parser("replay", help="did the warning signals rise BEFORE a high-utilization episode? (no look-ahead)")
    rp.add_argument("--asset", required=True)
    rp.add_argument("--window", type=int, default=8)
    rp.add_argument("--from-block", type=int, default=0)
    rp.add_argument("--to-block", type=int, default=0)
    rp.add_argument("--episode-util", type=float, default=0.99)
    rp.add_argument("--runway-threshold", type=float, default=24.0, help="hours")
    rp.add_argument("--rows", type=int, default=16)
    rp.set_defaults(fn=cmd_replay)
    pc = ls.add_parser("params", help="recent parameter changes (governance / guardians)")
    pc.add_argument("--hours", type=float, default=24.0)
    pc.set_defaults(fn=cmd_params)

    c = sub.add_parser("concentration", help="depositor / borrower concentration per reserve")
    c.add_argument("--redact", action="store_true")
    c.set_defaults(fn=cmd_concentration)
    sw = sub.add_parser("stress-whales", help="which accounts cause the damage in a price-shock scenario")
    sw.add_argument("--asset", default="WETH")
    sw.add_argument("--move", type=float, default=0.5)
    sw.add_argument("--mode", choices=MODES, default="price")
    sw.add_argument("--metric", choices=["shortfall_usd", "liquidatable_usd", "repayable_usd"], default="shortfall_usd")
    sw.add_argument("--top", type=int, default=10)
    sw.add_argument("--redact", action="store_true")
    sw.set_defaults(fn=cmd_stress_whales)


__all__ = ["add_parser", "take_snapshot", "RateParams", "np"]
