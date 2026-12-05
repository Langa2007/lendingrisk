"""Parameter-change detection: governance can change LTV, thresholds, caps, status flags and the rate curve at any time.
We diff consecutive snapshots (no event decoding needed) and report every changed field."""
from __future__ import annotations

import math
from dataclasses import dataclass

from .snapshot import ReserveLiquidity

TRACKED = ("ltv", "liq_threshold", "liq_bonus", "supply_cap", "borrow_cap", "is_active", "is_frozen", "is_paused",
           "optimal_usage", "base_rate", "slope1", "slope2", "reserve_factor")


@dataclass(frozen=True)
class ParamChange:
    asset: str
    symbol: str
    field: str
    old: str
    new: str
    block_number: int


def _fields(r: ReserveLiquidity) -> dict[str, object]:
    p = r.params
    return {"ltv": r.ltv, "liq_threshold": r.liq_threshold, "liq_bonus": r.liq_bonus, "supply_cap": r.supply_cap,
            "borrow_cap": r.borrow_cap, "is_active": r.is_active, "is_frozen": r.is_frozen, "is_paused": r.is_paused,
            "optimal_usage": p.optimal if p else None, "base_rate": p.base if p else None,
            "slope1": p.slope1 if p else None, "slope2": p.slope2 if p else None,
            "reserve_factor": p.reserve_factor if p else None}


def _same(a: object, b: object) -> bool:
    if isinstance(a, float) and isinstance(b, float):
        return math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12)
    return a == b


def diff_params(old: ReserveLiquidity, new: ReserveLiquidity) -> list[ParamChange]:
    """Every tracked field that differs between two snapshots of the SAME reserve."""
    if old.asset != new.asset:
        raise ValueError("snapshots are for different reserves")
    fo, fn = _fields(old), _fields(new)
    def show(v: object) -> str:
        return repr(round(v, 10)) if isinstance(v, float) else str(v)

    return [ParamChange(new.asset, new.symbol, k, show(fo[k]), show(fn[k]), new.block_number)
            for k in TRACKED if not _same(fo[k], fn[k])]
