"""PostgreSQL access (psycopg 3)."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

import psycopg

from .models import Account, AssetParams, EModeCategory, Market, PositionRow


def connect(dsn: str) -> psycopg.Connection:
    return psycopg.connect(dsn)


def cursor_block(conn, chain_id: int) -> tuple[int, str, int] | None:
    """The indexer's cursor: (block_number, block_hash, unix_ts), or None if nothing is indexed yet."""
    row = conn.execute(
        "SELECT block_number, block_hash, extract(epoch from ts)::bigint FROM processed_block "
        "WHERE chain_id=%s ORDER BY block_number DESC LIMIT 1", (chain_id,)).fetchone()
    return (int(row[0]), row[1], int(row[2])) if row else None


def reserve_tokens(conn, protocol: str, chain_id: int) -> dict[str, dict]:
    rows = conn.execute("SELECT asset, atoken, symbol, decimals FROM reserve_token WHERE protocol=%s AND chain_id=%s",
                        (protocol, chain_id)).fetchall()
    return {a: {"atoken": t, "symbol": s, "decimals": d} for a, t, s, d in rows}


def save_market(conn, protocol: str, chain_id: int, market: Market) -> None:
    with conn.transaction():
        conn.execute("DELETE FROM market_snapshot WHERE protocol=%s AND chain_id=%s AND block_number=%s",
                     (protocol, chain_id, market.block_number))
        conn.execute("DELETE FROM emode_category_snapshot WHERE protocol=%s AND chain_id=%s AND block_number=%s",
                     (protocol, chain_id, market.block_number))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO market_snapshot (protocol, chain_id, block_number, ts, asset, symbol, decimals, ltv, "
                "liq_threshold, liq_bonus, price_usd8, norm_income, norm_debt, emode_category, active, frozen) "
                "VALUES (%s,%s,%s,to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(protocol, chain_id, market.block_number, market.ts, a.asset, a.symbol, a.decimals, a.ltv,
                  a.liq_threshold, a.liq_bonus, a.price, a.norm_income, a.norm_debt, a.emode_category, a.active,
                  a.frozen) for a in market.assets.values()])
            cur.executemany(
                "INSERT INTO emode_category_snapshot (protocol, chain_id, block_number, category, ltv, liq_threshold, "
                "liq_bonus, label, price_usd8, collateral_assets) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                [(protocol, chain_id, market.block_number, c.category, c.ltv, c.liq_threshold, c.liq_bonus, c.label,
                  c.price, sorted(c.collateral_assets) if c.collateral_assets is not None else None)
                 for c in market.emodes.values()])


def load_market(conn, protocol: str, chain_id: int, block: int | None = None) -> Market | None:
    """Latest snapshot (or the one at `block`)."""
    if block is None:
        row = conn.execute("SELECT max(block_number) FROM market_snapshot WHERE protocol=%s AND chain_id=%s",
                           (protocol, chain_id)).fetchone()
        block = row[0]
        if block is None:
            return None
    rows = conn.execute(
        "SELECT asset, symbol, decimals, ltv, liq_threshold, liq_bonus, price_usd8::text, norm_income::text, "
        "norm_debt::text, emode_category, active, frozen, extract(epoch from ts)::bigint FROM market_snapshot "
        "WHERE protocol=%s AND chain_id=%s AND block_number=%s", (protocol, chain_id, block)).fetchall()
    if not rows:
        return None
    assets = {r[0]: AssetParams(r[0], r[1], r[2], r[3], r[4], r[5], int(r[6]), int(r[7]), int(r[8]), r[9], r[10], r[11])
              for r in rows}
    emodes = {}
    for c in conn.execute(
            "SELECT category, ltv, liq_threshold, liq_bonus, label, price_usd8::text, collateral_assets "
            "FROM emode_category_snapshot WHERE protocol=%s AND chain_id=%s AND block_number=%s",
            (protocol, chain_id, block)).fetchall():
        emodes[c[0]] = EModeCategory(c[0], c[1], c[2], c[3], c[4], int(c[5]) if c[5] is not None else None,
                                     frozenset(c[6]) if c[6] is not None else None)
    return Market(block, int(rows[0][12]), assets, emodes)


