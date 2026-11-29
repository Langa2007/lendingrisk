import numpy as np
import pytest
from helpers import WETH, WSTETH, acct, market
from test_book_depth import sample_accounts

from tahadhari.book import build_book
from tahadhari.crosscheck import exact_depth
from tahadhari.depth import depth_curve


@pytest.mark.parametrize("asset_sym,asset", [("WETH", WETH), ("WSTETH", WSTETH)])
def test_fast_depth_equals_exact_recomputation(asset_sym, asset):
    m, accts = market(), sample_accounts()
    moves = np.arange(0, 0.61, 0.025)
    fast = depth_curve(build_book(accts, m), asset_sym, moves, "price")
    slow = exact_depth(accts, m, asset, moves)
    for f, e in zip(fast, slow):
        assert f.accounts == e.accounts, (f.move, f.accounts, e.accounts)
        assert f.liquidatable_debt_usd == pytest.approx(e.liquidatable_debt_usd, rel=1e-6, abs=1e-6)


def test_exact_depth_reports_known_threshold():
    a = acct("0x1", [(WETH, 10 * 10**18, 0, True), (WSTETH, 0, 0, False)])
    a.positions = [type(a.positions[0])(WETH, 10 * 10**18, 0, True)]
    assert exact_depth([a], market(), WETH, [0.0, 0.5])[1].accounts == 0   # no debt: never liquidatable
