"""Independent cross-check of the fast depth curve.

The fast path (depth.py) uses dense float matrices. This module recomputes the SAME scenario the slow, obvious way:
shock the asset's oracle price, then run the exact integer, protocol-identical health factor for every account.
If the two disagree, one of them has a bug. Only the "price" mode is checkable this way (a real price move hits
both the asset's collateral and its debt).
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from .health import exact_account_data
from .models import Account, Market


@dataclass(frozen=True)
class ExactPoint:
    move: float
    liquidatable_debt_usd: float
    accounts: int


def shocked_market(market: Market, asset: str, move: float) -> Market:
    factor = 1.0 - move
    assets = dict(market.assets)
    assets[asset] = replace(assets[asset], price=int(assets[asset].price * factor))
    emodes = dict(market.emodes)
    for k, cat in market.emodes.items():
        if cat.price and cat.collateral_assets is None and market.assets[asset].emode_category == k:
            emodes[k] = replace(cat, price=int(cat.price * factor))   # assume the category price source tracks the asset
    return Market(market.block_number, market.ts, assets, emodes)


def exact_depth(accounts: list[Account], market: Market, asset: str, moves) -> list[ExactPoint]:
    out = []
    for g in moves:
        m = shocked_market(market, asset, float(g))
        debt = 0
        n = 0
        for a in accounts:
            d = exact_account_data(a, m)
            if d.total_debt_base > 0 and d.health_factor_wad < 10**18:
                debt += d.total_debt_base
                n += 1
        out.append(ExactPoint(float(g), debt / 1e8, n))
    return out