def load_accounts(conn, protocol: str, chain_id: int) -> list[Account]:
    """Every account with a non-zero position, plus its eMode category (latest indexed state)."""
    emode = dict(conn.execute("SELECT account, category FROM account_emode WHERE protocol=%s AND chain_id=%s",
                              (protocol, chain_id)).fetchall())
    by_acct: dict[str, list[PositionRow]] = defaultdict(list)
    with conn.cursor(name="positions") as cur:   # server-side cursor: constant memory on big tables
        cur.execute("SELECT account, asset, scaled_supply::text, scaled_debt::text, collateral_enabled FROM position "
                    "WHERE protocol=%s AND chain_id=%s AND (scaled_supply > 0 OR scaled_debt > 0)", (protocol, chain_id))
        for account, asset, s, d, c in cur:
            by_acct[account].append(PositionRow(asset, int(s), int(d), c))
    return [Account(a, int(emode.get(a, 0)), ps) for a, ps in by_acct.items()]


def replace_account_health(conn, protocol: str, chain_id: int, block: int, rows: list[tuple]) -> None:
    """rows: (account, health_factor|None, collateral_usd, weighted_collateral_usd, debt_usd, emode)."""
    with conn.transaction():
        conn.execute("DELETE FROM account_health WHERE protocol=%s AND chain_id=%s", (protocol, chain_id))
        with conn.cursor() as cur, cur.copy(
                "COPY account_health (protocol, chain_id, account, block_number, health_factor, collateral_usd, "
                "weighted_collateral_usd, debt_usd, emode) FROM STDIN") as cp:
            for acct, hf, c, w, d, e in rows:
                cp.write_row((protocol, chain_id, acct, block, hf, c, w, d, e))


def write_risk_snapshots(conn, rows: list[tuple]) -> None:
    """rows: (ts_unix, protocol, chain_id, metric, params_json_str, value, block_number)."""
    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO risk_snapshot (ts, protocol, chain_id, metric, params, value, block_number) "
            "VALUES (to_timestamp(%s), %s, %s, %s, %s::jsonb, %s, %s)", rows)
    conn.commit()


def load_feed_snapshots(conn, protocol: str, chain_id: int) -> list:
    """Latest recorded round of every watched feed."""
    from .oracle.monitor import FeedSnapshot
    rows = conn.execute(
        "SELECT DISTINCT ON (u.feed) u.feed, f.description, f.kind, f.decimals, u.round_id::text, u.answer::text, "
        "extract(epoch from coalesce(u.started_at, u.updated_at))::bigint, extract(epoch from u.updated_at)::bigint, f.asset "
        "FROM oracle_update u JOIN oracle_feed f ON f.protocol=%s AND f.chain_id=u.chain_id AND f.feed=u.feed "
        "WHERE u.chain_id=%s ORDER BY u.feed, u.block_number DESC, u.round_id DESC", (protocol, chain_id)).fetchall()
    return [FeedSnapshot(r[0], r[1], r[2], r[3], int(r[4]), int(r[5]), int(r[6]), int(r[7]), r[8]) for r in rows]


def load_feed_history(conn, chain_id: int, feed: str, since_ts: int) -> list[tuple[int, int]]:
    """[(updated_at_unix, raw_answer)] oldest first, for one feed."""
    rows = conn.execute(
        "SELECT extract(epoch from updated_at)::bigint, answer::text FROM oracle_update "
        "WHERE chain_id=%s AND feed=%s AND updated_at >= to_timestamp(%s) ORDER BY block_number, round_id",
        (chain_id, feed, since_ts)).fetchall()
    return [(int(t), int(a)) for t, a in rows]


