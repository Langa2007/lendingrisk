"""Two-sided CUSUM: detects SMALL, PERSISTENT shifts that a single-point z-score misses (slow drift in utilization)."""
from __future__ import annotations

import statistics
from dataclasses import dataclass, field


@dataclass
class CusumResult:
    s_pos: list[float] = field(default_factory=list)
    s_neg: list[float] = field(default_factory=list)
    up_alarms: list[int] = field(default_factory=list)      # indices where the upward statistic crossed h
    down_alarms: list[int] = field(default_factory=list)

    @property
    def alarmed(self) -> bool:
        return bool(self.up_alarms or self.down_alarms)


def cusum(values: list[float], baseline_n: int | None = None, k: float = 0.5, h: float = 5.0,
          std_floor: float = 1e-9) -> CusumResult:
    """Standardise by the baseline (first `baseline_n` points: mean and std), then accumulate
    s+ = max(0, s+ + z - k) and s- = max(0, s- - z - k); alarm when either exceeds h (then reset).

    k (allowance) is in baseline standard deviations: shifts smaller than ~k sigma are ignored; h sets how much
    accumulated evidence is required. k = 0.5, h = 5 detects a 1-sigma shift in about 10 samples.
    """
    res = CusumResult()
    n = len(values)
    if n < 4:
        return res
    b = baseline_n if baseline_n is not None else max(3, min(10, n // 2))
    base = values[:b]
    mu = statistics.fmean(base)
    sd = max(statistics.pstdev(base), std_floor * (abs(mu) + 1.0))
    sp = sn = 0.0
    for i, x in enumerate(values):
        z = (x - mu) / sd
        sp = max(0.0, sp + z - k)
        sn = max(0.0, sn - z - k)
        res.s_pos.append(sp)
        res.s_neg.append(sn)
        if i >= b:     # never alarm inside the baseline window itself
            if sp > h:
                res.up_alarms.append(i)
                sp = 0.0
            if sn > h:
                res.down_alarms.append(i)
                sn = 0.0
    return res
