"""Replay a price history through the detectors to see WHEN each warning would have fired.

CSV columns:  ts,oracle[,ref[,updated_at]]   (ts in unix seconds; oracle/ref are prices; updated_at optional: when
the oracle value was last updated, otherwise we infer it as the last row where `oracle` changed).
`synthetic_usdc_depeg` builds an ILLUSTRATIVE scenario shaped like a stablecoin depeg; it is not real market data.
"""
from __future__ import annotations

import csv
from dataclasses import dataclass

from .config import FeedSpec, OracleConfig
from .monitor import FeedSnapshot, evaluate_feed


@dataclass(frozen=True)
class Sample:
    ts: int
    oracle: float
    ref: float | None = None
    updated_at: int | None = None


@dataclass(frozen=True)
class TimelineRow:
    ts: int
    state: str
    flags: tuple[str, ...]
    oracle: float
    ref: float | None
    health: float


def load_csv(path: str) -> list[Sample]:
    out = []
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            out.append(Sample(int(float(r["ts"])), float(r["oracle"]), float(r["ref"]) if r.get("ref") else None,
                              int(float(r["updated_at"])) if r.get("updated_at") else None))
    return out


def replay(cfg: OracleConfig, spec: FeedSpec, samples: list[Sample], decimals: int = 8) -> list[TimelineRow]:
    """Evaluate the feed at every sample time; returns ALL rows (use `transitions` for the interesting ones)."""
    rows, last_val, last_upd = [], None, None
    for i, s in enumerate(sorted(samples, key=lambda x: x.ts)):
        if s.updated_at is not None:
            upd = s.updated_at
        elif s.oracle != last_val or last_upd is None:
            upd = s.ts
        else:
            upd = last_upd
        last_val, last_upd = s.oracle, upd
        snap = FeedSnapshot("0xreplay", spec.symbol, "price", decimals, i + 1, round(s.oracle * 10**decimals), upd, upd)
        st = evaluate_feed(cfg, spec, snap, s.ts, s.ref, None)
        rows.append(TimelineRow(s.ts, st.state, tuple(st.flags), s.oracle, s.ref, st.health))
    return rows


def transitions(rows: list[TimelineRow]) -> list[TimelineRow]:
    out, prev = [], None
    for r in rows:
        key = (r.state, r.flags)
        if key != prev:
            out.append(r)
            prev = key
    return out


def first_time(rows: list[TimelineRow], flag: str) -> int | None:
    return next((r.ts for r in rows if flag in r.flags), None)


def synthetic_usdc_depeg(oracle_follows: bool = False, start: int = 1_700_000_000) -> list[Sample]:
    """6 hours at 60 s resolution. The MARKET price falls from 1.00 to 0.88 between t=1h and t=3h, then recovers by t=5h.
    If `oracle_follows` the oracle tracks it with Chainlink's 25 bp deviation rule; otherwise it sits at 1.00
    (heartbeat updates only), the "masking" case."""
    samples: list[Sample] = []
    oracle = 1.0
    for m in range(0, 361):
        t = start + 60 * m
        h = m / 60
        if h < 1:
            mkt = 1.0
        elif h < 3:
            mkt = 1.0 - 0.12 * (h - 1) / 2
        elif h < 4:
            mkt = 0.88
        elif h < 5:
            mkt = 0.88 + 0.12 * (h - 4)
        else:
            mkt = 1.0
        if oracle_follows and abs(mkt - oracle) / oracle >= 0.0025:
            oracle = round(mkt, 4)
        samples.append(Sample(t, oracle, round(mkt, 4)))
    return samples


def format_timeline(rows: list[TimelineRow], t0: int | None = None) -> str:
    t0 = t0 if t0 is not None else rows[0].ts
    lines = [f"{'t+':>8} {'state':<6} {'oracle':>9} {'market':>9} {'score':>5}  flags"]
    for r in rows:
        mm = (r.ts - t0) // 60
        lines.append(f"{mm // 60:>4}h{mm % 60:02d}m {r.state:<6} {r.oracle:>9.4f} "
                     f"{(f'{r.ref:.4f}') if r.ref is not None else '-':>9} {r.health:>5.0f}  {','.join(r.flags) or '-'}")
    return "\n".join(lines)
