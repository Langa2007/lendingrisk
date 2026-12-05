import math
from dataclasses import replace

import numpy as np
import pytest
from helpers import USDC, WETH, WSTETH, acct, market
from hypothesis import given, settings
from hypothesis import strategies as st
from test_book_depth import sample_accounts

from tahadhari.book import build_book
from tahadhari.depth import CloseFactorPolicy, depth_curve
from tahadhari.liquidity.concentration import (
    reserve_concentration,
    side_concentration,
    stress_decomposition,
    system_debt_concentration,
    top_contributors,
)
from tahadhari.liquidity.liq_volume import hourly_buckets, volume_features
from tahadhari.liquidity.params import diff_params
from tahadhari.liquidity.rates import RateParams, parse_rate_params_v1, parse_rate_params_v2, utilization
from tahadhari.liquidity.runs import run_score, withdrawal_capacity, withdrawal_scenario
from tahadhari.liquidity.snapshot import ReserveLiquidity, check_rate_model
from tahadhari.stats.cusum import cusum
from tahadhari.stats.ewma import ewma, ewma_mean_std, ewma_zscore
from tahadhari.stats.trend import hours_until, hours_until_at_or_above, ols, theil_sen


# ------------------------------------------------------------------ stats
def test_ewma_basics():
    assert ewma([1, 1, 1]) == [1, 1, 1]
    assert ewma([0, 10], alpha=0.5) == [0, 5]
    with pytest.raises(ValueError):
        ewma([1], alpha=0)


def test_ewma_zscore_flags_a_spike_and_is_quiet_on_noise():
    calm = [10.0, 10.2, 9.9, 10.1, 10.0, 9.8, 10.1]
    assert abs(ewma_zscore(calm)) < 2
    assert ewma_zscore(calm + [14.0]) > 5
    assert ewma_zscore([1.0] * 6 + [1e9]) == 100.0              # flat baseline: clipped, not 1e21
    assert ewma_zscore([1, 2, 3]) is None
    assert ewma_zscore([5.0] * 8) == 0.0                       # constant series: no variance, no signal
    m, s = ewma_mean_std([5.0] * 6)
    assert m == 5.0 and s == 0.0


def test_cusum_catches_a_small_persistent_shift_that_a_zscore_would_miss():
    base = [50, 51, 49, 50, 50, 51, 49, 50, 50, 51]            # baseline sigma ~0.7
    shifted = [v + 1.5 for v in base]                           # +1.5 is ~2 sigma but each point looks "normal-ish"
    r = cusum(base + shifted)
    assert r.up_alarms and r.up_alarms[0] >= 10 and not r.down_alarms
    assert r.up_alarms[0] <= 14                                 # detected within a few samples of the shift
    assert not cusum(base + base).alarmed                       # no shift, no alarm
    down = cusum(base + [v - 1.5 for v in base])
    assert down.down_alarms and not down.up_alarms
    assert cusum([1.0, 2.0]).alarmed is False                   # too short to say anything


def test_theil_sen_is_robust_ols_is_not():
    ts = list(range(0, 100, 10))
    clean = [2.0 * t + 5 for t in ts]
    assert ols([float(t) for t in ts], clean)[0] == pytest.approx(2.0)
    assert theil_sen([float(t) for t in ts], clean) == pytest.approx(2.0)
    dirty = clean[:]
    dirty[-1] += 1000                                           # one bad snapshot at the end (high leverage)
    assert theil_sen([float(t) for t in ts], dirty) == pytest.approx(2.0, rel=0.05)
    assert abs(ols([float(t) for t in ts], dirty)[0] - 2.0) > 5
    with pytest.raises(ValueError):
        ols([1.0, 1.0], [1.0, 2.0])


def test_hours_until():
    assert hours_until(0.5, 0.1 / 3600, 1.0) == pytest.approx(5.0)
    assert hours_until(0.5, -0.1 / 3600, 1.0) is None           # moving away
    assert hours_until(0.5, 0.0, 1.0) is None
    assert hours_until(1.0, 0.1, 1.0) == 0.0
    assert hours_until(0.5, -0.1 / 3600, 0.0) == pytest.approx(5.0)


