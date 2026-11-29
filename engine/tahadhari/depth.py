"""Liquidation depth: how much debt becomes liquidatable if an asset's price moves by X?

Modes (what moves):
  "price"            asset price falls by g: its collateral AND its debt are revalued (the realistic market move)
  "collateral_only"  only the asset's collateral value falls (debt unchanged): isolates collateral exposure
  "debt_up"          asset price RISES by g: debt in that asset grows (borrowed-asset squeeze)
An account is liquidatable when HF < 1  <=>  sum(W*m) < sum(D*m)   (no division needed).
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .book import Book

MODES = ("price", "collateral_only", "debt_up")


@dataclass(frozen=True)
class CloseFactorPolicy:
    """Aave v3 liquidation sizing. VERIFY these against the LiquidationLogic.sol of the version you monitor."""
    default: float = 0.5
    full_below_hf: float = 0.95       # CLOSE_FACTOR_HF_THRESHOLD
    full_if_position_below_usd: float = 2000.0  # v3.3+: small positions can be liquidated 100% (set 0 to disable)

    def factor(self, hf: np.ndarray, coll_usd: np.ndarray, debt_usd: np.ndarray) -> np.ndarray:
        full = (hf < self.full_below_hf) | (coll_usd < self.full_if_position_below_usd) | (
            debt_usd < self.full_if_position_below_usd)
        return np.where(full, 1.0, self.default)


@dataclass(frozen=True)
class DepthPoint:
    move: float                 # fractional price move (0.2 = 20%)
    liquidatable_debt_usd: float
    repayable_debt_usd: float   # what liquidators can actually repay in one call (close factor)
    collateral_at_risk_usd: float
    accounts: int
    total_debt_usd: float       # all debt at the shocked prices (denominator for the ratio)
    naive_shortfall_usd: float  # LOWER BOUND on bad debt: collateral < debt, zero slippage, no bonus

    @property
    def ratio(self) -> float:
        return self.liquidatable_debt_usd / self.total_debt_usd if self.total_debt_usd > 0 else 0.0


def shocked_totals(book: Book, asset: str, moves: np.ndarray, mode: str):
    """(num, den, craw): per-account, per-move LT-weighted collateral, debt and raw collateral, shape (n, G)."""
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    j = book.col(asset)
    g = np.asarray(moves, dtype=np.float64)[None, :]
    w, c, d = book.W[:, j][:, None], book.C[:, j][:, None], book.D[:, j][:, None]
    wsum, csum, dsum = book.wsum[:, None], book.csum[:, None], book.dsum[:, None]
    if mode == "price":
        return wsum - w * g, dsum - d * g, csum - c * g
    if mode == "collateral_only":
        return wsum - w * g, np.broadcast_to(dsum, (book.n, g.shape[1])), csum - c * g
    return np.broadcast_to(wsum, (book.n, g.shape[1])), dsum + d * g, np.broadcast_to(csum, (book.n, g.shape[1]))


def depth_curve(book: Book, asset: str, moves, mode: str = "price",
                policy: CloseFactorPolicy | None = None) -> list[DepthPoint]:
    policy = policy or CloseFactorPolicy()
    moves = np.asarray(moves, dtype=np.float64)
    num, den, craw = shocked_totals(book, asset, moves, mode)
    liq = (den > 0) & (num < den)
    out: list[DepthPoint] = []
    for gi, g in enumerate(moves):
        mask = liq[:, gi]
        debt, coll = den[mask, gi], craw[mask, gi]
        with np.errstate(divide="ignore", invalid="ignore"):
            hf = np.where(den[mask, gi] > 0, num[mask, gi] / den[mask, gi], np.inf)
        cf = policy.factor(hf, coll, debt)
        shortfall = np.maximum(0.0, den[:, gi] - craw[:, gi])
        out.append(DepthPoint(
            move=float(g),
            liquidatable_debt_usd=float(debt.sum()),
            repayable_debt_usd=float((debt * cf).sum()),
            collateral_at_risk_usd=float(coll.sum()),
            accounts=int(mask.sum()),
            total_debt_usd=float(den[:, gi].sum()),
            naive_shortfall_usd=float(shortfall[den[:, gi] > 0].sum()),
        ))
    return out


def exposure_by_asset(book: Book) -> list[tuple[str, float, float]]:
    """(symbol, weighted collateral USD, debt USD) per asset, largest collateral first. Picks assets worth shocking."""
    rows = [(s, float(book.W[:, k].sum()), float(book.D[:, k].sum())) for k, s in enumerate(book.symbols)]
    return sorted((r for r in rows if r[1] > 0 or r[2] > 0), key=lambda r: -r[1])


def format_depth(asset_symbol: str, mode: str, points: list[DepthPoint]) -> str:
    head = (f"Liquidation depth for {asset_symbol} ({mode})\n"
            f"{'move':>6} {'liquidatable $':>16} {'repayable $':>14} {'collateral $':>14} {'accts':>6} {'% of debt':>10} {'shortfall* $':>13}")
    lines = [head]
    for p in points:
        lines.append(f"{p.move * 100:>5.0f}% {p.liquidatable_debt_usd:>16,.0f} {p.repayable_debt_usd:>14,.0f} "
                     f"{p.collateral_at_risk_usd:>14,.0f} {p.accounts:>6} {p.ratio * 100:>9.2f}% {p.naive_shortfall_usd:>13,.0f}")
    lines.append("* lower bound on bad debt: collateral value below debt, zero slippage and no liquidation bonus (Phase 5 models the rest)")
    return "\n".join(lines)
