"""Replay: would the run-risk signals have risen BEFORE a high-utilization episode?

Given consecutive snapshots of one reserve (from `liquidity snapshot` over time, or `liquidity backfill` over a
historical block range on an archive node), recompute the trend features at each point using only the data available
THEN (a rolling window), so there is no look-ahead. Depositor concentration is not known historically, so the score here
is PARTIAL (utilization + runway only); the live `status` score adds whale share and cash cover.
"""
from __future__ import annotations

from dataclasses import dataclass

from .runs import ramp
from .snapshot import ReserveLiquidity
from .status import FULL_UTIL, series_features


@dataclass(frozen=True)
class ReplayRow:
    block_number: int
    ts: int
    util: float
    slope_per_hour: float | None
    runway_hours: float | None
    z: float | None
    cusum: bool
    score_partial: float
    above_kink: bool


def replay_series(series: list[ReserveLiquidity], window: int = 8) -> list[ReplayRow]:
    """One row per snapshot from index `window-1` on, each using only the last `window` snapshots."""
    if window < 4:
        raise ValueError("window must be >= 4 (trend and z-score need at least four points)")
    rows = []
    for i in range(window - 1, len(series)):
        w = series[i - window + 1: i + 1]
        cur = w[-1]
        f = series_features(w)
        kink = cur.params.optimal if cur.params else 0.9
        score = ramp(cur.util, kink, 1.0, 35.0)
        if f["runway_hours"] is not None:
            score += ramp(72.0 - f["runway_hours"], 0.0, 66.0, 15.0)
        rows.append(ReplayRow(cur.block_number, cur.ts, cur.util, f["slope_per_hour"], f["runway_hours"], f["z"], f["cusum"],
                              min(50.0, score), cur.util > kink))
    return rows


def episode_start(series: list[ReserveLiquidity], level: float = FULL_UTIL) -> ReserveLiquidity | None:
    """First snapshot at or above `level` utilization: the 'episode' a warning should precede."""
    return next((r for r in series if r.util >= level), None)


def lead_time(rows: list[ReplayRow], episode_ts: int, runway_threshold_h: float) -> dict:
    """When did each signal first fire, and how long before the episode?"""
    def first(pred):
        r = next((x for x in rows if pred(x)), None)
        return None if r is None else {"block": r.block_number, "ts": r.ts, "lead_seconds": episode_ts - r.ts}
    return {"runway_below": first(lambda r: r.runway_hours is not None and r.runway_hours <= runway_threshold_h),
            "cusum_alarm": first(lambda r: r.cusum), "above_kink": first(lambda r: r.above_kink),
            "score_over_20": first(lambda r: r.score_partial >= 20.0)}