def test_hours_until_at_or_above():
    assert hours_until_at_or_above(0.5, 0.1 / 3600, 1.0) == pytest.approx(5.0)
    assert hours_until_at_or_above(0.99, 0.01, 0.99) == 0.0          # already there
    assert hours_until_at_or_above(1.0, -0.5, 0.99) == 0.0           # already full, even if easing
    assert hours_until_at_or_above(0.5, 0.0, 0.99) is None and hours_until_at_or_above(0.5, -1.0, 0.99) is None


@settings(max_examples=100, deadline=None)
@given(st.floats(-5, 5), st.floats(-100, 100), st.integers(3, 30))
def test_prop_ols_recovers_an_exact_line(slope, intercept, n):
    ts = [float(i * 7) for i in range(n)]
    s, b, resid = ols(ts, [slope * t + intercept for t in ts])
    assert s == pytest.approx(slope, abs=1e-6) and resid < 1e-6


# ------------------------------------------------------------------ rates
P = RateParams(optimal=0.8, base=0.0, slope1=0.04, slope2=0.75, reserve_factor=0.1)


def test_rate_curve_examples():
    assert P.borrow_rate(0.4) == pytest.approx(0.02)
    assert P.borrow_rate(0.8) == pytest.approx(0.04)
    assert P.borrow_rate(0.9) == pytest.approx(0.04 + 0.75 * 0.5)
    assert P.borrow_rate(1.0) == pytest.approx(0.79) == pytest.approx(P.max_borrow_rate)
    assert P.supply_rate(0.5) == pytest.approx(P.borrow_rate(0.5) * 0.5 * 0.9)
    assert P.borrow_rate(-1) == P.borrow_rate(0) and P.borrow_rate(7) == P.borrow_rate(1)   # clamped
    with pytest.raises(ValueError):
        RateParams(1.0, 0, 0.1, 0.1)


@settings(max_examples=200, deadline=None)
@given(st.floats(0.05, 0.95), st.floats(0, 0.05), st.floats(0, 0.2), st.floats(0, 3), st.floats(0, 1), st.floats(0, 1))
def test_prop_borrow_rate_is_monotone_and_continuous_at_the_kink(opt, base, s1, s2, u1, u2):
    p = RateParams(opt, base, s1, s2)
    lo, hi = sorted((u1, u2))
    assert p.borrow_rate(lo) <= p.borrow_rate(hi) + 1e-12
    assert p.borrow_rate(opt - 1e-12) == pytest.approx(p.borrow_rate(opt + 1e-12), abs=1e-6)


