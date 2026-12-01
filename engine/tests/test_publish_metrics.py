from helpers import market
from test_book_depth import sample_accounts

from tahadhari.book import build_book
from tahadhari.depth import CloseFactorPolicy
from tahadhari.publish import compute_metrics
from tahadhari.settings import Settings


def metrics():
    return compute_metrics(build_book(sample_accounts(), market()), CloseFactorPolicy())


def test_expected_metric_families_exist():
    names = {m["metric"] for m in metrics()}
    assert {"health.total_debt_usd", "health.accounts_by_tier", "health.debt_share_by_hf_bin",
            "concentration.top1_debt_share", "concentration.hhi_debt", "depth.liquidatable_debt_usd",
            "depth.liquidatable_debt_ratio", "depth.repayable_debt_usd", "depth.naive_shortfall_usd"} <= names


def test_ratios_are_ratios_and_values_are_finite():
    import math
    for m in metrics():
        assert math.isfinite(m["value"]), m
        if m["unit"] == "ratio":
            assert -1e-9 <= m["value"] <= 1 + 1e-9, m


def test_hf_bins_shares_sum_to_one():
    shares = [m["value"] for m in metrics() if m["metric"] == "health.debt_share_by_hf_bin"]
    assert abs(sum(shares) - 1) < 1e-9


def test_assumptions_hash_changes_when_policy_changes_and_is_stable_otherwise():
    a, b = Settings(), Settings()
    assert a.assumptions_hash() == b.assumptions_hash()
    b.close_factor = CloseFactorPolicy(default=1.0)
    assert a.assumptions_hash() != b.assumptions_hash()


def test_oracle_metrics_cover_state_score_deviation_and_flags():
    from tahadhari.oracle.cli import metrics_from
    from tahadhari.oracle.monitor import FeedStatus
    s = FeedStatus("USDC/USD", "0xf", "price", "ok", 12.0, 0.2, 1.0, 0.88, 1363.6, "lag", 0.0, -1200.0,
                   ["oracle_lag", "masking_depeg"], 35.0, {"masking": 40.0})
    names = {(m["metric"], tuple(sorted(m["params"].items()))) for m in metrics_from([s])}
    assert ("oracle.health_score", (("feed", "USDC/USD"),)) in names
    assert ("oracle.flag", (("feed", "USDC/USD"), ("flag", "masking_depeg"))) in names
    assert ("oracle.deviation_bps", (("feed", "USDC/USD"),)) in names
    seq = FeedStatus("SEQUENCER", "0xs", "sequencer", "down", 5.0, None, None, flags=["sequencer_down"], health=0.0)
    assert any(m["metric"] == "oracle.sequencer_up" and m["value"] == 0.0 for m in metrics_from([seq]))
