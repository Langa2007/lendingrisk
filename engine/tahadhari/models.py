"""Plain data models. Addresses are lowercase 0x-hex strings; money is integers in native units."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class AssetParams:
    asset: str
    symbol: str
    decimals: int
    ltv: int                 # basis points
    liq_threshold: int       # basis points (8300 = 83%)
    liq_bonus: int           # basis points incl. 100%: 10500 = 5% bonus
    price: int               # USD with 8 decimals (Aave base currency)
    norm_income: int         # ray: aToken balance = scaled * norm_income
    norm_debt: int           # ray: debt balance   = scaled * norm_debt
    emode_category: int = 0  # v3.0/3.1: the single eMode category this asset belongs to
    active: bool = True
    frozen: bool = False


@dataclass(frozen=True)
class EModeCategory:
    category: int
    ltv: int
    liq_threshold: int
    liq_bonus: int
    label: str = ""
    # v3.0/3.1: price of the category's price source (8 decimals) used for every asset in the category
    price: int | None = None
    # v3.2+: explicit set of collateral assets (bitmap). None => use AssetParams.emode_category (legacy).
    collateral_assets: frozenset[str] | None = None


@dataclass
class Market:
    """Reference data at one block: everything needed to turn scaled balances into USD."""
    block_number: int
    ts: int
    assets: dict[str, AssetParams]
    emodes: dict[int, EModeCategory] = field(default_factory=dict)


@dataclass(frozen=True)
class PositionRow:
    asset: str
    scaled_supply: int
    scaled_debt: int
    collateral_enabled: bool


@dataclass
class Account:
    address: str
    emode: int = 0
    positions: list[PositionRow] = field(default_factory=list)


@dataclass(frozen=True)
class AccountData:
    """What Pool.getUserAccountData returns (base currency = USD with 8 decimals)."""
    total_collateral_base: int
    total_debt_base: int
    avg_liq_threshold_bps: int
    health_factor_wad: int

    @property
    def hf(self) -> float:
        return float("inf") if self.total_debt_base == 0 else self.health_factor_wad / 1e18