def test_utilization_and_parsers():
    assert utilization(0, 0) == 0.0 and utilization(30, 70) == 0.3 and utilization(100, 0) == 1.0
    ray = 10**27
    v1 = parse_rate_params_v1(8 * ray // 10, 0, 4 * ray // 100, 75 * ray // 100, 1000)
    v2 = parse_rate_params_v2(8000, 0, 400, 7500, 1000)
    assert v1.optimal == pytest.approx(0.8)
    assert (v1.optimal, v1.slope1, v1.slope2, v1.reserve_factor) == pytest.approx((v2.optimal, v2.slope1, v2.slope2, v2.reserve_factor))


# ------------------------------------------------------------------ runs
def test_withdrawal_scenario_limited_by_cash():
    r = withdrawal_scenario(total_debt=900, cash=100, requested=30, params=P)
    assert (r.withdrawable, r.stuck) == (30, 0) and r.util_before == pytest.approx(0.9) and r.util_after == pytest.approx(900 / 970)
    assert r.fulfilled_fraction == 1.0
    big = withdrawal_scenario(900, 100, 250, P)
    assert big.withdrawable == 100 and big.stuck == 150 and big.cash_after == 0 and big.util_after == 1.0
    assert big.borrow_rate_after == pytest.approx(P.max_borrow_rate) and big.fulfilled_fraction == pytest.approx(0.4)
    assert withdrawal_scenario(0, 0, 10, P).stuck == 10
    with pytest.raises(ValueError):
        withdrawal_scenario(1, 1, -1, P)
    assert withdrawal_capacity(100, 1000) == 0.1 and withdrawal_capacity(1, 0) == 0.0


def test_run_score_breakdown_and_bounds():
    calm, bd = run_score(0.3, 0.8, 0.01, 0.03, 10, 700, None)
    assert calm == 0 and bd == {}
    score, bd = run_score(0.95, 0.8, 0.4, 0.7, 500, 100, 4.0)
    assert set(bd) == {"utilization", "whale_share", "cash_cover", "runway"} and score == pytest.approx(sum(bd.values()))
    assert score <= 100
    assert run_score(0.5, 0.8, 0, 0, 1, 0, None)[1]["cash_cover"] == 25.0      # no cash at all


@settings(max_examples=200, deadline=None)
@given(st.floats(0, 1), st.floats(0, 1), st.floats(0, 1), st.floats(0, 1), st.floats(0, 1e6), st.floats(0, 1e6),
       st.one_of(st.none(), st.floats(0, 500)))
def test_prop_run_score_bounded_and_monotone_in_utilization(u1, u2, s1, s5, top, cash, runway):
    lo, hi = sorted((u1, u2))
    a, _ = run_score(lo, 0.8, s1, max(s1, s5), top, cash, runway)
    b, _ = run_score(hi, 0.8, s1, max(s1, s5), top, cash, runway)
    assert 0 <= a <= b <= 100


# ------------------------------------------------------------------ snapshot / rate-model golden check
def rl(**kw):
    base = dict(asset=USDC, symbol="USDC", decimals=6, block_number=10, ts=1_700_000_000, total_supply=5_000_000 * 10**6,
                total_debt=4_500_000 * 10**6, cash=500_000 * 10**6, supply_cap=5_500_000, borrow_cap=4_800_000,
                borrow_rate_onchain=P.borrow_rate(0.9), supply_rate_onchain=0.0, params=P, rate_model="v1",
                ltv=7700, liq_threshold=7800, liq_bonus=10450)
    base.update(kw)
    return ReserveLiquidity(**base)


def test_snapshot_derived_values():
    r = rl()
    assert r.util == pytest.approx(0.9) and r.withdrawal_capacity == pytest.approx(0.1)
    assert r.supply_cap_usage == pytest.approx(5_000_000 / 5_500_000) and r.borrow_cap_usage == pytest.approx(4_500_000 / 4_800_000)
    assert rl(supply_cap=0).supply_cap_usage is None
    assert r.model_borrow_rate == pytest.approx(P.borrow_rate(0.9))


def test_rate_model_golden_check_accepts_drift_rejects_wrong_parameters():
    ok, model, chain, rel = check_rate_model(rl())
    assert ok and model == pytest.approx(chain)
    assert check_rate_model(rl(borrow_rate_onchain=P.borrow_rate(0.9) * 1.01))[0]          # 1% drift is tolerated
    wrong = RateParams(0.8, 0.0, 0.04, 0.60)                                                # a misread slope2
    assert not check_rate_model(rl(params=wrong))[0]
    assert check_rate_model(rl(params=None))[0] is False


# ------------------------------------------------------------------ concentration
def test_side_concentration_uses_the_chain_total():
    c = side_concentration([("a", 600.0), ("b", 100.0), ("c", 50.0)], chain_total=1000.0)
    assert c.holders == 3 and c.known_total == 750 and c.coverage == pytest.approx(0.75)
    assert c.top1_account == "a" and c.top1_share_total == pytest.approx(0.6) and c.top1_share_known == pytest.approx(0.8)
    assert c.top5_share_total == pytest.approx(0.75)
    assert c.hhi_lower_bound == pytest.approx(0.6**2 + 0.1**2 + 0.05**2)


def test_side_concentration_edge_cases():
    assert side_concentration([]).holders == 0
    capped = side_concentration([("a", 100.0)], chain_total=10.0)           # indexed can never exceed the true total
    assert capped.chain_total == 100.0 and capped.top1_share_total == 1.0
    assert side_concentration([("a", 5.0)], None).coverage == 1.0
    assert side_concentration([("a", 0.0), ("b", -3.0)]).holders == 0


def test_reserve_concentration_from_accounts():
    m = market()
    accts = [acct("0xa", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 4000 * 10**6, False)]),
             acct("0xb", [(WETH, 30 * 10**18, 0, True)])]
    out = reserve_concentration(accts, m, {WETH: (400.0, 0.0), USDC: (1.0, 10_000.0)})
    sup, debt = out[WETH]
    assert sup.top1_account == "0xb" and sup.top1_share_total == pytest.approx(30 / 400) and sup.coverage == pytest.approx(0.1)
    usdc_sup, usdc_debt = out[USDC]
    assert usdc_debt.top1_account == "0xa" and usdc_debt.top1_share_total == pytest.approx(0.4) and usdc_sup.holders == 0
    assert WSTETH in out


