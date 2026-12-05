"""Trend estimation: ordinary least squares and the robust Theil-Sen slope, plus 'time until a threshold'."""
from __future__ import annotations

import statistics


def ols(ts: list[float], vs: list[float]) -> tuple[float, float, float]:
    """(slope, intercept, residual_std). Needs >= 2 points with distinct times."""
    n = len(ts)
    if n < 2 or n != len(vs):
        raise ValueError("need at least two (t, value) pairs")
    mt, mv = statistics.fmean(ts), statistics.fmean(vs)
    sxx = sum((t - mt) ** 2 for t in ts)
    if sxx == 0:
        raise ValueError("all timestamps are identical")
    slope = sum((t - mt) * (v - mv) for t, v in zip(ts, vs)) / sxx
    intercept = mv - slope * mt
    resid = [v - (intercept + slope * t) for t, v in zip(ts, vs)]
    return slope, intercept, (statistics.pstdev(resid) if n > 2 else 0.0)


def theil_sen(ts: list[float], vs: list[float], max_points: int = 120) -> float:
    """Median of all pairwise slopes: robust to outliers (one bad snapshot does not move it). Subsamples long series."""
    if len(ts) != len(vs) or len(ts) < 2:
        raise ValueError("need at least two (t, value) pairs")
    if len(ts) > max_points:
        step = len(ts) / max_points
        idx = [int(i * step) for i in range(max_points)]
        ts, vs = [ts[i] for i in idx], [vs[i] for i in idx]
    slopes = [(vs[j] - vs[i]) / (ts[j] - ts[i]) for i in range(len(ts)) for j in range(i + 1, len(ts)) if ts[j] != ts[i]]
    if not slopes:
        raise ValueError("all timestamps are identical")
    return float(statistics.median(slopes))


def hours_until(current: float, slope_per_second: float, threshold: float) -> float | None:
    """Hours until a series at `current`, moving at `slope_per_second`, reaches `threshold`.
    0 if already beyond it in the direction of travel; None if it is moving away from (or not toward) the threshold."""
    gap = threshold - current
    if gap == 0:
        return 0.0
    if slope_per_second == 0 or (gap > 0) != (slope_per_second > 0):
        return None
    return gap / slope_per_second / 3600.0


def hours_until_at_or_above(current: float, slope_per_second: float, level: float) -> float | None:
    """Hours until a series reaches AT LEAST `level`: 0.0 if it is already there, None if it is flat or falling.
    (Use this for 'time until utilization is full'; `hours_until` is the direction-agnostic version.)"""
    if current >= level:
        return 0.0
    if slope_per_second <= 0:
        return None
    return (level - current) / slope_per_second / 3600.0