def deviation_history(conn, protocol: str, chain_id: int, symbol: str, since_ts: int) -> list[tuple[int, float]]:
    """Past published deviation samples for a feed (from risk_snapshot), used to detect PERSISTENT deviation."""
    rows = conn.execute(
        "SELECT extract(epoch from ts)::bigint, value FROM risk_snapshot WHERE protocol=%s AND chain_id=%s "
        "AND metric='oracle.deviation_bps' AND params->>'feed'=%s AND ts >= to_timestamp(%s) ORDER BY ts",
        (protocol, chain_id, symbol, since_ts)).fetchall()
    return [(int(t), float(v)) for t, v in rows]


def replace_oracle_status(conn, protocol: str, chain_id: int, block: int, now_ts: int, rows: list) -> None:
    import json
    with conn.transaction():
        conn.execute("DELETE FROM oracle_status WHERE protocol=%s AND chain_id=%s", (protocol, chain_id))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO oracle_status (protocol, chain_id, feed, block_number, evaluated_at, symbol, state, age_seconds, "
                "staleness_ratio, deviation_bps, health_score, details) "
                "VALUES (%s,%s,%s,%s,to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s::jsonb)",
                [(protocol, chain_id, r.feed, block, now_ts, r.symbol, r.state, r.age_s, r.staleness_ratio,
                  r.deviation_bps, r.health, json.dumps({"flags": r.flags, "breakdown": r.breakdown, "price": r.price,
                                                         "ref_price": r.ref_price, "peg_dev_bps": r.peg_dev_bps,
                                                         "market_peg_dev_bps": r.market_peg_dev_bps}))
                 for r in rows])


def _rl_from_row(r):
    from .liquidity.rates import RateParams
    from .liquidity.snapshot import ReserveLiquidity
    params = None
    if r[13] is not None and r[14] is not None and r[15] is not None and r[16] is not None:
        params = RateParams(float(r[13]), float(r[14]), float(r[15]), float(r[16]), float(r[17] or 0.0))
    return ReserveLiquidity(
        asset=r[0], symbol=r[1], decimals=r[2], block_number=r[3], ts=int(r[4]), total_supply=int(r[5]), total_debt=int(r[6]),
        cash=int(r[7]), supply_cap=int(r[8]), borrow_cap=int(r[9]), borrow_rate_onchain=float(r[10]),
        supply_rate_onchain=float(r[11]), params=params, rate_model=r[12], ltv=r[18], liq_threshold=r[19], liq_bonus=r[20],
        is_active=r[21], is_frozen=r[22], is_paused=r[23])


_RL_COLS = ("asset, symbol, decimals, block_number, extract(epoch from ts)::bigint, total_supply::text, total_debt::text, "
            "cash::text, supply_cap::text, borrow_cap::text, borrow_rate, supply_rate, rate_model, optimal_usage, base_rate, "
            "slope1, slope2, reserve_factor, ltv, liq_threshold, liq_bonus, is_active, is_frozen, is_paused")


def save_liquidity(conn, protocol: str, chain_id: int, rows: list) -> None:
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO liquidity_snapshot (protocol, chain_id, block_number, ts, asset, symbol, decimals, total_supply, "
            "total_debt, cash, utilization, borrow_rate, supply_rate, supply_cap, borrow_cap, optimal_usage, base_rate, slope1, "
            "slope2, reserve_factor, rate_model, ltv, liq_threshold, liq_bonus, is_active, is_frozen, is_paused) "
            "VALUES (%s,%s,%s,to_timestamp(%s),%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) "
            "ON CONFLICT (protocol, chain_id, asset, block_number) DO UPDATE SET total_supply=EXCLUDED.total_supply, "
            "total_debt=EXCLUDED.total_debt, cash=EXCLUDED.cash, utilization=EXCLUDED.utilization, borrow_rate=EXCLUDED.borrow_rate, "
            "supply_rate=EXCLUDED.supply_rate",
            [(protocol, chain_id, r.block_number, r.ts, r.asset, r.symbol, r.decimals, r.total_supply, r.total_debt, r.cash,
              r.util, r.borrow_rate_onchain, r.supply_rate_onchain, r.supply_cap, r.borrow_cap,
              r.params.optimal if r.params else None, r.params.base if r.params else None,
              r.params.slope1 if r.params else None, r.params.slope2 if r.params else None,
              r.params.reserve_factor if r.params else None, r.rate_model, r.ltv, r.liq_threshold, r.liq_bonus,
              r.is_active, r.is_frozen, r.is_paused) for r in rows])


