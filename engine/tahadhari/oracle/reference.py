"""Reference price sources: an independent view of the market to compare the oracle against.

  HttpPriceSource   any JSON price endpoint (a CEX ticker, your own service, the mock node)
  UniV3TwapSource   time-weighted average price straight from a Uniswap v3 pool's oracle (on-chain, manipulation-resistant
                    over a window; needs no archive node because it reads the pool's own observation buffer)

Neither is a perfect truth: a CEX can glitch, a TWAP lags by half its window. That is why we use the MEDIAN of several
sources and treat a deviation as evidence, not proof.
"""
from __future__ import annotations

import json
import math
import statistics
import urllib.request
from dataclasses import dataclass
from typing import Protocol


class ReferenceSource(Protocol):
    name: str

    def fetch(self) -> float: ...


@dataclass
class HttpPriceSource:
    name: str
    url: str
    key: str = "price"      # dotted path into the JSON: "data.amount"
    invert: bool = False
    timeout_s: float = 5.0

    def fetch(self) -> float:
        req = urllib.request.Request(self.url, headers={"User-Agent": "tahadhari/0.3"})
        with urllib.request.urlopen(req, timeout=self.timeout_s) as r:   # noqa: S310 (operator-configured URL)
            data = json.loads(r.read().decode())
        for part in self.key.split("."):
            data = data[int(part)] if isinstance(data, list) else data[part]
        price = float(data)
        if price <= 0:
            raise ValueError(f"{self.name}: non-positive price {price}")
        return 1.0 / price if self.invert else price


def tick_to_price(tick: float, decimals0: int, decimals1: int) -> float:
    """Uniswap v3: price of token0 in token1 = 1.0001^tick, adjusted for token decimals."""
    return math.pow(1.0001, tick) * 10 ** (decimals0 - decimals1)


def twap_tick(tick_cumulative_start: int, tick_cumulative_end: int, window_s: int) -> float:
    """Arithmetic-mean tick over the window (what Uniswap's OracleLibrary.consult computes, but without rounding down)."""
    return (tick_cumulative_end - tick_cumulative_start) / window_s


@dataclass
class UniV3TwapSource:
    name: str
    w3: object            # web3.Web3
    pool: str
    decimals0: int
    decimals1: int
    window_s: int = 1800
    invert: bool = False  # True when you want token1 priced in token0

    def fetch(self) -> float:
        from eth_abi import decode, encode
        from eth_utils import keccak, to_checksum_address
        data = keccak(text="observe(uint32[])")[:4] + encode(["uint32[]"], [[self.window_s, 0]])
        raw = self.w3.eth.call({"to": to_checksum_address(self.pool), "data": "0x" + data.hex()})
        cums, _ = decode(["int56[]", "uint160[]"], bytes(raw))
        price = tick_to_price(twap_tick(cums[0], cums[1], self.window_s), self.decimals0, self.decimals1)
        return 1.0 / price if self.invert else price


def median_reference(prices: list[float]) -> float | None:
    """Median of the available sources (None if none), robust to one bad source."""
    return float(statistics.median(prices)) if prices else None
