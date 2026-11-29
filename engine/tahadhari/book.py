"""The Book: every account as rows of a dense USD matrix, so risk questions become vector math.

For each account i and asset k (all in USD, floats):
    W[i,k] = collateral value x liquidation threshold   (what counts toward the health factor)
    C[i,k] = raw collateral value
    D[i,k] = debt value
HF_i = sum_k W[i,k]*m_k / sum_k D[i,k]*m_k   for a vector of price multipliers m (1 = no shock).
The matrices are built from the SAME integers the exact (protocol-identical) calculation uses; the float
version only exists because it is ~1000x faster for scenarios. tests/ proves the two agree.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from .aave_math import real_balance
from .health import lt_and_price
from .models import Account, Market

BASE = 1e8  # Aave base currency: USD with 8 decimals


@dataclass
class Book:
    assets: list[str]
    symbols: list[str]
    accounts: list[str]
    emode: np.ndarray
    W: np.ndarray
    C: np.ndarray
    D: np.ndarray
    block_number: int = 0
    ts: int = 0

    def __post_init__(self) -> None:
        assert self.W.shape == self.C.shape == self.D.shape == (len(self.accounts), len(self.assets))
        self._wsum = self.W.sum(axis=1)
        self._csum = self.C.sum(axis=1)
        self._dsum = self.D.sum(axis=1)

    # ----- shape / lookup -----
    @property
    def n(self) -> int:
        return len(self.accounts)

    @property
    def m(self) -> int:
        return len(self.assets)

    def col(self, key: str) -> int:
        """Column index by address or (case-insensitive) symbol."""
        k = key.lower()
        for i, (a, s) in enumerate(zip(self.assets, self.symbols)):
            if a.lower() == k or s.lower() == k:
                return i
        raise KeyError(f"unknown asset {key!r}; known: {self.symbols}")

    @property
    def wsum(self) -> np.ndarray:
        return self._wsum

    @property
    def csum(self) -> np.ndarray:
        return self._csum

    @property
    def dsum(self) -> np.ndarray:
        return self._dsum

    # ----- health factor -----
    def hf(self, mult: np.ndarray | None = None) -> np.ndarray:
        """Health factors (inf when no debt), optionally under per-asset price multipliers."""
        if mult is None:
            num, den = self._wsum, self._dsum
        else:
            num, den = self.W @ mult, self.D @ mult
        out = np.full(self.n, np.inf)
        with np.errstate(over="ignore", invalid="ignore"):
            np.divide(num, den, out=out, where=den > 0)
        return out

    def with_debt(self) -> np.ndarray:
        return self._dsum > 0

    # ----- construction -----
    @classmethod
    def from_arrays(cls, assets, symbols, accounts, W, C, D, emode=None, block_number=0, ts=0) -> Book:
        W, C, D = (np.asarray(x, dtype=np.float64) for x in (W, C, D))
        emode = np.zeros(len(accounts), dtype=np.int64) if emode is None else np.asarray(emode, dtype=np.int64)
        return cls(list(assets), list(symbols), list(accounts), emode, W, C, D, block_number, ts)


def build_book(accounts: list[Account], market: Market) -> Book:
    """Convert exact integer positions into the dense USD matrices (skips accounts with nothing)."""
    assets = sorted(market.assets)
    idx = {a: i for i, a in enumerate(assets)}
    symbols = [market.assets[a].symbol for a in assets]

    rows_w, rows_c, rows_d, kept, emodes = [], [], [], [], []
    for acc in accounts:
        w = np.zeros(len(assets))
        c = np.zeros(len(assets))
        d = np.zeros(len(assets))
        any_pos = False
        for pos in acc.positions:
            p = market.assets.get(pos.asset)
            if p is None:
                continue
            k = idx[pos.asset]
            unit = 10**p.decimals
            if pos.scaled_supply and pos.collateral_enabled:
                lt, price = lt_and_price(market, pos.asset, acc.emode, side="collateral")
                if lt != 0:
                    base = price * real_balance(pos.scaled_supply, p.norm_income) // unit
                    c[k] += base / BASE
                    w[k] += base * lt / 10_000 / BASE
                    any_pos = True
            if pos.scaled_debt:
                _, price = lt_and_price(market, pos.asset, acc.emode, side="debt")
                d[k] += (price * real_balance(pos.scaled_debt, p.norm_debt) // unit) / BASE
                any_pos = True
        if any_pos:
            rows_w.append(w); rows_c.append(c); rows_d.append(d)
            kept.append(acc.address); emodes.append(acc.emode)

    shape = (len(kept), len(assets))
    return Book(
        assets, symbols, kept, np.array(emodes, dtype=np.int64),
        np.vstack(rows_w) if kept else np.zeros(shape),
        np.vstack(rows_c) if kept else np.zeros(shape),
        np.vstack(rows_d) if kept else np.zeros(shape),
        market.block_number, market.ts,
    )
