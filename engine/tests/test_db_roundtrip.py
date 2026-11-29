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