def test_system_debt_concentration():
    book = build_book(sample_accounts(), market())
    c = system_debt_concentration(book)
    assert c.top1_share_known == pytest.approx(book.dsum.max() / book.dsum.sum())


# ------------------------------------------------------------------ stress decomposition ties back to Phase 2
@pytest.mark.parametrize("asset,mode", [("WETH", "price"), ("WETH", "collateral_only"), ("WETH", "debt_up"), ("WSTETH", "price")])
def test_decomposition_sums_match_depth_curve(asset, mode):
    book = build_book(sample_accounts(), market())
    pol = CloseFactorPolicy()
    for move in (0.0, 0.1, 0.25, 0.5):
        dec = stress_decomposition(book, asset, move, mode, pol)
        pt = depth_curve(book, asset, [move], mode, pol)[0]
        t = dec.totals()
        assert t["liquidatable_usd"] == pytest.approx(pt.liquidatable_debt_usd)
        assert t["repayable_usd"] == pytest.approx(pt.repayable_debt_usd)
        assert t["shortfall_usd"] == pytest.approx(pt.naive_shortfall_usd)


def test_top_contributors_shares():
    book = build_book(sample_accounts(), market())
    dec = stress_decomposition(book, "WETH", 0.6, "collateral_only")
    out = top_contributors(dec, "shortfall_usd", n=10)
    assert out["total_usd"] > 0 and out["rows"][0]["usd"] >= out["rows"][-1]["usd"]
    assert out["top1_share"] == pytest.approx(out["rows"][0]["share"])
    assert out["rows"][-1]["cumulative_share"] == pytest.approx(1.0)                 # all contributors listed
    assert out["hhi"] >= 1 / max(out["contributors"], 1) - 1e-9
    red = top_contributors(dec, "liquidatable_usd", n=2, redact=True)
    assert "…" in red["rows"][0]["account"]
    empty = top_contributors(stress_decomposition(book, "WETH", 0.0, "price"), "shortfall_usd")
    assert empty["rows"] == [] and empty["top1_share"] == 0.0


# ------------------------------------------------------------------ parameter changes
def test_param_diff():
    a = rl()
    assert diff_params(a, a) == []
    b = replace(a, liq_threshold=7500, is_frozen=True, block_number=11, params=replace(P, slope2=0.9))
    ch = {c.field: (c.old, c.new) for c in diff_params(a, b)}
    assert ch == {"liq_threshold": ("7800", "7500"), "is_frozen": ("False", "True"), "slope2": ("0.75", "0.9")}
    assert all(c.block_number == 11 for c in diff_params(a, b))
    with pytest.raises(ValueError):
        diff_params(a, replace(a, asset=WETH))
    assert diff_params(a, replace(a, params=None))[0].new == "None"      # losing the rate params is itself a change


# ------------------------------------------------------------------ liquidation volume
def test_hourly_buckets_and_spike_features():
    now = 1_700_100_000
    rows = [(now - 100, 5.0), (now - 3500, 7.0), (now - 3700, 1.0), (now - 10 * 3600, 99.0), (now + 5, 50.0)]
    b = hourly_buckets(rows, now, 6)
    assert b == [0, 0, 0, 0, 1.0, 12.0]                                # old and future rows ignored
    quiet = [1.0, 2.0, 1.0, 1.5, 1.0, 2.0, 1.0, 1.5, 1.0, 1.0]
    assert volume_features(quiet)["cusum_alarm"] == 0.0
    spike = volume_features(quiet + [40.0])
    assert spike["z"] > 5 and spike["last_hour_usd"] == 40.0
    assert volume_features([1.0, 2.0])["z"] is None and math.isfinite(volume_features([])["total_usd"])
    assert isinstance(np.float64(1.0), float)
