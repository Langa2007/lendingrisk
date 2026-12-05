"""Per-reserve liquidity status: combines the snapshot, its recent history and depositor concentration."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from ..stats.cusum import cusum
from ..stats.ewma import ewma_zscore
from ..stats.trend import hours_until_at_or_above, theil_sen
from .concentration import SideConcentration
from .runs import run_score
from .snapshot import ReserveLiquidity, check_rate_model

FULL_UTIL = 0.99            # "practically full": withdrawals start failing around here
CAP_NEAR = 0.90


@dataclass
class ReserveStatus:
    asset: str
    symbol: str
    block_number: int
    util: float
    kink: float | None
    borrow_apr: float
    supply_apr: float
    supply_tokens: float
    debt_tokens: float
    cash_tokens: float
    withdrawal_capacity: float
    supply_cap_usage: float | None
    borrow_cap_usage: float | None
    runway_hours: float | None
    util_slope_per_hour: float | None
    util_z: float | None
    cusum_alarm: bool
    top1_depositor_share: float
    top5_depositor_share: float
    depositor_coverage: float | None
    run_score: float
    breakdown: dict[str, float] = field(default_factory=dict)
    flags: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


def series_features(series: list[ReserveLiquidity]) -> dict:
    """Trend, runway to full utilization, z-score and CUSUM alarm from consecutive snapshots (oldest first)."""
    if len(series) < 4:
        return {"slope_per_hour": None, "runway_hours": None, "z": None, "cusum": False, "points": len(series)}
    ts = [float(r.ts) for r in series]
    utils = [r.util for r in series]
    if ts[-1] <= ts[0]:
        return {"slope_per_hour": None, "runway_hours": None, "z": None, "cusum": False, "points": len(series)}
    slope = theil_sen(ts, utils)
    return {"slope_per_hour": slope * 3600, "runway_hours": hours_until_at_or_above(utils[-1], slope, FULL_UTIL),
            "z": ewma_zscore(utils), "cusum": cusum(utils).alarmed, "points": len(series)}


def evaluate_reserve(snap: ReserveLiquidity, series: list[ReserveLiquidity],
                     depositors: SideConcentration | None) -> ReserveStatus:
    f = series_features(series)
    flags: list[str] = []
    if snap.is_paused:
        flags.append("paused")
    if snap.is_frozen:
        flags.append("frozen")
    if not snap.is_active:
        flags.append("inactive")
    kink = snap.params.optimal if snap.params else None
    if kink is not None and snap.util > kink:
        flags.append("above_kink")
    for label, u in (("supply_cap_near", snap.supply_cap_usage), ("borrow_cap_near", snap.borrow_cap_usage)):
        if u is not None and u >= CAP_NEAR:
            flags.append(label)
    if snap.params is None:
        flags.append("rate_params_unknown")
    elif not check_rate_model(snap)[0]:
        flags.append("rate_model_mismatch")
    if f["cusum"]:
        flags.append("util_drift")
    if f["runway_hours"] is not None and f["runway_hours"] <= 24:
        flags.append("runway_under_24h")

    top1 = top5 = 0.0
    top1_amount = 0.0
    coverage = None
    if depositors is not None and depositors.holders:
        top1, top5, top1_amount, coverage = (depositors.top1_share_total, depositors.top5_share_total,
                                             depositors.top1_amount, depositors.coverage)
        if coverage < 0.5:
            flags.append("partial_coverage")
    else:
        flags.append("no_depositor_data")

    cash_t = snap.tokens(snap.cash)
    score, bd = run_score(snap.util, kink if kink is not None else 0.9, top1, top5, top1_amount, cash_t, f["runway_hours"])
    return ReserveStatus(
        asset=snap.asset, symbol=snap.symbol, block_number=snap.block_number, util=snap.util, kink=kink,
        borrow_apr=snap.borrow_rate_onchain, supply_apr=snap.supply_rate_onchain, supply_tokens=snap.tokens(snap.total_supply),
        debt_tokens=snap.tokens(snap.total_debt), cash_tokens=cash_t, withdrawal_capacity=snap.withdrawal_capacity,
        supply_cap_usage=snap.supply_cap_usage, borrow_cap_usage=snap.borrow_cap_usage, runway_hours=f["runway_hours"],
        util_slope_per_hour=f["slope_per_hour"], util_z=f["z"], cusum_alarm=f["cusum"], top1_depositor_share=top1,
        top5_depositor_share=top5, depositor_coverage=coverage, run_score=score, breakdown=bd, flags=flags)


def format_status(rows: list[ReserveStatus]) -> str:
    def pct(v, d=1):
        return f"{v * 100:.{d}f}%" if v is not None else "-"
    lines = [f"{'reserve':<9} {'util':>6} {'kink':>5} {'borrow':>7} {'supply':>7} {'cash':>14} {'cap use s/b':>12} {'runway h':>9} "
             f"{'top1 dep':>8} {'cover':>6} {'run':>4}  flags"]
    for r in rows:
        caps = f"{pct(r.supply_cap_usage, 0)}/{pct(r.borrow_cap_usage, 0)}"
        rw = f"{r.runway_hours:.1f}" if r.runway_hours is not None else "-"
        lines.append(f"{r.symbol:<9} {pct(r.util):>6} {pct(r.kink, 0):>5} {pct(r.borrow_apr, 2):>7} {pct(r.supply_apr, 2):>7} "
                     f"{r.cash_tokens:>14,.1f} {caps:>12} {rw:>9} {pct(r.top1_depositor_share):>8} {pct(r.depositor_coverage, 0):>6} "
                     f"{r.run_score:>4.0f}  {','.join(r.flags) or '-'}")
    return "\n".join(lines)
