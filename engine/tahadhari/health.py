"""Health factor: exact (protocol-identical) calculation, plus helpers for reports."""
from __future__ import annotations

from .aave_math import HF_NO_DEBT, percent_mul, real_balance, wad_div
from .models import Account, AccountData, Market


def lt_and_price(market: Market, asset: str, emode: int, *, side: str) -> tuple[int, int]:
    """Liquidation threshold (bps) and price (8 dec) Aave applies to `asset` for a user in `emode`.

    side = "collateral" | "debt". Legacy (v3.0/3.1) eMode: if the asset is in the user's category, its LT is the
    category LT and its price is the category price source (when set), for BOTH sides. Bitmap (v3.2+) eMode: the
    category LT applies only to collateral assets in the category's bitmap; prices come from the normal oracle.
    """
    p = market.assets[asset]
    lt, price = p.liq_threshold, p.price
    cat = market.emodes.get(emode) if emode else None
    if cat is not None:
        if cat.collateral_assets is not None:  # v3.2+ bitmap strategy
            if side == "collateral" and asset in cat.collateral_assets:
                lt = cat.liq_threshold
        elif p.emode_category == emode:        # v3.0 / v3.1 strategy
            lt = cat.liq_threshold
            if cat.price:
                price = cat.price
    return lt, price


def exact_account_data(account: Account, market: Market) -> AccountData:
    """Port of GenericLogic.calculateUserAccountData (integer-exact, same rounding)."""
    total_coll = total_debt = lt_acc = 0
    for pos in account.positions:
        p = market.assets[pos.asset]
        unit = 10**p.decimals
        if pos.scaled_supply and pos.collateral_enabled:
            lt, price = lt_and_price(market, pos.asset, account.emode, side="collateral")
            if lt != 0:
                base = price * real_balance(pos.scaled_supply, p.norm_income) // unit
                total_coll += base
                lt_acc += base * lt
        if pos.scaled_debt:
            _, price = lt_and_price(market, pos.asset, account.emode, side="debt")
            total_debt += price * real_balance(pos.scaled_debt, p.norm_debt) // unit
    avg_lt = lt_acc // total_coll if total_coll else 0
    hf = HF_NO_DEBT if total_debt == 0 else wad_div(percent_mul(total_coll, avg_lt), total_debt)
    return AccountData(total_coll, total_debt, avg_lt, hf)
