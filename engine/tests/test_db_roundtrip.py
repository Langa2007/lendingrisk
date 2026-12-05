"""Postgres round-trip tests. Run only when TEST_DATABASE_URL points at a database with migrations applied."""
import os
import time

import pytest
from helpers import USDC, WETH, acct, market

pytest.importorskip("psycopg")
URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL not set")


@pytest.fixture()
def conn():
    from tahadhari import db
    c = db.connect(URL)
    yield c
    c.close()


def _unique_chain() -> int:
    return 920_000_000 + int(time.time() * 1000) % 70_000_000


def test_market_roundtrip(conn):
    from tahadhari import db
    chain = _unique_chain()
    m = market()
    db.save_market(conn, "aave_v3", chain, m)
    conn.commit()
    back = db.load_market(conn, "aave_v3", chain)
    assert back is not None and back.block_number == m.block_number and back.ts == m.ts
    assert back.assets == m.assets
    assert back.emodes[1].liq_threshold == 9500 and back.emodes[1].collateral_assets is None
    for t in ("market_snapshot", "emode_category_snapshot"):
        conn.execute(f"DELETE FROM {t} WHERE chain_id=%s", (chain,))
    conn.commit()


def test_accounts_and_health_roundtrip(conn):
    from tahadhari import db
    chain = _unique_chain() + 1
    conn.execute("INSERT INTO position (protocol, chain_id, account, asset, scaled_supply, scaled_debt, collateral_enabled, last_block) "
                 "VALUES ('aave_v3', %s, '0xa', %s, 5, 0, true, 1), ('aave_v3', %s, '0xa', %s, 0, 7, false, 1), "
                 "('aave_v3', %s, '0xb', %s, 0, 0, false, 1)", (chain, WETH, chain, USDC, chain, WETH))
    conn.execute("INSERT INTO account_emode (protocol, chain_id, account, category, last_block) VALUES ('aave_v3', %s, '0xa', 1, 1)",
                 (chain,))
    conn.commit()
    accounts = db.load_accounts(conn, "aave_v3", chain)
    assert [a.address for a in accounts] == ["0xa"]               # all-zero rows are ignored
    assert accounts[0].emode == 1 and {p.asset for p in accounts[0].positions} == {WETH, USDC}
    db.replace_account_health(conn, "aave_v3", chain, 5, [("0xa", 1.5, 10.0, 8.0, 5.0, 1), ("0xc", None, 1.0, 1.0, 0.0, 0)])
    db.replace_account_health(conn, "aave_v3", chain, 6, [("0xa", 1.4, 10.0, 8.0, 5.0, 1)])   # replaces, not appends
    n = conn.execute("SELECT count(*), max(block_number) FROM account_health WHERE chain_id=%s", (chain,)).fetchone()
    assert tuple(n) == (1, 6)
    for t in ("position", "account_emode", "account_health"):
        conn.execute(f"DELETE FROM {t} WHERE chain_id=%s", (chain,))
    conn.commit()
    assert acct("0xz", []) is not None