def load_liquidity(conn, protocol: str, chain_id: int, before_block: int | None = None) -> dict:
    """The newest snapshot (or the newest strictly before `before_block`) per reserve."""
    where, args = "protocol=%s AND chain_id=%s", [protocol, chain_id]
    if before_block is not None:
        where += " AND block_number < %s"
        args.append(before_block)
    row = conn.execute(f"SELECT max(block_number) FROM liquidity_snapshot WHERE {where}", args).fetchone()
    if row[0] is None:
        return {}
    rows = conn.execute(f"SELECT {_RL_COLS} FROM liquidity_snapshot WHERE protocol=%s AND chain_id=%s AND block_number=%s",
                        (protocol, chain_id, row[0])).fetchall()
    return {r[0]: _rl_from_row(r) for r in rows}


def load_liquidity_series(conn, protocol: str, chain_id: int, asset: str, since_ts: int) -> list:
    rows = conn.execute(f"SELECT {_RL_COLS} FROM liquidity_snapshot WHERE protocol=%s AND chain_id=%s AND asset=%s "
                        "AND ts >= to_timestamp(%s) ORDER BY block_number", (protocol, chain_id, asset, since_ts)).fetchall()
    return [_rl_from_row(r) for r in rows]


def save_param_changes(conn, protocol: str, chain_id: int, ts: int, changes: list) -> None:
    if not changes:
        return
    with conn.transaction(), conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO param_change (protocol, chain_id, block_number, ts, asset, symbol, field, old_value, new_value) "
            "VALUES (%s,%s,%s,to_timestamp(%s),%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING",
            [(protocol, chain_id, c.block_number, ts, c.asset, c.symbol, c.field, c.old, c.new) for c in changes])


def load_param_changes(conn, protocol: str, chain_id: int, since_ts: int) -> list[tuple]:
    return conn.execute(
        "SELECT block_number, extract(epoch from ts)::bigint, symbol, field, old_value, new_value FROM param_change "
        "WHERE protocol=%s AND chain_id=%s AND ts >= to_timestamp(%s) ORDER BY block_number, field",
        (protocol, chain_id, since_ts)).fetchall()


def load_liquidations(conn, protocol: str, chain_id: int, since_ts: int) -> list[tuple[int, str, int]]:
    """[(unix_ts, debt_asset, debt_repaid_raw_units)] for recent liquidations."""
    rows = conn.execute("SELECT extract(epoch from ts)::bigint, debt_asset, debt_repaid::text FROM liquidation "
                        "WHERE protocol=%s AND chain_id=%s AND ts >= to_timestamp(%s)", (protocol, chain_id, since_ts)).fetchall()
    return [(int(t), a, int(d)) for t, a, d in rows]


def replace_liquidity_status(conn, protocol: str, chain_id: int, block: int, now_ts: int, rows: list[dict]) -> None:
    import json
    with conn.transaction():
        conn.execute("DELETE FROM liquidity_status WHERE protocol=%s AND chain_id=%s", (protocol, chain_id))
        with conn.cursor() as cur:
            cur.executemany(
                "INSERT INTO liquidity_status (protocol, chain_id, asset, symbol, block_number, evaluated_at, utilization, "
                "run_score, runway_hours, details) VALUES (%s,%s,%s,%s,%s,to_timestamp(%s),%s,%s,%s,%s::jsonb)",
                [(protocol, chain_id, r["asset"], r["symbol"], block, now_ts, r["util"], r["run_score"], r["runway_hours"],
                  json.dumps(r["details"])) for r in rows])


__all__ = [
    "connect",
    "cursor_block",
    "load_accounts",
    "load_market",
    "replace",
    "replace_account_health",
    "reserve_tokens",
    "save_market",
    "write_risk_snapshots",
]
