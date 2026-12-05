"""One reserve's liquidity state at one block (everything read from the chain), plus consistency checks."""
from __future__ import annotations

from dataclasses import dataclass

from .rates import RateParams, utilization


@dataclass(frozen=True)
class ReserveLiquidity:
    asset: str
    symbol: str
    decimals: int
    block_number: int
    ts: int
    total_supply: int            # aToken total supply (token units, incl. interest)
    total_debt: int              # variable debt (+ stable, if any), token units
    cash: int                    # underlying held by the aToken: what can be withdrawn right now
    supply_cap: int              # WHOLE tokens; 0 = no cap
    borrow_cap: int              # WHOLE tokens; 0 = no cap
    borrow_rate_onchain: float   # annual fraction as stored by the protocol at its last update
    supply_rate_onchain: float
    params: RateParams | None    # None when the strategy could not be read
    rate_model: str              # "v1" | "v2" | "unknown"
    ltv: int
    liq_threshold: int
    liq_bonus: int
    is_active: bool = True
    is_frozen: bool = False
    is_paused: bool = False

    def tokens(self, amount: int) -> float:
        return amount / 10**self.decimals

    @property
    def util(self) -> float:
        return utilization(self.total_debt, self.cash)

    @property
    def withdrawal_capacity(self) -> float:
        """Fraction of all deposits that could leave right now."""
        return 0.0 if self.total_supply <= 0 else min(1.0, self.cash / self.total_supply)

    @property
    def supply_cap_usage(self) -> float | None:
        return self.tokens(self.total_supply) / self.supply_cap if self.supply_cap > 0 else None

    @property
    def borrow_cap_usage(self) -> float | None:
        return self.tokens(self.total_debt) / self.borrow_cap if self.borrow_cap > 0 else None

    @property
    def model_borrow_rate(self) -> float | None:
        return self.params.borrow_rate(self.util) if self.params else None

    @property
    def model_supply_rate(self) -> float | None:
        return self.params.supply_rate(self.util) if self.params else None


def check_rate_model(rl: ReserveLiquidity, tol_rel: float = 0.02, tol_abs: float = 0.0005) -> tuple[bool, float | None, float, float | None]:
    """Golden check: does OUR formula, given the strategy parameters we read, reproduce the borrow rate the protocol
    reports? Returns (ok, model_rate, onchain_rate, relative_error).

    The protocol stores the rate computed at its LAST state change; utilization drifts a little with accrued interest
    since then, hence the tolerance (2% relative or 5 bps absolute, whichever is looser). A real mismatch means the
    parameters were read wrongly (wrong strategy version / units): the numbers derived from them cannot be trusted."""
    model = rl.model_borrow_rate
    if model is None:
        return False, None, rl.borrow_rate_onchain, None
    err = abs(model - rl.borrow_rate_onchain)
    rel = err / rl.borrow_rate_onchain if rl.borrow_rate_onchain > 0 else None
    return (err <= tol_abs or (rel is not None and rel <= tol_rel)), model, rl.borrow_rate_onchain, rel
