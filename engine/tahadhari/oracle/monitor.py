"""Turn feed snapshots (+ optional market references) into statuses, flags and a health score."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field

from .config import FeedSpec, OracleConfig, RatioSpec, normalize_symbol
from .depeg import classify_peg, masking, peg_deviation_bps
from .deviation import classify_deviation, deviation_bps
from .score import health_score
from .sequencer import classify_sequencer
from .staleness import classify


@dataclass(frozen=True)
class FeedSnapshot:
    """Latest recorded round of a feed (from oracle_update joined with oracle_feed)."""
    feed: str
    description: str
    kind: str
    decimals: int
    round_id: int
    answer: int
    started_at: int
    updated_at: int
    asset: str | None = None

    @property
    def symbol(self) -> str:
        return normalize_symbol(self.description)

    @property
    def price(self) -> float:
        return self.answer / 10**self.decimals


@dataclass
class FeedStatus:
    symbol: str
    feed: str
    kind: str
    state: str                       # ok | late | stale | dead   (sequencer: ok | grace | down)
    age_s: float | None
    staleness_ratio: float | None
    price: float | None
    ref_price: float | None = None
    deviation_bps: float | None = None
    deviation_class: str | None = None
    peg_dev_bps: float | None = None
    market_peg_dev_bps: float | None = None
    flags: list[str] = field(default_factory=list)
    health: float = 100.0
    breakdown: dict[str, float] = field(default_factory=dict)
    configured: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


def _seq_state(cfg: OracleConfig, snaps: list[FeedSnapshot], now: int) -> tuple[str, int] | None:
    for s in snaps:
        if s.kind == "sequencer":
            spec = cfg.spec_for(s.description, s.feed)
            return classify_sequencer(s.answer, s.started_at, now, spec.grace_s)
    return None


def evaluate_feed(cfg: OracleConfig, spec: FeedSpec, snap: FeedSnapshot, now: int, ref_price: float | None,
                  seq: tuple[str, int] | None) -> FeedStatus:
    if snap.kind == "sequencer":
        state, since = classify_sequencer(snap.answer, snap.started_at, now, spec.grace_s)
        flags = {"down": ["sequencer_down"], "grace": ["sequencer_grace"], "ok": []}[state]
        score, bd = health_score(None, 1, 3, None, 1, 3, "ok", False, False, state)
        return FeedStatus(snap.symbol, snap.feed, "sequencer", state, float(since), None, None, flags=flags,
                          health=score, breakdown=bd, configured=spec.configured)

    age = max(0, now - snap.updated_at)
    ratio, st = classify(age, spec.heartbeat_s, cfg.staleness)
    price = snap.price
    flags: list[str] = [] if st in ("ok",) else [st]
    invalid = snap.answer <= 0
    if invalid:
        flags.append("invalid_answer")
    if not spec.configured:
        flags.append("unconfigured")

    dev = dclass = None
    if ref_price and ref_price > 0 and not invalid:
        dev = deviation_bps(price, ref_price)
        dclass = classify_deviation(dev, spec.deviation_bps, cfg.deviation)
        if dclass == "drift":
            flags.append("oracle_drift")
        elif dclass == "lag":
            flags.append("oracle_lag")

    peg_dev = mkt_dev = None
    peg_state = "ok"
    mask = False
    if spec.peg and not invalid:
        peg_dev = peg_deviation_bps(price, spec.peg)
        peg_state = classify_peg(peg_dev, spec.peg_warn_bps, spec.peg_depeg_bps)
        if peg_state == "warn":
            flags.append("peg_warn")
        elif peg_state == "depeg":
            flags.append("depeg")
        if ref_price and ref_price > 0:
            mkt_dev = peg_deviation_bps(ref_price, spec.peg)
            mkt_state = classify_peg(mkt_dev, spec.peg_warn_bps, spec.peg_depeg_bps)
            if mkt_state == "warn":
                flags.append("market_peg_warn")
            elif mkt_state == "depeg":
                flags.append("market_depeg")
            mask = masking(peg_state, mkt_state)
            if mask:
                flags.append("masking_depeg")

    seq_state = seq[0] if seq else "ok"
    if seq_state == "down":
        flags.append("sequencer_down")
    elif seq_state == "grace":
        flags.append("sequencer_grace")

    score, bd = health_score(ratio, cfg.staleness.late_at, cfg.staleness.dead_at, dev, spec.deviation_bps,
                             cfg.deviation.lag_factor, peg_state, mask, invalid, seq_state)
    return FeedStatus(snap.symbol, snap.feed, "price", st, float(age), ratio, price, ref_price, dev, dclass, peg_dev,
                      mkt_dev, flags, score, bd, spec.configured)


def evaluate_ratio(cfg: OracleConfig, spec: RatioSpec, snaps: dict[str, FeedSnapshot], now: int,
                   ref_ratio: float | None) -> FeedStatus | None:
    num, den = snaps.get(normalize_symbol(spec.numerator)), snaps.get(normalize_symbol(spec.denominator))
    if num is None or den is None or den.price <= 0 or num.answer <= 0:
        return None
    ratio = num.price / den.price
    dev = peg_deviation_bps(ratio, spec.peg)
    state = classify_peg(dev, spec.warn_bps, spec.depeg_bps)
    flags = {"ok": [], "warn": ["ratio_warn"], "depeg": ["ratio_depeg"]}[state]
    mkt_dev = None
    mask = False
    if ref_ratio and ref_ratio > 0:
        mkt_dev = peg_deviation_bps(ref_ratio, spec.peg)
        mstate = classify_peg(mkt_dev, spec.warn_bps, spec.depeg_bps)
        if mstate != "ok":
            flags.append("market_ratio_depeg" if mstate == "depeg" else "market_ratio_warn")
        mask = masking(state, mstate)
        if mask:
            flags.append("masking_depeg")
    # the ratio is only as fresh as its stalest leg
    age = max(0, now - min(num.updated_at, den.updated_at))
    score, bd = health_score(None, 1, 3, None, 1, 3, state, mask, False, "ok")
    return FeedStatus(normalize_symbol(spec.name), f"{num.feed}/{den.feed}", "ratio", "ok" if state == "ok" else state,
                      float(age), None, ratio, ref_ratio, None, None, dev, mkt_dev, flags, score, bd)


def evaluate_all(cfg: OracleConfig, snaps: list[FeedSnapshot], now: int,
                 refs: dict[str, float | None] | None = None) -> list[FeedStatus]:
    """Evaluate every recorded feed and every configured ratio. `refs` maps SYMBOL -> market reference price."""
    refs = {normalize_symbol(k): v for k, v in (refs or {}).items()}
    seq = _seq_state(cfg, snaps, now)
    out = []
    for s in snaps:
        spec = cfg.spec_for(s.description, s.feed)
        out.append(evaluate_feed(cfg, spec, s, now, refs.get(s.symbol), seq))
    by_sym = {s.symbol: s for s in snaps if s.kind == "price"}
    for r in cfg.ratios:
        st = evaluate_ratio(cfg, r, by_sym, now, refs.get(normalize_symbol(r.name)))
        if st:
            out.append(st)
    return sorted(out, key=lambda x: x.symbol)


def format_status(rows: list[FeedStatus]) -> str:
    lines = [f"{'feed':<14} {'state':<6} {'age':>9} {'ratio':>6} {'price':>12} {'ref':>12} {'dev bps':>8} {'peg bps':>8} "
             f"{'score':>5}  flags"]
    for r in rows:
        f = lambda v, fmt: (format(v, fmt) if v is not None else "-")  # noqa: E731
        age = f"{r.age_s:,.0f}s" if r.age_s is not None else "-"
        lines.append(f"{r.symbol:<14} {r.state:<6} {age:>9} {f(r.staleness_ratio, '.2f'):>6} {f(r.price, ',.4f'):>12} "
                     f"{f(r.ref_price, ',.4f'):>12} {f(r.deviation_bps, '+.1f'):>8} {f(r.peg_dev_bps, '+.1f'):>8} "
                     f"{r.health:>5.0f}  {','.join(r.flags) or '-'}")
    return "\n".join(lines)
