"""Concentration: how much of a reserve (or of the system's debt) depends on a few accounts?

Shares are computed against the reserve's TRUE chain total, not just the accounts the indexer has seen. That makes
the top-1 share EXACT for that account, and the top-N shares and HHI LOWER BOUNDS (an un-indexed whale can only make
concentration higher). `coverage` says how much of the total the indexed accounts explain.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..aave_math import real_balance
from ..book import Book
from ..depth import CloseFactorPolicy, shocked_totals
from ..models import Account, Market


@dataclass(frozen=True)
class SideConcentration:
    holders: int
    known_total: float           # tokens (or USD) held by indexed accounts
    chain_total: float           # the reserve's true total
    coverage: float              # known_total / chain_total (capped at 1)
    top1_account: str | None
    top1_amount: float
    top1_share_total: float      # exact share of the TOTAL for the largest indexed account
    top5_share_total: float      # lower bound
    top1_share_known: float      # share among indexed accounts only
    hhi_lower_bound: float       # sum of squared shares of the total, indexed accounts only


def side_concentration(amounts: list[tuple[str, float]], chain_total: float | None = None) -> SideConcentration:
    positive = sorted(((a, x) for a, x in amounts if x > 0), key=lambda p: -p[1])
    known = sum(x for _, x in positive)
    total = chain_total if chain_total and chain_total > 0 else known
    total = max(total, known)          # indexed balances can never exceed the true total
    if not positive or total <= 0:
        return SideConcentration(0, 0.0, total, 0.0, None, 0.0, 0.0, 0.0, 0.0, 0.0)
    shares = [x / total for _, x in positive]
    return SideConcentration(
        holders=len(positive), known_total=known, chain_total=total, coverage=min(1.0, known / total),
        top1_account=positive[0][0], top1_amount=positive[0][1], top1_share_total=shares[0],
        top5_share_total=float(sum(shares[:5])), top1_share_known=positive[0][1] / known,
        hhi_lower_bound=float(sum(s * s for s in shares)))


def reserve_concentration(accounts: list[Account], market: Market, chain_totals: dict[str, tuple[float, float]]
                          ) -> dict[str, tuple[SideConcentration, SideConcentration]]:
    """Per reserve: (depositor concentration, borrower concentration) in TOKENS.
    `chain_totals[asset] = (total_supply_tokens, total_debt_tokens)` from the chain."""
    sup: dict[str, list[tuple[str, float]]] = {a: [] for a in market.assets}
    debt: dict[str, list[tuple[str, float]]] = {a: [] for a in market.assets}
    for acc in accounts:
        for p in acc.positions:
            m = market.assets.get(p.asset)
            if m is None:
                continue
            if p.scaled_supply:
                sup[p.asset].append((acc.address, real_balance(p.scaled_supply, m.norm_income) / 10**m.decimals))
            if p.scaled_debt:
                debt[p.asset].append((acc.address, real_balance(p.scaled_debt, m.norm_debt) / 10**m.decimals))
    out = {}
    for a in market.assets:
        ts, td = chain_totals.get(a, (None, None))
        out[a] = (side_concentration(sup[a], ts), side_concentration(debt[a], td))
    return out


def system_debt_concentration(book: Book, chain_total_debt_usd: float | None = None) -> SideConcentration:
    """Concentration of ALL debt (USD) across reserves, by account."""
    return side_concentration(list(zip(book.accounts, book.dsum.tolist())), chain_total_debt_usd)


# ---------------------------------------------------------------- who causes the damage in a stress scenario?
@dataclass(frozen=True)
class StressDecomposition:
    accounts: list[str]
    liquidatable_usd: np.ndarray
    repayable_usd: np.ndarray
    shortfall_usd: np.ndarray        # LOWER BOUND on bad debt: collateral value below debt, no slippage, no bonus

    def totals(self) -> dict[str, float]:
        return {"liquidatable_usd": float(self.liquidatable_usd.sum()), "repayable_usd": float(self.repayable_usd.sum()),
                "shortfall_usd": float(self.shortfall_usd.sum())}


def stress_decomposition(book: Book, asset: str, move: float, mode: str = "price",
                         policy: CloseFactorPolicy | None = None) -> StressDecomposition:
    """Per-account contribution to the same quantities `depth_curve` sums (liquidatable, repayable, shortfall)."""
    policy = policy or CloseFactorPolicy()
    num, den, craw = (x[:, 0] for x in shocked_totals(book, asset, np.array([move]), mode))
    liq = (den > 0) & (num < den)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        hf = np.where(den > 0, num / np.where(den > 0, den, 1.0), np.inf)
    cf = policy.factor(hf, craw, den)
    liq_usd = np.where(liq, den, 0.0)
    return StressDecomposition(list(book.accounts), liq_usd, liq_usd * cf, np.where(den > 0, np.maximum(0.0, den - craw), 0.0))


def top_contributors(dec: StressDecomposition, metric: str = "shortfall_usd", n: int = 10, redact: bool = False) -> dict:
    """Ranked accounts and the headline concentration of the chosen metric."""
    vals = getattr(dec, metric)
    total = float(vals.sum())
    order = np.argsort(-vals)[:n]
    rows, cum = [], 0.0
    for rank, i in enumerate(order, 1):
        if vals[i] <= 0:
            break
        cum += float(vals[i])
        a = dec.accounts[i]
        rows.append({"rank": rank, "account": (a[:6] + "…" + a[-4:]) if redact else a, "usd": float(vals[i]),
                     "share": float(vals[i]) / total if total else 0.0, "cumulative_share": cum / total if total else 0.0})
    shares = vals / total if total else vals
    return {"metric": metric, "total_usd": total, "contributors": int((vals > 0).sum()),
            "top1_share": rows[0]["share"] if rows else 0.0,
            "top5_share": rows[min(4, len(rows) - 1)]["cumulative_share"] if rows else 0.0,
            "hhi": float((shares**2).sum()) if total else 0.0, "rows": rows}
