"""Shared builders for tests."""
from tahadhari.aave_math import RAY
from tahadhari.models import Account, AssetParams, EModeCategory, Market, PositionRow

WETH = "0x00000000000000000000000000000000000000e1"
USDC = "0x00000000000000000000000000000000000000c1"
WSTETH = "0x00000000000000000000000000000000000000f1"


def market(weth_price=2000, usdc_price=1, wsteth_price=2300, emode_legacy=True) -> Market:
    assets = {
        WETH: AssetParams(WETH, "WETH", 18, 8000, 8300, 10500, weth_price * 10**8, RAY, RAY,
                          emode_category=1 if emode_legacy else 0),
        USDC: AssetParams(USDC, "USDC", 6, 7700, 7800, 10450, usdc_price * 10**8, RAY, RAY),
        WSTETH: AssetParams(WSTETH, "WSTETH", 18, 7800, 7900, 10700, wsteth_price * 10**8, RAY, RAY,
                            emode_category=1 if emode_legacy else 0),
    }
    emodes = {1: EModeCategory(1, 9300, 9500, 10100, "ETH correlated", price=None)}
    return Market(block_number=100, ts=1_700_000_000, assets=assets, emodes=emodes)


def acct(address, positions, emode=0) -> Account:
    return Account(address, emode, [PositionRow(a, s, d, c) for a, s, d, c in positions])
