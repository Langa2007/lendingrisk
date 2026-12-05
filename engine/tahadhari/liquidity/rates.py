"""Aave v3 interest-rate model (DefaultReserveInterestRateStrategy), as floats (annual rates as fractions).

    U = debt / (debt + cash)                      (cash = underlying held by the aToken)
    U <= optimal:  borrow = base + slope1 * U / optimal
    U >  optimal:  borrow = base + slope1 + slope2 * (U - optimal) / (1 - optimal)
    supply = borrow * U * (1 - reserve_factor)

The kink at `optimal` is deliberate: below it, rates are gentle; above it they climb steeply to pull borrowers into
repaying and depositors into supplying BEFORE liquidity runs out. Whether that actually works under a run is the
question `runs.py` and the Phase 12 simulator ask.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class RateParams:
    optimal: float           # kink, e.g. 0.80
    base: float              # rate at U = 0
    slope1: float            # added up to the kink
    slope2: float            # added from the kink to U = 1
    reserve_factor: float = 0.0

    def __post_init__(self) -> None:
        if not 0 < self.optimal < 1:
            raise ValueError("optimal usage must be strictly between 0 and 1")

    def borrow_rate(self, u: float) -> float:
        u = min(1.0, max(0.0, u))
        if u <= self.optimal:
            return self.base + self.slope1 * u / self.optimal
        return self.base + self.slope1 + self.slope2 * (u - self.optimal) / (1.0 - self.optimal)

    def supply_rate(self, u: float) -> float:
        u = min(1.0, max(0.0, u))
        return self.borrow_rate(u) * u * (1.0 - self.reserve_factor)

    @property
    def max_borrow_rate(self) -> float:
        return self.base + self.slope1 + self.slope2


def utilization(total_debt: float, cash: float) -> float:
    """Debt / (debt + cash). An empty reserve (no debt, no cash) has utilization 0."""
    denom = total_debt + cash
    return 0.0 if denom <= 0 else min(1.0, max(0.0, total_debt / denom))


def parse_rate_params_v1(optimal_ray: int, base_ray: int, slope1_ray: int, slope2_ray: int, reserve_factor_bps: int) -> RateParams:
    """DefaultReserveInterestRateStrategy (v3.0/3.1): values are ray (1e27)."""
    ray = 10**27
    return RateParams(optimal_ray / ray, base_ray / ray, slope1_ray / ray, slope2_ray / ray, reserve_factor_bps / 10_000)


def parse_rate_params_v2(optimal_bps: int, base_bps: int, slope1_bps: int, slope2_bps: int, reserve_factor_bps: int) -> RateParams:
    """DefaultReserveInterestRateStrategyV2 (newer Aave): values are basis points."""
    return RateParams(optimal_bps / 10_000, base_bps / 10_000, slope1_bps / 10_000, slope2_bps / 10_000,
                      reserve_factor_bps / 10_000)
