"""`tahadhari oracle ...` commands."""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from .. import db
from ..publish import publish_metrics
from ..settings import Settings
from .config import OracleConfig, build_refs, load_config, normalize_symbol
from .deviation import persistent_breach
from .monitor import FeedStatus, evaluate_all, format_status
from .reference import median_reference
from .replay import first_time, format_timeline, load_csv, replay, synthetic_usdc_depeg, transitions
from .staleness import estimate_heartbeat, gap_stats

STATE_CODE = {"ok": 0, "late": 1, "grace": 1, "stale": 2, "dead": 3, "down": 3, "warn": 1, "depeg": 3}


def find_config(explicit: str | None) -> Path:
    cands = [explicit, os.environ.get("FEEDS_CONFIG")]
    for c in cands:
        if c:
            return Path(c)
    here = Path.cwd().resolve()
    for p in [here, *here.parents]:
        if (p / "config" / "feeds.yaml").exists():
            return p / "config" / "feeds.yaml"
    raise SystemExit("config/feeds.yaml not found: pass --config or set FEEDS_CONFIG")


def _w3(st: Settings):
    from web3 import Web3
    return Web3(Web3.HTTPProvider(st.rpc_url, request_kwargs={"timeout": 30})) if st.rpc_url else None


def fetch_refs(cfg: OracleConfig, snaps, st: Settings, use_refs: bool) -> dict[str, float | None]:
    """Median market reference per feed symbol (and per ratio name). Failures are reported, never fatal."""
    if not use_refs:
        return {}
    w3 = _w3(st)
    out: dict[str, float | None] = {}
    targets = [(normalize_symbol(s.symbol), s.refs) for s in cfg.feeds if s.refs] + \
              [(normalize_symbol(r.name), r.refs) for r in cfg.ratios if r.refs]
    for sym, specs in targets:
        prices = []
        try:
            sources = build_refs(specs, w3)
        except ValueError as e:
            print(f"warning: {sym}: {e}", file=sys.stderr)
            continue
        for src in sources:
            try:
                prices.append(src.fetch())
            except Exception as e:  # a dead reference must not kill monitoring
                print(f"warning: reference {src.name} for {sym} failed: {e}", file=sys.stderr)
        out[sym] = median_reference(prices)
    return out


def _context(st: Settings, args):
    st.require("database_url")
    conn = db.connect(st.database_url)
    cur = db.cursor_block(conn, st.chain_id)
    if not cur:
        raise SystemExit("processed_block is empty: run the indexer first.")
    snaps = db.load_feed_snapshots(conn, st.protocol, st.chain_id)
    if not snaps:
        raise SystemExit("No Chainlink rounds recorded yet. The indexer records them in LIVE mode (`indexer run`), "
                         "after at least one block has been processed live.")
    cfg = load_config(find_config(args.config))
    now = int(time.time()) if getattr(args, "wall_clock", False) else cur[2]
    return conn, cur, snaps, cfg, now


def _persistent_flags(conn, st: Settings, cfg: OracleConfig, statuses: list[FeedStatus], now: int) -> None:
    for s in statuses:
        if s.deviation_bps is None:
            continue
        spec = cfg.spec_for(s.symbol, s.feed)
        hist = db.deviation_history(conn, st.protocol, st.chain_id, s.symbol, now - cfg.persistence_s - 60)
        hist.append((now, s.deviation_bps))
        if persistent_breach(hist, spec.deviation_bps * cfg.deviation.lag_factor, cfg.persistence_s, now):
            s.flags.append("persistent_lag")


def evaluate(st: Settings, args) -> tuple:
    conn, cur, snaps, cfg, now = _context(st, args)
    refs = fetch_refs(cfg, snaps, st, not args.no_ref)
    statuses = evaluate_all(cfg, snaps, now, refs)
    _persistent_flags(conn, st, cfg, statuses, now)
    return conn, cur, cfg, now, statuses


def cmd_status(args, st: Settings) -> int:
    _, cur, _, now, statuses = evaluate(st, args)
    if args.json:
        print(json.dumps([s.to_dict() for s in statuses], indent=2))
    else:
        print(f"block {cur[0]} | evaluated at t={now} ({'wall clock' if args.wall_clock else 'block time'})\n")
        print(format_status(statuses))
        bad = [s for s in statuses if s.flags]
        print(f"\n{len(statuses)} feeds, {len(bad)} with flags")
    return 0


def metrics_from(statuses: list[FeedStatus]) -> list[dict]:
    out = []

    def add(metric, value, unit, **params):
        out.append({"metric": metric, "params": params, "value": float(value), "unit": unit})

    for s in statuses:
        add("oracle.health_score", s.health, "score", feed=s.symbol)
        add("oracle.state_code", STATE_CODE.get(s.state, 3), "code", feed=s.symbol, state=s.state)
        if s.age_s is not None:
            add("oracle.age_seconds", s.age_s, "seconds", feed=s.symbol)
        if s.staleness_ratio is not None:
            add("oracle.staleness_ratio", s.staleness_ratio, "ratio", feed=s.symbol)
        if s.deviation_bps is not None:
            add("oracle.deviation_bps", s.deviation_bps, "bps", feed=s.symbol)
        if s.peg_dev_bps is not None:
            add("oracle.peg_deviation_bps", s.peg_dev_bps, "bps", feed=s.symbol)
        if s.kind == "sequencer":
            add("oracle.sequencer_up", 1.0 if s.state == "ok" else 0.0, "bool", feed=s.symbol)
        for f in s.flags:
            add("oracle.flag", 1.0, "bool", feed=s.symbol, flag=f)
    return out


