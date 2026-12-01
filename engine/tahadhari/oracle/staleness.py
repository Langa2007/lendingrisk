"""Staleness: how old is the last update relative to the feed's heartbeat?

Chainlink feeds update when the price moves by the deviation threshold OR when the heartbeat expires, whichever comes
first. So an update older than the heartbeat means the feed stopped doing its job. (The heartbeat is NOT readable
on-chain: it comes from config/feeds.yaml, verified against data.chain.link, and `estimate_heartbeat` cross-checks it
against the update history we recorded.)
"""
from __future__ import annotations

import statistics
from dataclasses import dataclass


@dataclass(frozen=True)
class StalenessPolicy:
    late_at: float = 1.0    # age/heartbeat above this  -> "late"
    stale_at: float = 1.5   # ... above this            -> "stale"  (alert-worthy)
    dead_at: float = 3.0    # ... above this            -> "dead"   (feed has stopped)


STATE_RANK = {"ok": 0, "late": 1, "stale": 2, "dead": 3}


def classify(age_s: float, heartbeat_s: float, policy: StalenessPolicy | None = None) -> tuple[float, str]:
    """(ratio, state) for an update `age_s` seconds old on a feed with heartbeat `heartbeat_s`."""
    policy = policy or StalenessPolicy()
    if heartbeat_s <= 0:
        raise ValueError("heartbeat_s must be positive")
    ratio = max(0.0, age_s) / heartbeat_s
    if ratio <= policy.late_at:
        return ratio, "ok"
    if ratio <= policy.stale_at:
        return ratio, "late"
    if ratio <= policy.dead_at:
        return ratio, "stale"
    return ratio, "dead"


def estimate_heartbeat(updates: list[tuple[int, float]], deviation_bps: float, min_samples: int = 3) -> float | None:
    """Estimate the real heartbeat from history: the typical gap between updates that were NOT triggered by a price
    move (|change| < half the deviation threshold, so they must have been heartbeat updates).

    `updates` = [(updated_at_unix, price), ...] oldest first. Returns None when there is not enough data.
    """
    gaps = []
    for (t0, p0), (t1, p1) in zip(updates, updates[1:]):
        if p0 > 0 and abs(p1 - p0) / p0 * 1e4 < deviation_bps / 2 and t1 > t0:
            gaps.append(t1 - t0)
    if len(gaps) < min_samples:
        return None
    return float(statistics.median(gaps))


def gap_stats(updates: list[tuple[int, float]]) -> dict[str, float]:
    """Update-regularity summary over the recorded history."""
    ts = [t for t, _ in updates]
    gaps = [b - a for a, b in zip(ts, ts[1:]) if b > a]
    if not gaps:
        return {"updates": float(len(ts)), "max_gap_s": 0.0, "median_gap_s": 0.0}
    return {"updates": float(len(ts)), "max_gap_s": float(max(gaps)), "median_gap_s": float(statistics.median(gaps))}
