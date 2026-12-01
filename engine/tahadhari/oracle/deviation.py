"""Deviation: how far is the oracle price from the market?

Chainlink deliberately waits until the market has moved `deviation_bps` before updating, so a gap up to that size is
NORMAL. What matters is a gap well beyond it (the feed is lagging) or a gap that persists.
"""
from __future__ import annotations

from dataclasses import dataclass


def deviation_bps(oracle: float, reference: float) -> float:
    """Signed (oracle - reference) / reference in basis points. Positive: the oracle is HIGHER than the market."""
    if reference <= 0:
        raise ValueError("reference price must be positive")
    return (oracle - reference) / reference * 1e4


@dataclass(frozen=True)
class DeviationPolicy:
    lag_factor: float = 3.0   # |deviation| above lag_factor x the feed's own threshold => "oracle_lag"


def classify_deviation(dev_bps: float, threshold_bps: float, policy: DeviationPolicy | None = None) -> str:
    """ok (within the feed's normal band) | drift (beyond it) | lag (far beyond it)."""
    policy = policy or DeviationPolicy()
    a = abs(dev_bps)
    if a <= threshold_bps:
        return "ok"
    return "drift" if a <= policy.lag_factor * threshold_bps else "lag"


def persistent_breach(samples: list[tuple[int, float]], threshold_bps: float, min_seconds: int, now: int) -> bool:
    """True if EVERY sample in the last `min_seconds` has |deviation| > threshold (and we have coverage of that window).

    `samples` = [(unix_ts, deviation_bps), ...] in any order.
    """
    window = [(t, d) for t, d in samples if t >= now - min_seconds]
    if not window:
        return False
    oldest = min(t for t, _ in window)
    covers = oldest <= now - min_seconds + max(1, min_seconds // 10)   # data reaches (almost) the window start
    return covers and all(abs(d) > threshold_bps for _, d in window)
