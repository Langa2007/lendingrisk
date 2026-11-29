"""Integer math that mirrors Aave v3's WadRayMath / PercentageMath / MathUtils exactly.

Python ints are unbounded, so there is no overflow handling here (the contracts revert on overflow;
real balances never get near it). All functions are pure.
"""

RAY = 10**27
HALF_RAY = RAY // 2
WAD = 10**18
PERCENT = 10**4
HALF_PERCENT = PERCENT // 2
SECONDS_PER_YEAR = 31_536_000
UINT256_MAX = 2**256 - 1
HF_NO_DEBT = UINT256_MAX  # Aave returns uint256.max when the account has no debt


def ray_mul(a: int, b: int) -> int:
    return (a * b + HALF_RAY) // RAY


def ray_div(a: int, b: int) -> int:
    return (a * RAY + b // 2) // b


def wad_div(a: int, b: int) -> int:
    return (a * WAD + b // 2) // b


def percent_mul(value: int, bps: int) -> int:
    return (value * bps + HALF_PERCENT) // PERCENT


def linear_interest(rate: int, dt: int) -> int:
    """1 + rate*dt/year (supply side)."""
    return RAY + (rate * dt) // SECONDS_PER_YEAR


def compounded_interest(rate: int, dt: int) -> int:
    """Aave's 3-term binomial approximation of (1 + rate/year)^dt (variable debt)."""
    if dt == 0:
        return RAY
    spy = SECONDS_PER_YEAR
    exp_m1 = dt - 1
    exp_m2 = dt - 2 if dt > 2 else 0
    base_pow2 = ray_mul(rate, rate) // (spy * spy)
    base_pow3 = ray_mul(base_pow2, rate) // spy
    second = (dt * exp_m1 * base_pow2) // 2
    third = (dt * exp_m1 * exp_m2 * base_pow3) // 6
    return RAY + (rate * dt) // spy + second + third


def normalized_income(liquidity_index: int, liquidity_rate: int, last_update: int, now: int) -> int:
    if now <= last_update:
        return liquidity_index
    return ray_mul(linear_interest(liquidity_rate, now - last_update), liquidity_index)


def normalized_debt(borrow_index: int, variable_rate: int, last_update: int, now: int) -> int:
    if now <= last_update:
        return borrow_index
    return ray_mul(compounded_interest(variable_rate, now - last_update), borrow_index)


def real_balance(scaled: int, normalized_index: int) -> int:
    """aToken / variable-debt-token balanceOf(): scaled * normalized index (ray, half-up)."""
    return ray_mul(scaled, normalized_index)
