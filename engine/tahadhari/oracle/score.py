"""Per-feed health score 0-100 with a transparent breakdown (every penalty is listed; nothing is a black box)."""
from __future__ import annotations

MAX_PENALTY = {"staleness": 60.0, "deviation": 25.0, "peg": 30.0, "masking": 40.0, "invalid": 100.0, "sequencer": 100.0}


def ramp(x: float, lo: float, hi: float, max_penalty: float) -> float:
    """0 at or below `lo`, `max_penalty` at or above `hi`, linear in between."""
    if hi <= lo:
        return max_penalty if x >= hi else 0.0
    return max_penalty * min(1.0, max(0.0, (x - lo) / (hi - lo)))


def health_score(
    staleness_ratio: float | None,
    late_at: float,
    dead_at: float,
    deviation_bps: float | None,
    deviation_threshold_bps: float,
    lag_factor: float,
    peg_state: str,
    masking: bool,
    invalid: bool,
    sequencer_state: str,
) -> tuple[float, dict[str, float]]:
    pen: dict[str, float] = {}
    if invalid:
        pen["invalid"] = MAX_PENALTY["invalid"]
    if staleness_ratio is not None:
        pen["staleness"] = ramp(staleness_ratio, late_at, dead_at, MAX_PENALTY["staleness"])
    if deviation_bps is not None:
        pen["deviation"] = ramp(abs(deviation_bps), deviation_threshold_bps, lag_factor * deviation_threshold_bps,
                                MAX_PENALTY["deviation"])
    if peg_state == "warn":
        pen["peg"] = MAX_PENALTY["peg"] / 2
    elif peg_state == "depeg":
        pen["peg"] = MAX_PENALTY["peg"]
    if masking:
        pen["masking"] = MAX_PENALTY["masking"]
    if sequencer_state == "down":
        pen["sequencer"] = MAX_PENALTY["sequencer"]
    elif sequencer_state == "grace":
        pen["sequencer"] = 50.0
    score = max(0.0, 100.0 - sum(pen.values()))
    return score, {k: v for k, v in pen.items() if v > 0}