def test_oracle_snapshots_history_status_and_deviation_roundtrip(conn):
    from tahadhari import db
    from tahadhari.oracle.monitor import FeedStatus
    chain = _unique_chain() + 2
    t0 = 1_700_000_000
    feed = "0x00000000000000000000000000000000000000fe"
    conn.execute("INSERT INTO oracle_feed (protocol, chain_id, feed, asset, kind, description, decimals, updated_block) "
                 "VALUES ('aave_v3', %s, %s, '0xe1', 'price', 'ETH / USD', 8, 1)", (chain, feed))
    for block, rnd, ans in [(1, 10, 200_000_000_000), (2, 11, 201_000_000_000), (3, 12, 202_000_000_000)]:
        conn.execute("INSERT INTO oracle_update (chain_id, feed, block_number, round_id, answer, updated_at, started_at, ts) "
                     "VALUES (%s, %s, %s, %s, %s, to_timestamp(%s), to_timestamp(%s), to_timestamp(%s))",
                     (chain, feed, block, rnd, ans, t0 + block * 60, t0 + block * 60, t0 + block * 60))
    conn.commit()

    snaps = db.load_feed_snapshots(conn, "aave_v3", chain)
    assert len(snaps) == 1 and snaps[0].round_id == 12 and snaps[0].answer == 202_000_000_000
    assert snaps[0].symbol == "ETH/USD" and snaps[0].updated_at == t0 + 180 and snaps[0].price == 2020.0

    hist = db.load_feed_history(conn, chain, feed, t0 + 100)
    assert hist == [(t0 + 120, 201_000_000_000), (t0 + 180, 202_000_000_000)]

    for i in range(3):
        db.write_risk_snapshots(conn, [(t0 + i * 60, "aave_v3", chain, "oracle.deviation_bps", '{"feed": "ETH/USD"}', 100.0 + i, 3)])
    dev = db.deviation_history(conn, "aave_v3", chain, "ETH/USD", t0 + 30)
    assert [v for _, v in dev] == [101.0, 102.0]

    st = FeedStatus("ETH/USD", feed, "price", "ok", 12.0, 0.2, 2020.0, health=100.0)
    db.replace_oracle_status(conn, "aave_v3", chain, 3, t0 + 192, [st])
    db.replace_oracle_status(conn, "aave_v3", chain, 4, t0 + 204, [st])      # replaces, not appends
    n = conn.execute("SELECT count(*), max(block_number) FROM oracle_status WHERE chain_id=%s", (chain,)).fetchone()
    assert tuple(n) == (1, 4)
    for t in ("oracle_feed", "oracle_update", "oracle_status", "risk_snapshot"):
        conn.execute(f"DELETE FROM {t} WHERE chain_id=%s", (chain,))
    conn.commit()


def test_liquidity_snapshots_param_changes_and_status_roundtrip(conn):
    from test_liquidity_status import P, snap

    from tahadhari import db
    from tahadhari.liquidity.params import diff_params
    chain = _unique_chain() + 3
    a, b = snap(block=10, util=0.80), snap(block=11, util=0.85, liq_threshold=7500)
    db.save_liquidity(conn, "aave_v3", chain, [a])
    db.save_liquidity(conn, "aave_v3", chain, [b])
    db.save_liquidity(conn, "aave_v3", chain, [b])                      # idempotent
    conn.commit()
    latest = db.load_liquidity(conn, "aave_v3", chain)
    assert latest[b.asset].block_number == 11 and latest[b.asset].total_debt == b.total_debt
    assert latest[b.asset].params == P and latest[b.asset].liq_threshold == 7500
    prev = db.load_liquidity(conn, "aave_v3", chain, before_block=11)
    assert prev[a.asset].block_number == 10
    assert [r.block_number for r in db.load_liquidity_series(conn, "aave_v3", chain, a.asset, 0)] == [10, 11]

    changes = diff_params(prev[a.asset], latest[b.asset])
    db.save_param_changes(conn, "aave_v3", chain, b.ts, changes)
    db.save_param_changes(conn, "aave_v3", chain, b.ts, changes)        # idempotent
    rows = db.load_param_changes(conn, "aave_v3", chain, 0)
    assert [(r[2], r[3], r[4], r[5]) for r in rows] == [("USDC", "liq_threshold", "7800", "7500")]

    db.replace_liquidity_status(conn, "aave_v3", chain, 11, b.ts, [{"asset": a.asset, "symbol": "USDC", "util": 0.85,
                                "run_score": 40.0, "runway_hours": None, "details": {"flags": ["above_kink"]}}])
    n = conn.execute("SELECT count(*), max(block_number) FROM liquidity_status WHERE chain_id=%s", (chain,)).fetchone()
    assert tuple(n) == (1, 11)
    conn.execute("INSERT INTO liquidation (protocol, chain_id, block_number, tx_hash, log_index, account, collateral_asset, "
                 "debt_asset, debt_repaid, collateral_seized, liquidator, ts) VALUES ('aave_v3', %s, 5, '0xt', 0, '0xa', '0xc', "
                 "%s, 123456, 1, '0xl', to_timestamp(%s))", (chain, USDC, b.ts))
    conn.commit()
    assert db.load_liquidations(conn, "aave_v3", chain, b.ts - 10) == [(b.ts, USDC, 123456)]
    for t in ("liquidity_snapshot", "param_change", "liquidity_status", "liquidation"):
        conn.execute(f"DELETE FROM {t} WHERE chain_id=%s", (chain,))
    conn.commit()
