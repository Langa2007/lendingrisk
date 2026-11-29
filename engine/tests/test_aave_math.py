from tahadhari.aave_math import (
    HF_NO_DEBT,
    RAY,
    WAD,
    compounded_interest,
    linear_interest,
    normalized_debt,
    normalized_income,
    percent_mul,
    ray_div,
    ray_mul,
    real_balance,
    wad_div,
)


def test_ray_mul_rounds_half_up():
    assert ray_mul(1, RAY // 2) == 1          # 0.5 rounds up to 1
    assert ray_mul(1, RAY // 2 - 1) == 0
    assert ray_mul(10**18, RAY) == 10**18


def test_ray_div_and_wad_div_round_half_up():
    assert ray_div(1, 2 * RAY) == 1           # 0.5 -> 1
    assert wad_div(1, 2 * WAD) == 1
    assert wad_div(3 * WAD, 2 * WAD) == 3 * WAD // 2


def test_percent_mul():
    assert percent_mul(1_000_000, 8300) == 830_000
    assert percent_mul(1, 5000) == 1          # 0.5 rounds up


def test_zero_elapsed_keeps_index():
    assert normalized_income(2 * RAY, RAY // 20, 100, 100) == 2 * RAY
    assert normalized_debt(2 * RAY, RAY // 20, 100, 100) == 2 * RAY
    assert compounded_interest(RAY // 20, 0) == RAY


def test_linear_one_year_5pct():
    assert linear_interest(RAY * 5 // 100, 31_536_000) == RAY + RAY * 5 // 100


def test_compounded_matches_aave_three_term_series():
    got = compounded_interest(RAY * 5 // 100, 31_536_000) / RAY
    assert abs(got - 1.0512708) < 1e-5        # Aave truncates the tiny cubic term; faithful, not ideal
    assert got >= linear_interest(RAY * 5 // 100, 31_536_000) / RAY


def test_real_balance_grows_with_index():
    assert real_balance(10**18, RAY) == 10**18
    assert real_balance(10**18, RAY * 11 // 10) == 11 * 10**17


def test_hf_no_debt_sentinel_is_uint_max():
    assert HF_NO_DEBT == 2**256 - 1
