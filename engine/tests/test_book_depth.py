import itertools

import numpy as np
import pytest
from helpers import USDC, WETH, WSTETH, acct, market
from hypothesis import given, settings
from hypothesis import strategies as st

from tahadhari.book import Book, build_book
from tahadhari.depth import CloseFactorPolicy, depth_curve, exposure_by_asset
from tahadhari.health import exact_account_data
from tahadhari.priority import PriorityIndex, safe_hf_bound
from tahadhari.report import distance_by_asset, distance_uniform, hf_histogram, whales


def sample_accounts():
    return [
        acct("0x01", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 10_000 * 10**6, False)]),          # HF 1.66
        acct("0x02", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 15_000 * 10**6, False)]),          # HF 1.107
        acct("0x03", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 16_000 * 10**6, False)]),          # HF 1.0375
        acct("0x04", [(WETH, 10 * 10**18, 0, True), (USDC, 0, 20_000 * 10**6, False)]),          # HF 0.83 (already liquidatable)
        acct("0x05", [(WETH, 5 * 10**18, 0, True)]),                                              # no debt
        acct("0x06", [(WSTETH, 10 * 10**18, 0, True), (WETH, 0, 9 * 10**18, False)], emode=1),   # eMode loop
    ]


def test_float_hf_agrees_with_exact_for_every_account():
    m, accts = market(), sample_accounts()
    book = build_book(accts, m)
    hf = book.hf()
    for a, h in zip(book.accounts, hf):
        exact = exact_account_data(next(x for x in accts if x.address == a), m)
        assert (np.isinf(h) and exact.hf == float("inf")) or abs(h - exact.hf) < 1e-9 * max(1, exact.hf)


def test_account_without_positions_is_skipped_and_columns_sorted():
    book = build_book([acct("0x09", [])] + sample_accounts(), market())
    assert "0x09" not in book.accounts and book.assets == sorted(book.assets)


def test_depth_curve_matches_hand_calculation():
    book = build_book(sample_accounts()[:4], market())
    # collateral-only WETH drop of 20%: accounts 0x03 (HF 1.0375*0.8=0.83) and 0x04 liquidatable; 0x02 (1.107*0.8=0.886) too
    pts = depth_curve(book, "WETH", [0.0, 0.2], mode="collateral_only")
    assert pts[0].accounts == 1 and pts[0].liquidatable_debt_usd == 20_000          # only 0x04 at 0%
    assert pts[1].accounts == 3 and pts[1].liquidatable_debt_usd == 15_000 + 16_000 + 20_000


def test_close_factor_policy():
    book = build_book(sample_accounts()[:4], market())
    pts = depth_curve(book, "WETH", [0.2], mode="collateral_only", policy=CloseFactorPolicy(full_if_position_below_usd=0))
    # HF after 20% drop: 0x02 -> 0.886, 0x03 -> 0.83, 0x04 -> 0.664. All below 0.95 => 100% repayable
    assert pts[0].repayable_debt_usd == pts[0].liquidatable_debt_usd
    pts2 = depth_curve(book, "WETH", [0.1], mode="collateral_only", policy=CloseFactorPolicy(full_if_position_below_usd=0))
    # at 10% drop: 0x03 HF 0.934 (<0.95 full), 0x04 0.747 (full), 0x02 HF 0.996 (>=0.95 -> half)
    assert pts2[0].repayable_debt_usd == pytest.approx(0.5 * 15_000 + 16_000 + 20_000)


def test_price_mode_revalues_debt_in_the_dropped_asset():
    # eMode loop: WSTETH collateral vs WETH debt. WETH price DROP helps the borrower (debt shrinks).
    book = build_book([sample_accounts()[5]], market())
    pts = depth_curve(book, "WETH", [0.0, 0.3], mode="price")
    assert pts[1].accounts <= pts[0].accounts
    up = depth_curve(book, "WETH", [0.0, 0.3], mode="debt_up")   # WETH price RISE hurts
    assert up[1].liquidatable_debt_usd >= up[0].liquidatable_debt_usd


def test_unknown_asset_and_mode_errors():
    book = build_book(sample_accounts(), market())
    with pytest.raises(KeyError):
        book.col("DOGE")
    with pytest.raises(ValueError):
        depth_curve(book, "WETH", [0.1], mode="nope")


def test_histogram_totals_and_distances():
    book = build_book(sample_accounts(), market())
    h = hf_histogram(book)
    assert sum(r["accounts"] for r in h) == int(book.with_debt().sum())
    assert abs(sum(r["debt_share"] for r in h) - 1) < 1e-12
    assert distance_uniform(2.0) == 0.5 and distance_uniform(0.9) == 0.0 and distance_uniform(float("inf")) == float("inf")


