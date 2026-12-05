from dataclasses import replace

import pytest
from eth_abi import encode
from helpers import USDC

from tahadhari.liquidity.cli import metrics_from
from tahadhari.liquidity.concentration import side_concentration
from tahadhari.liquidity.rates import RateParams
from tahadhari.liquidity.snapshot import ReserveLiquidity
from tahadhari.liquidity.status import evaluate_reserve, format_status, series_features
from tahadhari.market import decode_rate_params

P = RateParams(optimal=0.8, base=0.0, slope1=0.04, slope2=0.75, reserve_factor=0.1)
RAY = 10**27
T0 = 1_700_000_000


def snap(block=10, util=0.9, supply=5_000_000, **kw):
    debt = int(supply * util)
    base = dict(asset=USDC, symbol="USDC", decimals=6, block_number=block, ts=T0 + block * 12, total_supply=supply * 10**6,
                total_debt=debt * 10**6, cash=(supply - debt) * 10**6, supply_cap=5_500_000, borrow_cap=4_800_000,
                borrow_rate_onchain=P.borrow_rate(util), supply_rate_onchain=P.supply_rate(util), params=P, rate_model="v1",
                ltv=7700, liq_threshold=7800, liq_bonus=10450)
    base.update(kw)
    return ReserveLiquidity(**base)


def rising_series(n=8, start=0.80, step=0.01):
    return [snap(block=i, util=start + step * i) for i in range(n)]


def test_series_features_trend_runway_and_alarm():
    s = rising_series()
    f = series_features(s)
    assert f["slope_per_hour"] == pytest.approx(0.01 / 12 * 3600, rel=1e-6)
    expected_hours = (0.99 - s[-1].util) / (0.01 / 12) / 3600
    assert f["runway_hours"] == pytest.approx(expected_hours, rel=1e-6)
    assert f["cusum"] is True and f["z"] is not None
    flat = series_features([snap(block=i, util=0.5) for i in range(8)])
    assert flat["runway_hours"] is None and flat["cusum"] is False and flat["z"] == 0.0
    falling = series_features([snap(block=i, util=0.9 - 0.01 * i) for i in range(8)])
    assert falling["runway_hours"] is None                          # moving away from full
    assert series_features(s[:3])["runway_hours"] is None           # needs >= 4 snapshots
    full = series_features([snap(block=i, util=0.97 + 0.01 * i) for i in range(4)])
    assert full["runway_hours"] == 0.0                                # already at/over 99% and rising: no runway left
    assert series_features([snap(block=1)] * 6)["slope_per_hour"] is None    # no time span


def test_evaluate_reserve_flags_and_score():
    s = rising_series()
    dep = side_concentration([("0xa", 2_000_000.0)], 5_000_000.0)
    r = evaluate_reserve(s[-1], s, dep)
    assert {"above_kink", "util_drift", "supply_cap_near", "borrow_cap_near"} <= set(r.flags)
    assert r.top1_depositor_share == pytest.approx(0.4) and r.depositor_coverage == pytest.approx(0.4)
    assert "partial_coverage" in r.flags                              # indexed accounts explain only 40%
    assert 0 < r.run_score <= 100 and set(r.breakdown) >= {"utilization", "whale_share", "cash_cover"}
    calm = evaluate_reserve(snap(util=0.3), [snap(block=i, util=0.3) for i in range(8)], side_concentration([("0xa", 100.0)], 5e6))
    assert calm.run_score == 0 and "above_kink" not in calm.flags


def test_status_flags_for_governance_states_and_unreadable_rates():
    r = evaluate_reserve(snap(is_frozen=True, is_paused=True, is_active=False), [], None)
    assert {"frozen", "paused", "inactive", "no_depositor_data"} <= set(r.flags)
    assert "rate_params_unknown" in evaluate_reserve(snap(params=None), [], None).flags
    wrong = evaluate_reserve(snap(params=replace(P, slope2=0.5)), [], None)
    assert "rate_model_mismatch" in wrong.flags


def test_format_status_renders_a_row_per_reserve():
    s = rising_series()
    out = format_status([evaluate_reserve(s[-1], s, side_concentration([("0xa", 1e6)], 5e6))])
    assert "USDC" in out and "above_kink" in out and out.splitlines()[0].startswith("reserve")


def test_metrics_cover_the_main_families():
    s = rising_series()
    rows = [evaluate_reserve(s[-1], s, side_concentration([("0xa", 1e6)], 5e6))]
    change = type("C", (), {"symbol": "USDC", "field": "liq_threshold", "old": "7800", "new": "7500"})()
    names = {m["metric"] for m in metrics_from(rows, {"last_hour_usd": 5.0, "total_usd": 9.0, "z": 3.0}, [change])}
    assert {"liquidity.utilization", "liquidity.run_score", "liquidity.runway_hours", "liquidity.cap_usage",
            "liquidity.flag", "liq.volume_zscore", "param.change", "liquidity.top1_depositor_share"} <= names


# ------------------------------------------------------------------ strategy decoding
def w(x):
    return encode(["uint256"], [x])


def test_decode_rate_params_v1_v2_and_unknown():
    p, model = decode_rate_params([w(8 * RAY // 10), w(0), w(4 * RAY // 100), w(75 * RAY // 100)], None, None, 1000)
    assert model == "v1" and p.optimal == pytest.approx(0.8) and p.slope2 == pytest.approx(0.75) and p.reserve_factor == 0.1
    bps = encode(["uint16", "uint32", "uint32", "uint32"], [9000, 100, 400, 6000])
    p, model = decode_rate_params([None, None, None, None], bps, None, 2000)
    assert model == "v2" and p.optimal == pytest.approx(0.9) and p.base == pytest.approx(0.01) and p.reserve_factor == 0.2
    ray = encode(["uint256"] * 4, [45 * RAY // 100, 0, 5 * RAY // 100, 80 * RAY // 100])
    p, model = decode_rate_params([None] * 4, None, ray, 0)
    assert model == "v2" and p.optimal == pytest.approx(0.45)
    assert decode_rate_params([None] * 4, None, None, 0) == (None, "unknown")
    assert decode_rate_params([b"\x01"] * 4, None, None, 0) == (None, "unknown")       # garbage never raises


# ------------------------------------------------------------------ replay (no look-ahead)
def test_replay_runway_shrinks_before_the_episode_and_uses_no_future_data():
    from tahadhari.liquidity.replay import episode_start, lead_time, replay_series
    series = [snap(block=i, util=0.70 + 0.012 * i) for i in range(26)]        # steady run-up, reaches 100% at i = 25
    rows = replay_series(series, window=8)
    ep = episode_start(series, 0.99)
    assert ep is not None and ep.block_number == 25
    runways = [r.runway_hours for r in rows if r.runway_hours is not None]
    assert runways == sorted(runways, reverse=True)                            # the warning only gets more urgent
    # no look-ahead: truncating the future must not change any earlier row
    assert replay_series(series[:20], window=8) == rows[:20 - 7]
    lt = lead_time([r for r in rows if r.ts < ep.ts], ep.ts, runway_threshold_h=1.0)
    assert lt["runway_below"] is not None and lt["runway_below"]["lead_seconds"] > 0
    # the trend warning fires BEFORE utilization even crosses the kink: that early lead is the point of the runway signal
    assert lt["runway_below"]["lead_seconds"] > lt["above_kink"]["lead_seconds"] > 0
    with pytest.raises(ValueError):
        replay_series(series, window=3)
    assert episode_start([snap(block=i, util=0.5) for i in range(5)]) is None
