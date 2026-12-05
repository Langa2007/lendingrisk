"""Run risk: what if depositors want their money back?

A "run" on a lending pool is limited by CASH: borrowed funds are not in the vault. Withdrawals can only be paid from
cash, so a run that exceeds it leaves some depositors unable to exit until borrowers repay (utilization 100%).
All amounts here are in ONE consistent unit (tokens or USD) chosen by the caller.
"""
from __future__ import annotations

from dataclasses import dataclass

from .rates import RateParams, utilization


@dataclass(frozen=True)
class RunResult:
    requested: float
    withdrawable: float       # what the pool can actually pay out now
    stuck: float              # requested but unpayable (depositors who cannot exit)
    util_before: float
    util_after: float
    cash_after: float
    borrow_rate_after: float
    supply_rate_after: float

    @property
    def fulfilled_fraction(self) -> float:
        return 1.0 if self.requested <= 0 else self.withdrawable / self.requested


def withdrawal_scenario(total_debt: float, cash: float, requested: float, params: RateParams) -> RunResult:
    """Everyone in `requested` withdraws at once: cash pays what it can; the rest is stuck. Rates are recomputed at
    the new utilization (the model's automatic defence, which only helps if borrowers/depositors respond)."""
    if requested < 0:
        raise ValueError("requested must be >= 0")
    paid = min(requested, max(cash, 0.0))
    cash_after = max(cash, 0.0) - paid
    u0, u1 = utilization(total_debt, cash), utilization(total_debt, cash_after)
    return RunResult(requested, paid, requested - paid, u0, u1, cash_after, params.borrow_rate(u1), params.supply_rate(u1))


def withdrawal_capacity(cash: float, total_supply: float) -> float:
    """Fraction of all deposits that could leave immediately: cash / supply."""
    return 0.0 if total_supply <= 0 else min(1.0, max(0.0, cash / total_supply))


def ramp(x: float, lo: float, hi: float, max_penalty: float) -> float:
    if hi <= lo:
        return max_penalty if x >= hi else 0.0
    return max_penalty * min(1.0, max(0.0, (x - lo) / (hi - lo)))


def run_score(util: float, kink: float, top1_share: float, top5_share: float, top1_amount: float, cash: float,
              runway_hours: float | None) -> tuple[float, dict[str, float]]:
    """Run-risk score 0-100 (higher = more fragile) with a full breakdown. NOT a calibrated probability: Phase 9
    backtests are what turn it into one. Components (max points):

      utilization above the kink          35   ramp from kink to 100%
      whale deposit share                 25   top-1 share of TOTAL supply (5% -> 30%) + top-5 (20% -> 60%)
      cash cover of the top depositor     25   top depositor's balance / cash: 0.25 -> 1.0 (>cash = full)
      runway to full utilization          15   72 h or more = 0 points; 6 h or less = full

    Shares are of the reserve's TRUE total (chain), so with partial indexer coverage they are lower bounds.
    """
    pen: dict[str, float] = {}
    pen["utilization"] = ramp(util, kink, 1.0, 35.0)
    pen["whale_share"] = ramp(top1_share, 0.05, 0.30, 15.0) + ramp(top5_share, 0.20, 0.60, 10.0)
    if cash <= 0:
        pen["cash_cover"] = 25.0
    else:
        pen["cash_cover"] = ramp(top1_amount / cash, 0.25, 1.0, 25.0)
    if runway_hours is not None:
        pen["runway"] = ramp(72.0 - runway_hours, 0.0, 66.0, 15.0)
    pen = {k: round(v, 6) for k, v in pen.items() if v > 0}
    return min(100.0, sum(pen.values())), pen
