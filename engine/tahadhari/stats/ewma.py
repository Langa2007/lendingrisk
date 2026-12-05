"""Exponentially weighted moving average, variance and a z-score against that baseline."""
from __future__ import annotations

import math


def ewma(values: list[float], alpha: float = 0.3) -> list[float]:
    """s_0 = x_0;  s_t = alpha*x_t + (1-alpha)*s_{t-1}."""
    if not 0 < alpha <= 1:
        raise ValueError("alpha must be in (0, 1]")
    out: list[float] = []
    for i, x in enumerate(values):
        out.append(x if i == 0 else alpha * x + (1 - alpha) * out[-1])
    return out


def ewma_mean_std(values: list[float], alpha: float = 0.3) -> tuple[float, float]:
    """EW mean and standard deviation of `values` (exponentially weighted variance, West's recurrence)."""
    if not values:
        raise ValueError("need at least one value")
    mean, var = values[0], 0.0
    for x in values[1:]:
        diff = x - mean
        incr = alpha * diff
        mean += incr
        var = (1 - alpha) * (var + diff * incr)
    return mean, math.sqrt(max(var, 0.0))


def ewma_zscore(values: list[float], alpha: float = 0.3, min_std: float = 1e-12, clip: float = 100.0) -> float | None:
    """z-score of the LAST value against the EW baseline built from all the previous ones (None if < 4 points),
    clipped to +-`clip` (against a perfectly flat baseline the raw value is astronomically large and says nothing more).

    A z far from 0 means "this is unusual compared with recent history"; it is a screening signal, not a probability.
    """
    if len(values) < 4:
        return None
    mean, std = ewma_mean_std(values[:-1], alpha)
    z = (values[-1] - mean) / max(std, min_std)
    return max(-clip, min(clip, z))
