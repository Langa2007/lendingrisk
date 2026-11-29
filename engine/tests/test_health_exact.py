from helpers import USDC, WETH, WSTETH, acct, market

from tahadhari.aave_math import HF_NO_DEBT, RAY
from tahadhari.health import exact_account_data


def test_hand_calculated_hf():
    # 10 WETH @ $2000 = $20,000; LT 83% -> $16,600 weighted. Debt 10,000 USDC = $10,000. HF = 1.66
    a = acct("0xa", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 10_000 * 10**6, False)])
    d = exact_account_data(a, market())
    assert d.total_collateral_base == 20_000 * 10**8
    assert d.total_debt_base == 10_000 * 10**8
    assert d.avg_liq_threshold_bps == 8300
    assert d.health_factor_wad == 1_660_000_000_000_000_000
    assert abs(d.hf - 1.66) < 1e-12


def test_no_debt_is_uint_max():
    d = exact_account_data(acct("0xb", [(WETH, 10**18, 0, True)]), market())
    assert d.health_factor_wad == HF_NO_DEBT and d.hf == float("inf")


def test_collateral_flag_off_means_not_counted():
    a = acct("0xc", [(WETH, 10**18, 0, False), (USDC, 0, 100 * 10**6, False)])
    d = exact_account_data(a, market())
    assert d.total_collateral_base == 0 and d.health_factor_wad == 0  # debt, no collateral -> HF 0


def test_weighted_average_lt_uses_integer_division_like_aave():
    # $20,000 WETH (LT 8300) + $10,000 USDC (LT 7800) -> avg = (2e12*8300 + 1e12*7800)//3e12 = 8133
    a = acct("0xd", [(WETH, 10 * 10**18, 0, True), (USDC, 10_000 * 10**6, 0, True),
                     (USDC, 0, 1000 * 10**6, False)])
    # (duplicate USDC rows are not produced by the DB; merge manually for this test)
    a.positions = [a.positions[0], type(a.positions[1])(USDC, 10_000 * 10**6, 1000 * 10**6, True)]
    d = exact_account_data(a, market())
    assert d.avg_liq_threshold_bps == (20_000 * 10**8 * 8300 + 10_000 * 10**8 * 7800) // (30_000 * 10**8)


def test_interest_indices_scale_balances():
    m = market()
    # supply index 1.1 -> 10 WETH scaled = 11 WETH real; debt index 1.2
    from dataclasses import replace
    m.assets[WETH] = replace(m.assets[WETH], norm_income=RAY * 11 // 10)
    m.assets[USDC] = replace(m.assets[USDC], norm_debt=RAY * 12 // 10)
    a = acct("0xe", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 1000 * 10**6, False)])
    d = exact_account_data(a, m)
    assert d.total_collateral_base == 22_000 * 10**8
    assert d.total_debt_base == 1200 * 10**8


def test_legacy_emode_uses_category_lt_for_assets_in_category_only():
    m = market()
    # user in eMode 1: WSTETH collateral (in cat 1 -> LT 9500), WETH borrowed (in cat 1)
    a = acct("0xf", [(WSTETH, 10 * 10**18, 0, True), (WETH, 0, 5 * 10**18, False)], emode=1)
    d = exact_account_data(a, m)
    assert d.avg_liq_threshold_bps == 9500
    coll = 2300 * 10 * 10**8
    assert d.health_factor_wad == (coll * 9500 // 10000) * 10**18 // (5 * 2000 * 10**8)
    # same positions OUTSIDE eMode use the asset LT (7900)
    a0 = acct("0xf", [(WSTETH, 10 * 10**18, 0, True), (WETH, 0, 5 * 10**18, False)], emode=0)
    assert exact_account_data(a0, m).avg_liq_threshold_bps == 7900


def test_bitmap_emode_applies_category_lt_to_collateral_in_bitmap_only():
    from dataclasses import replace
    m = market(emode_legacy=False)
    m.emodes[1] = replace(m.emodes[1], collateral_assets=frozenset({WSTETH}))
    a = acct("0x1", [(WSTETH, 10**18, 0, True), (WETH, 10**18, 0, True), (WETH, 0, 10**17, False)], emode=1)
    a.positions = [a.positions[0], type(a.positions[1])(WETH, 10**18, 10**17, True)]
    d = exact_account_data(a, m)
    wst, weth = 2300 * 10**8, 2000 * 10**8
    assert d.avg_liq_threshold_bps == (wst * 9500 + weth * 8300) // (wst + weth)


def test_emode_price_source_overrides_price_for_category_assets():
    from dataclasses import replace
    m = market()
    m.emodes[1] = replace(m.emodes[1], price=2100 * 10**8)  # category price source says $2,100
    a = acct("0x2", [(WSTETH, 10**18, 0, True), (WETH, 0, 10**18, False)], emode=1)
    d = exact_account_data(a, m)
    assert d.total_collateral_base == 2100 * 10**8 and d.total_debt_base == 2100 * 10**8
