"""Reports on a Book: HF distribution, distance to liquidation, whale watchlist."""
from __future__ import annotations

import numpy as np

from .book import Book

HF_BINS = [0.0, 1.0, 1.05, 1.10, 1.25, 1.5, 2.0, 3.0, np.inf]
HF_LABELS = ["<1.00", "1.00-1.05", "1.05-1.10", "1.10-1.25", "1.25-1.50", "1.50-2.00", "2.00-3.00", ">=3.00"]


def hf_histogram(book: Book) -> list[dict]:
    """Debt-weighted distribution of health factors (accounts with debt only)."""
    hf, debt = book.hf(), book.dsum
    mask = debt > 0
    total = float(debt[mask].sum())
    out = []
    for lo, hi, label in zip(HF_BINS[:-1], HF_BINS[1:], HF_LABELS):
        sel = mask & (hf >= lo) & (hf < hi)
        d = float(debt[sel].sum())
        out.append({"bin": label, "accounts": int(sel.sum()), "debt_usd": d, "debt_share": d / total if total else 0.0})
    return out


def distance_uniform(hf: float) -> float:
    """Fractional drop of ALL collateral (debt fixed) that reaches liquidation: 1 - 1/HF (0 if already < 1)."""
    if not np.isfinite(hf):
        return float("inf")
    return max(0.0, 1.0 - 1.0 / hf) if hf > 0 else 0.0


def distance_by_asset(book: Book, i: int) -> dict[str, float]:
    """Per collateral asset: the price drop of THAT asset alone (collateral side) that makes account i liquidatable.

    Closed form from W - g*W_k = D  =>  g_k = (W - D)/W_k; only reported when it is reachable (g_k <= 1).
    """
    w_total, d = float(book.wsum[i]), float(book.dsum[i])
    out: dict[str, float] = {}
    if d <= 0:
        return out
    for k, sym in enumerate(book.symbols):
        wk = float(book.W[i, k])
        if wk > 0:
            g = max(0.0, (w_total - d) / wk)
            if g <= 1.0:
                out[sym] = g
    return out


def short_addr(a: str) -> str:
    return a[:6] + "…" + a[-4:]


def whales(book: Book, n: int = 20, redact: bool = False) -> list[dict]:
    """Top-N accounts by debt. `redact=True` for anything public (avoids handing out a target list)."""
    order = np.argsort(-book.dsum)[:n]
    total_debt = float(book.dsum.sum())
    hf = book.hf()
    rows = []
    for rank, i in enumerate(order, 1):
        if book.dsum[i] <= 0:
            break
        top_c = int(np.argmax(book.C[i])) if book.csum[i] > 0 else None
        top_d = int(np.argmax(book.D[i]))
        near = distance_by_asset(book, int(i))
        trigger = min(near.items(), key=lambda kv: kv[1]) if near else None
        rows.append({
            "rank": rank,
            "account": short_addr(book.accounts[i]) if redact else book.accounts[i],
            "debt_usd": float(book.dsum[i]),
            "debt_share": float(book.dsum[i]) / total_debt if total_debt else 0.0,
            "collateral_usd": float(book.csum[i]),
            "hf": float(hf[i]),
            "uniform_drop_to_liq": distance_uniform(float(hf[i])),
            "top_collateral": book.symbols[top_c] if top_c is not None else "-",
            "top_debt": book.symbols[top_d],
            "nearest_single_asset_trigger": {"asset": trigger[0], "drop": trigger[1]} if trigger else None,
            "emode": int(book.emode[i]),
        })
    return rows


def format_whales(rows: list[dict]) -> str:
    lines = [f"{'#':>3} {'account':<44} {'debt $':>13} {'share':>6} {'coll $':>13} {'HF':>7} {'drop→liq':>9}  trigger"]
    for r in rows:
        trig = r["nearest_single_asset_trigger"]
        t = f"{trig['asset']} -{trig['drop'] * 100:.1f}%" if trig else "-"
        hf = f"{r['hf']:.3f}" if np.isfinite(r["hf"]) else "inf"
        lines.append(f"{r['rank']:>3} {r['account']:<44} {r['debt_usd']:>13,.0f} {r['debt_share'] * 100:>5.1f}% "
                     f"{r['collateral_usd']:>13,.0f} {hf:>7} {r['uniform_drop_to_liq'] * 100:>8.1f}%  {t}"
                     + (f"  [eMode {r['emode']}]" if r["emode"] else ""))
    return "\n".join(lines)


def format_histogram(rows: list[dict]) -> str:
    lines = [f"{'HF bin':<10} {'accounts':>9} {'debt $':>16} {'share':>7}"]
    for r in rows:
        lines.append(f"{r['bin']:<10} {r['accounts']:>9} {r['debt_usd']:>16,.0f} {r['debt_share'] * 100:>6.1f}%")
    return "\n".join(lines)
