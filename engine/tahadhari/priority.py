"""Priority index: which accounts must be recomputed exactly after a price move, and which are provably safe?

Bound: if every collateral price may fall by up to m and every debt price rise by up to m, then
    HF' >= HF * (1 - m) / (1 + m).
So an account with HF >= (1 + m) / (1 - m) cannot become liquidatable from a move of size <= m, and can be skipped.
That turns "recompute 100,000 accounts every block" into "recompute the few hundred near the line".
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


def safe_hf_bound(max_move: float) -> float:
    if not 0 <= max_move < 1:
        raise ValueError("max_move must be in [0, 1)")
    return (1 + max_move) / (1 - max_move)


TIERS = (("critical", 1.05), ("watch", 1.25), ("normal", float("inf")))


@dataclass
class PriorityIndex:
    hf: np.ndarray  # per-account health factor (inf = no debt)

    def candidates(self, max_move: float) -> np.ndarray:
        """Indices that COULD be liquidatable after any move up to `max_move` (everyone else is provably safe)."""
        return np.flatnonzero(self.hf < safe_hf_bound(max_move))

    def tiers(self) -> dict[str, int]:
        """Counts: liquidatable (HF<1), critical [1,1.05), watch [1.05,1.25), normal (>=1.25). Debt-free accounts excluded."""
        has_debt = np.isfinite(self.hf)
        out = {"liquidatable": int((has_debt & (self.hf < 1.0)).sum())}
        lo = 1.0
        for name, hi in TIERS:
            out[name] = int((has_debt & (self.hf >= lo) & (self.hf < hi)).sum())
            lo = hi
        return out

    def nearest(self, k: int) -> np.ndarray:
        """The k accounts with debt closest to liquidation (lowest HF)."""
        finite = np.flatnonzero(np.isfinite(self.hf))
        return finite[np.argsort(self.hf[finite])[:k]]
