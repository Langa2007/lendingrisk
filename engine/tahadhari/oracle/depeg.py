"""Depeg detection for pegged assets (stablecoins, liquid-staking tokens) from two angles:
what the ORACLE says and what the MARKET says. The dangerous case is the market depegging while the oracle still
reports the peg: the protocol keeps valuing the collateral at par ("masking"), so borrowers can drain real value.
"""
from __future__ import annotations


def peg_deviation_bps(price: float, peg: float = 1.0) -> float:
    if peg <= 0:
        raise ValueError("peg must be positive")
    return (price - peg) / peg * 1e4


def classify_peg(dev_bps: float, warn_bps: float, depeg_bps: float) -> str:
    a = abs(dev_bps)
    if a >= depeg_bps:
        return "depeg"
    return "warn" if a >= warn_bps else "ok"


def masking(oracle_state: str, market_state: str) -> bool:
    """Market is off its peg (warn or depeg) while the oracle still sits at the peg (ok)."""
    return oracle_state == "ok" and market_state in ("warn", "depeg")