def cmd_publish(args, st: Settings, ctx=None) -> int:
    conn, cur, cfg, now, statuses = ctx or evaluate(st, args)
    db.replace_oracle_status(conn, st.protocol, st.chain_id, cur[0], now, statuses)
    redis_client = None
    if st.redis_url:
        import redis
        redis_client = redis.Redis.from_url(st.redis_url)
    n = publish_metrics(st, conn, cur[0], now, metrics_from(statuses), redis_client)
    flagged = sum(1 for s in statuses if s.flags)
    print(f"published {n} oracle metrics for {len(statuses)} feeds ({flagged} flagged) @ block {cur[0]}")
    return 0


def cmd_watch(args, st: Settings) -> int:
    print(f"publishing oracle status every {args.interval}s (Ctrl-C to stop)")
    while True:
        try:
            cmd_publish(args, st)
        except KeyboardInterrupt:
            return 0
        except SystemExit as e:
            print(f"skipped: {e}", file=sys.stderr)
        except Exception as e:  # keep watching; the next tick retries
            print(f"tick failed: {e!r}", file=sys.stderr)
        try:
            time.sleep(args.interval)
        except KeyboardInterrupt:
            return 0


def cmd_history(args, st: Settings) -> int:
    conn, cur, snaps, cfg, now = _context(st, args)
    sym = normalize_symbol(args.feed)
    snap = next((s for s in snaps if s.symbol == sym), None)
    if snap is None:
        raise SystemExit(f"unknown feed {args.feed!r}; recorded feeds: {sorted(s.symbol for s in snaps)}")
    rows = db.load_feed_history(conn, st.chain_id, snap.feed, now - int(args.hours * 3600))
    ups = [(t, a / 10**snap.decimals) for t, a in rows]
    spec = cfg.spec_for(sym, snap.feed)
    print(f"{sym}: {len(ups)} updates in the last {args.hours:g}h (feed {snap.feed})")
    gs = gap_stats(ups)
    print(f"  gaps: median {gs['median_gap_s']:.0f}s, max {gs['max_gap_s']:.0f}s | configured heartbeat {spec.heartbeat_s}s")
    est = estimate_heartbeat(ups, spec.deviation_bps)
    if est is None:
        print("  heartbeat estimate: not enough heartbeat-triggered updates in this window (try --hours with a longer span)")
    else:
        off = abs(est - spec.heartbeat_s) / spec.heartbeat_s
        print(f"  heartbeat estimate from history: {est:.0f}s  ->  {'matches config' if off <= 0.25 else 'DIFFERS from config by %.0f%%: check data.chain.link' % (off * 100)}")
    for t, p in ups[-8:]:
        print(f"  t={t} ({now - t:>7}s ago)  price {p:,.6f}")
    return 0


def cmd_replay(args, st: Settings) -> int:
    cfg = load_config(find_config(args.config))
    sym = normalize_symbol(args.symbol)
    spec = cfg.spec_for(sym)
    if args.csv:
        samples = load_csv(args.csv)
        label = args.csv
    else:
        samples = synthetic_usdc_depeg(oracle_follows=args.demo == "usdc-follows")
        label = f"SYNTHETIC scenario '{args.demo}' (illustrative, NOT real market data)"
    rows = replay(cfg, spec, samples, args.decimals)
    t0 = rows[0].ts
    print(f"replay of {sym} from {label}: {len(rows)} samples, heartbeat {spec.heartbeat_s}s, "
          f"deviation {spec.deviation_bps:g} bps, peg {spec.peg}\n")
    print(format_timeline(transitions(rows), t0))
    print("\nfirst detection:")
    for flag in ("market_peg_warn", "masking_depeg", "market_depeg", "oracle_lag", "peg_warn", "depeg", "stale", "dead"):
        t = first_time(rows, flag)
        if t is not None:
            print(f"  {flag:<16} at t+{(t - t0) // 60:>4} min")
    return 0


def add_parser(sub) -> None:
    o = sub.add_parser("oracle", help="oracle monitor: staleness, deviation vs market, depeg, sequencer")
    osub = o.add_subparsers(dest="ocmd", required=True)

    def common(p, refs=True):
        p.add_argument("--config", help="feeds YAML (default: FEEDS_CONFIG or config/feeds.yaml)")
        p.add_argument("--wall-clock", action="store_true", help="use the current time instead of the indexer's block time")
        if refs:
            p.add_argument("--no-ref", action="store_true", help="skip market reference prices")

    s = osub.add_parser("status", help="evaluate every feed now")
    common(s)
    s.add_argument("--json", action="store_true")
    s.set_defaults(fn=cmd_status)
    p = osub.add_parser("publish", help="evaluate and publish metrics + oracle_status")
    common(p)
    p.set_defaults(fn=cmd_publish)
    w = osub.add_parser("watch", help="publish repeatedly")
    common(w)
    w.add_argument("--interval", type=float, default=15.0)
    w.set_defaults(fn=cmd_watch)
    h = osub.add_parser("history", help="update history, regularity, heartbeat estimate")
    common(h, refs=False)
    h.add_argument("--feed", required=True)
    h.add_argument("--hours", type=float, default=24.0)
    h.set_defaults(fn=cmd_history)
    r = osub.add_parser("replay", help="replay a price history through the detectors")
    r.add_argument("--config")
    r.add_argument("--symbol", default="USDC/USD")
    r.add_argument("--csv", help="ts,oracle[,ref[,updated_at]]")
    r.add_argument("--demo", choices=["usdc-masked", "usdc-follows"], default="usdc-masked")
    r.add_argument("--decimals", type=int, default=8)
    r.set_defaults(fn=cmd_replay)
