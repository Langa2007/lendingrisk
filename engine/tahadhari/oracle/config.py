"""config/feeds.yaml: what each feed's heartbeat/deviation are, what it should be pegged to, and which references to use.

Heartbeat and deviation threshold are NOT readable on-chain. Copy them from data.chain.link for each feed (the
"Heartbeat" and "Deviation" fields) and let `tahadhari oracle history` cross-check them against what the chain shows.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .deviation import DeviationPolicy
from .reference import HttpPriceSource, ReferenceSource, UniV3TwapSource
from .staleness import StalenessPolicy


def normalize_symbol(s: str) -> str:
    """'ETH / USD' -> 'ETH/USD' (case and spacing insensitive matching)."""
    return "".join(s.split()).upper()


@dataclass
class RefSpec:
    name: str
    type: str                      # http | univ3
    params: dict = field(default_factory=dict)


@dataclass
class FeedSpec:
    symbol: str
    address: str | None = None
    kind: str = "price"            # price | sequencer
    heartbeat_s: int = 3600
    deviation_bps: float = 50.0
    peg: float | None = None       # e.g. 1.0 for USDC/USD or stETH/ETH
    peg_warn_bps: float = 50.0
    peg_depeg_bps: float = 200.0
    grace_s: int = 3600            # sequencer feeds only
    refs: list[RefSpec] = field(default_factory=list)
    configured: bool = True


@dataclass
class RatioSpec:
    """A pair derived from two price feeds, e.g. stETH/USD divided by ETH/USD should stay near 1."""
    name: str
    numerator: str
    denominator: str
    peg: float = 1.0
    warn_bps: float = 100.0
    depeg_bps: float = 300.0
    refs: list[RefSpec] = field(default_factory=list)


@dataclass
class OracleConfig:
    feeds: list[FeedSpec] = field(default_factory=list)
    ratios: list[RatioSpec] = field(default_factory=list)
    staleness: StalenessPolicy = field(default_factory=StalenessPolicy)
    deviation: DeviationPolicy = field(default_factory=DeviationPolicy)
    persistence_s: int = 600

    def spec_for(self, symbol: str, address: str | None = None) -> FeedSpec:
        sym = normalize_symbol(symbol)
        for f in self.feeds:
            if (address and f.address and f.address.lower() == address.lower()) or normalize_symbol(f.symbol) == sym:
                return f
        # unknown feed: conservative defaults, flagged so nobody trusts the numbers blindly
        return FeedSpec(symbol=sym, address=address, configured=False)


def _refs(items: list[dict] | None) -> list[RefSpec]:
    out = []
    for r in items or []:
        r = dict(r)
        out.append(RefSpec(name=r.pop("name"), type=r.pop("type"), params=r))
    return out


def load_config(path: str | Path) -> OracleConfig:
    data = yaml.safe_load(Path(path).read_text()) or {}
    feeds = []
    for f in data.get("feeds", []):
        f = dict(f)
        refs = _refs(f.pop("refs", None))
        feeds.append(FeedSpec(refs=refs, **f))
    ratios = []
    for r in data.get("ratios", []):
        r = dict(r)
        refs = _refs(r.pop("refs", None))
        ratios.append(RatioSpec(refs=refs, **r))
    st = data.get("staleness", {})
    dv = data.get("deviation", {})
    return OracleConfig(feeds, ratios, StalenessPolicy(**st), DeviationPolicy(**dv), int(data.get("persistence_s", 600)))


def build_refs(specs: list[RefSpec], w3=None) -> list[ReferenceSource]:
    """Instantiate reference sources. `univ3` needs a web3 connection."""
    out: list[ReferenceSource] = []
    for s in specs:
        if s.type == "http":
            out.append(HttpPriceSource(name=s.name, url=s.params["url"], key=s.params.get("key", "price"),
                                       invert=bool(s.params.get("invert", False))))
        elif s.type == "univ3":
            if w3 is None:
                raise ValueError(f"reference {s.name!r} (univ3) needs an RPC connection")
            out.append(UniV3TwapSource(name=s.name, w3=w3, pool=s.params["pool"],
                                       decimals0=int(s.params["decimals0"]), decimals1=int(s.params["decimals1"]),
                                       window_s=int(s.params.get("window_s", 1800)), invert=bool(s.params.get("invert", False))))
        else:
            raise ValueError(f"unknown reference type {s.type!r}")
    return out