def test_whales_ordering_and_redaction():
    book = build_book(sample_accounts(), market())
    rows = whales(book, 3, redact=True)
    assert rows[0]["debt_usd"] >= rows[1]["debt_usd"] >= rows[2]["debt_usd"]
    assert "…" in rows[0]["account"] and len(rows[0]["account"]) < 20


def test_exposure_listing():
    ex = exposure_by_asset(build_book(sample_accounts(), market()))
    assert ex[0][0] in ("WETH", "WSTETH") and ex[0][1] > 0


# ---------------------------------------------------------------- property tests on random books
def random_book(draw_w, draw_d):
    n, m = draw_w.shape
    C = draw_w / 0.8
    return Book.from_arrays([f"a{k}" for k in range(m)], [f"S{k}" for k in range(m)], [f"u{i}" for i in range(n)],
                            draw_w, C, draw_d)


arrays = st.integers(1, 12).flatmap(lambda n: st.integers(2, 5).flatmap(lambda m: st.tuples(
    st.lists(st.lists(st.floats(0, 1e6, allow_nan=False), min_size=m, max_size=m), min_size=n, max_size=n),
    st.lists(st.lists(st.floats(0, 1e6, allow_nan=False), min_size=m, max_size=m), min_size=n, max_size=n))))


@settings(max_examples=150, deadline=None)
@given(arrays)
def test_prop_collateral_only_depth_is_monotone(data):
    W, D = (np.array(x) for x in data)
    book = random_book(W, D)
    pts = depth_curve(book, "S0", np.linspace(0, 1, 11), mode="collateral_only")
    liq = [p.liquidatable_debt_usd for p in pts]
    assert all(b >= a - 1e-6 for a, b in itertools.pairwise(liq))      # a bigger drop never un-liquidates anyone


@settings(max_examples=150, deadline=None)
@given(arrays, st.floats(0.0, 0.9))
def test_prop_hf_monotone_in_collateral_price(data, drop):
    W, D = (np.array(x) for x in data)
    book = random_book(W, D)
    base = book.hf()
    # collateral-only shock: scale only that asset's weighted collateral
    shocked = book.wsum - book.W[:, 0] * drop
    mask = book.dsum > 0
    with np.errstate(over="ignore"):   # hypothesis likes denormal denominators
        hf2 = shocked[mask] / book.dsum[mask]
    assert np.all(hf2 <= base[mask] + 1e-9)


@settings(max_examples=200, deadline=None)
@given(arrays)
def test_prop_closed_form_distance_is_the_exact_liquidation_boundary(data):
    W, D = (np.array(x) for x in data)
    book = random_book(W, D)
    for i in range(book.n):
        for sym, g in distance_by_asset(book, i).items():
            if book.wsum[i] <= book.dsum[i]:
                continue                                          # already liquidatable: distance 0
            k = book.symbols.index(sym)
            if g <= 0 or g >= 1:
                continue
            for factor, expect_liq in ((0.999, False), (1.001, True)):
                gg = min(1.0, g * factor)
                if gg == g:
                    continue
                num = book.wsum[i] - book.W[i, k] * gg
                assert (num < book.dsum[i]) == expect_liq or abs(num - book.dsum[i]) < 1e-6 * max(1.0, book.dsum[i])


@settings(max_examples=200, deadline=None)
@given(arrays, st.floats(0.0, 0.5), st.randoms(use_true_random=False))
def test_prop_priority_bound_is_sound(data, m, rnd):
    W, D = (np.array(x) for x in data)
    book = random_book(W, D)
    hf = book.hf()
    safe = np.isfinite(hf) & (hf >= safe_hf_bound(m))
    mult = np.array([1 + rnd.uniform(-m, m) for _ in range(book.m)])
    hf2 = book.hf(mult)
    assert np.all(hf2[safe] >= 1 - 1e-9)                          # provably-safe accounts never cross HF=1
    cand = PriorityIndex(hf).candidates(m)
    assert set(np.flatnonzero(np.isfinite(hf) & (hf2 < 1 - 1e-9))) <= set(cand.tolist())


def test_priority_tiers_and_nearest():
    idx = PriorityIndex(np.array([0.9, 1.02, 1.2, 2.0, np.inf]))
    t = idx.tiers()
    assert t["liquidatable"] == 1 and t["critical"] == 1 and t["watch"] == 1 and t["normal"] == 1
    assert idx.nearest(2).tolist() == [0, 1]
