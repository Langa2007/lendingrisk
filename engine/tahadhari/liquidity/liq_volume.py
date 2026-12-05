"""Liquidation volume features: bucket recorded liquidations by hour and flag unusual hours."""
from __future__ import annotations

from ..stats.cusum import cusum
from ..stats.ewma import ewma_zscore


def hourly_buckets(rows: list[tuple[int, float]], now: int, hours: int) -> list[float]:
    """`rows` = [(unix_ts, usd)]. Returns `hours` sums, oldest first; bucket i covers (now-(hours-i)*3600, now-(hours-i-1)*3600]."""
    out = [0.0] * hours
    for ts, usd in rows:
        age = now - ts
        if age < 0 or age >= hours * 3600:
            continue
        out[hours - 1 - int(age // 3600)] += usd
    return out


def volume_features(buckets: list[float], alpha: float = 0.3) -> dict[str, float | None]:
    last = buckets[-1] if buckets else 0.0
    res = cusum(buckets) if len(buckets) >= 4 else None
    return {"last_hour_usd": last, "z": ewma_zscore(buckets, alpha),
            "cusum_alarm": 1.0 if (res and res.alarmed) else 0.0, "total_usd": float(sum(buckets))}
