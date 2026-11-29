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
