"""Read-only chain access for reference data: parameters, oracle prices, indices, eMode, and golden checks.

Everything is read at ONE pinned block (the indexer's cursor) with Multicall3, so numbers are mutually consistent.
"""
from __future__ import annotations

import logging

from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address
from web3 import Web3

from .models import AccountData, AssetParams, EModeCategory, Market

log = logging.getLogger("tahadhari.market")
MULTICALL3 = to_checksum_address("0xcA11bde05977b3631167028862bE2a173976CA11")
BATCH = 100


def _sel(sig: str) -> bytes:
    return keccak(text=sig)[:4]


def _call(sig: str, types: list[str], args: list) -> bytes:
    return _sel(sig) + (encode(types, args) if types else b"")


def decode_rate_params(v1: list[bytes | None], v2_bps: bytes | None, v2_ray: bytes | None, reserve_factor_bps: int):
    """(RateParams | None, model). v1 = [optimal, base, slope1, slope2] return data (ray). v2_bps: struct of
    (uint16, uint32, uint32, uint32) in basis points; v2_ray: four uint256 in ray. Anything unreadable gives (None, "unknown"):
    the golden check then reports it instead of letting wrong numbers flow downstream."""
    from .liquidity.rates import RateParams, parse_rate_params_v1, parse_rate_params_v2
    try:
        if all(v1):
            o, b, s1, s2 = (int(decode(["uint256"], x)[0]) for x in v1)
            return parse_rate_params_v1(o, b, s1, s2, reserve_factor_bps), "v1"
        if v2_bps:
            o, b, s1, s2 = decode(["uint16", "uint32", "uint32", "uint32"], v2_bps)
            return parse_rate_params_v2(o, b, s1, s2, reserve_factor_bps), "v2"
        if v2_ray:
            o, b, s1, s2 = (int(x) for x in decode(["uint256"] * 4, v2_ray))
            ray = 10**27
            return RateParams(o / ray, b / ray, s1 / ray, s2 / ray, reserve_factor_bps / 10_000), "v2"
    except Exception:  # noqa: BLE001 (undecodable layout: report as unknown)
        log.warning("could not decode the interest-rate strategy; rate model unknown")
    return None, "unknown"


class ChainReader:
    def __init__(self, w3: Web3, addresses_provider: str, emode_scan: int = 25):
        self.w3 = w3
        self.addresses_provider = to_checksum_address(addresses_provider)
        self.emode_scan = emode_scan
        self._resolved: tuple[str, str, str] | None = None

    # ---------------------------------------------------------------- plumbing
    def _eth_call(self, to: str, data: bytes, block: int) -> bytes:
        return bytes(self.w3.eth.call({"to": to_checksum_address(to), "data": "0x" + data.hex()}, block_identifier=block))

    def multicall(self, calls: list[tuple[str, bytes]], block: int, allow_failure: bool = False) -> list[tuple[bool, bytes]]:
        out: list[tuple[bool, bytes]] = []
        for i in range(0, len(calls), BATCH):
            chunk = [(to_checksum_address(t), allow_failure, d) for t, d in calls[i:i + BATCH]]
            raw = self._eth_call(MULTICALL3, _sel("aggregate3((address,bool,bytes)[])")
                                 + encode(["(address,bool,bytes)[]"], [chunk]), block)
            (res,) = decode(["(bool,bytes)[]"], raw)
            out.extend((bool(ok), bytes(rd)) for ok, rd in res)
        return out

    def addresses(self, block: int) -> tuple[str, str, str]:
        """(pool, data_provider, oracle) from the PoolAddressesProvider."""
        if self._resolved is None:
            res = self.multicall([(self.addresses_provider, _call("getPool()", [], [])),
                                  (self.addresses_provider, _call("getPoolDataProvider()", [], [])),
                                  (self.addresses_provider, _call("getPriceOracle()", [], []))], block)
            self._resolved = tuple(decode(["address"], rd)[0].lower() for _, rd in res)  # type: ignore[assignment]
        return self._resolved  # type: ignore[return-value]

    # ---------------------------------------------------------------- market snapshot
    def snapshot(self, block: int, tokens: dict[str, dict]) -> Market:
        pool, dp, oracle = self.addresses(block)
        assets = sorted(tokens)
        calls: list[tuple[str, bytes]] = []
        for a in assets:
            calls += [(dp, _call("getReserveConfigurationData(address)", ["address"], [a])),
                      (oracle, _call("getAssetPrice(address)", ["address"], [a])),
                      (pool, _call("getReserveNormalizedIncome(address)", ["address"], [a])),
                      (pool, _call("getReserveNormalizedVariableDebt(address)", ["address"], [a]))]
        res = self.multicall(calls, block)
        emode_of = self._legacy_asset_emodes(dp, assets, block)

        params: dict[str, AssetParams] = {}
        for i, a in enumerate(assets):
            cfg = decode(["uint256"] * 5 + ["bool"] * 5, res[4 * i][1])
            (price,) = decode(["uint256"], res[4 * i + 1][1])
            (income,) = decode(["uint256"], res[4 * i + 2][1])
            (debt,) = decode(["uint256"], res[4 * i + 3][1])
            params[a] = AssetParams(
                asset=a, symbol=tokens[a]["symbol"], decimals=int(cfg[0]), ltv=int(cfg[1]), liq_threshold=int(cfg[2]),
                liq_bonus=int(cfg[3]), price=int(price), norm_income=int(income), norm_debt=int(debt),
                emode_category=emode_of.get(a, 0), active=bool(cfg[8]), frozen=bool(cfg[9]))
        ts = int(self.w3.eth.get_block(block)["timestamp"])
        return Market(block, ts, params, self._emode_categories(pool, dp, oracle, assets, block))

    def _legacy_asset_emodes(self, dp: str, assets: list[str], block: int) -> dict[str, int]:
        """v3.0/3.1: each asset belongs to one eMode category. Absent in v3.2+ (then we get {})."""
        res = self.multicall([(dp, _call("getReserveEModeCategory(address)", ["address"], [a])) for a in assets],
                             block, allow_failure=True)
        return {a: int(decode(["uint256"], rd)[0]) for a, (ok, rd) in zip(assets, res) if ok and rd}

    def _emode_categories(self, pool: str, dp: str, oracle: str, assets: list[str], block: int) -> dict[int, EModeCategory]:
        ids = list(range(1, self.emode_scan + 1))
        res = self.multicall([(pool, _call("getEModeCategoryData(uint8)", ["uint8"], [i])) for i in ids], block,
                             allow_failure=True)
        found: dict[int, tuple] = {}
        for i, (ok, rd) in zip(ids, res):
            if ok and rd:
                try:
                    (t,) = decode(["(uint16,uint16,uint16,address,string)"], rd)
                except Exception:  # unknown layout in a newer version: skip this category, verify will flag eMode accounts
                    log.warning("could not decode eMode category %s", i)
                    continue
                if t[0] or t[1]:
                    found[i] = t
        if not found:
            return {}

        bitmaps = self._bitmap_sets(pool, list(found), assets, block)     # v3.2+, else {}
        price_src = {i: t[3].lower() for i, t in found.items() if int(t[3], 16) != 0}
        prices: dict[int, int] = {}
        if price_src:
            ps = self.multicall([(oracle, _call("getAssetPrice(address)", ["address"], [a])) for a in price_src.values()],
                                block, allow_failure=True)
            for i, (ok, rd) in zip(price_src, ps):
                if ok and rd:
                    prices[i] = int(decode(["uint256"], rd)[0])
        return {i: EModeCategory(i, t[0], t[1], t[2], t[4], prices.get(i), bitmaps.get(i)) for i, t in found.items()}

    def _bitmap_sets(self, pool: str, cats: list[int], assets: list[str], block: int) -> dict[int, frozenset[str]]:
        """EXPERIMENTAL (v3.2+): which assets are eMode collateral, from the per-category bitmap + reserve ids."""
        res = self.multicall([(pool, _call("getEModeCategoryCollateralBitmap(uint8)", ["uint8"], [c])) for c in cats],
                             block, allow_failure=True)
        maps = {c: int(decode(["uint128"], rd)[0]) for c, (ok, rd) in zip(cats, res) if ok and rd}
        if not maps:
            return {}
        rd_res = self.multicall([(pool, _call("getReserveData(address)", ["address"], [a])) for a in assets], block,
                                allow_failure=True)
        ids: dict[str, int] = {}
        for a, (ok, rd) in zip(assets, rd_res):
            if not (ok and rd):
                log.warning("getReserveData unavailable: cannot map eMode bitmaps; eMode accounts will fail verification")
                return {}
            t = decode(["(uint256,uint128,uint128,uint128,uint128,uint128,uint40,uint16,address,address,address,address,"
                        "uint128,uint128,uint128)"], rd)[0]
            ids[a] = int(t[7])
        return {c: frozenset(a for a, rid in ids.items() if (bm >> rid) & 1) for c, bm in maps.items()}

    # ---------------------------------------------------------------- liquidity snapshot
    def liquidity_snapshot(self, block: int, tokens: dict[str, dict]) -> list:
        """Totals, cash, rates, caps, strategy parameters and status flags of every reserve at `block`."""
        from .liquidity.snapshot import ReserveLiquidity
        _, dp, _ = self.addresses(block)
        assets = sorted(tokens)
        calls: list[tuple[str, bytes]] = []
        for a in assets:
            calls += [(dp, _call("getReserveData(address)", ["address"], [a])),
                      (dp, _call("getReserveCaps(address)", ["address"], [a])),
                      (dp, _call("getPaused(address)", ["address"], [a])),
                      (dp, _call("getReserveConfigurationData(address)", ["address"], [a])),
                      (dp, _call("getInterestRateStrategyAddress(address)", ["address"], [a])),
                      (a, _call("balanceOf(address)", ["address"], [tokens[a]["atoken"]]))]
        res = self.multicall(calls, block)
        ts = int(self.w3.eth.get_block(block)["timestamp"])
        strategies = {a: decode(["address"], res[6 * i + 4][1])[0].lower() for i, a in enumerate(assets)}
        rf = {a: int(decode(["uint256"] * 5 + ["bool"] * 5, res[6 * i + 3][1])[4]) for i, a in enumerate(assets)}
        params = self._rate_params(strategies, rf, block)
        out = []
        for i, a in enumerate(assets):
            rd = decode(["uint256"] * 11 + ["uint40"], res[6 * i][1])
            borrow_cap, supply_cap = decode(["uint256", "uint256"], res[6 * i + 1][1])
            (paused,) = decode(["bool"], res[6 * i + 2][1])
            cfg = decode(["uint256"] * 5 + ["bool"] * 5, res[6 * i + 3][1])
            (cash,) = decode(["uint256"], res[6 * i + 5][1])
            rp, model = params[a]
            ray = 10**27
            out.append(ReserveLiquidity(
                asset=a, symbol=tokens[a]["symbol"], decimals=int(cfg[0]), block_number=block, ts=ts,
                total_supply=int(rd[2]), total_debt=int(rd[3]) + int(rd[4]), cash=int(cash),
                supply_cap=int(supply_cap), borrow_cap=int(borrow_cap),
                borrow_rate_onchain=int(rd[6]) / ray, supply_rate_onchain=int(rd[5]) / ray, params=rp, rate_model=model,
                ltv=int(cfg[1]), liq_threshold=int(cfg[2]), liq_bonus=int(cfg[3]),
                is_active=bool(cfg[8]), is_frozen=bool(cfg[9]), is_paused=bool(paused)))
        return out

    def _rate_params(self, strategies: dict[str, str], reserve_factor_bps: dict[str, int], block: int) -> dict:
        """Read each reserve's rate strategy. v1 (Aave v3.0/3.1 getters, ray) first; then v2 (bps) as a best effort."""
        out: dict = {}
        for a, strat in strategies.items():
            v1 = self.multicall([(strat, _call("OPTIMAL_USAGE_RATIO()", [], [])), (strat, _call("getBaseVariableBorrowRate()", [], [])),
                                 (strat, _call("getVariableRateSlope1()", [], [])), (strat, _call("getVariableRateSlope2()", [], []))],
                                block, allow_failure=True)
            v2 = self.multicall([(strat, _call("getInterestRateDataBps(address)", ["address"], [a])),
                                 (strat, _call("getInterestRateData(address)", ["address"], [a]))], block, allow_failure=True)
            out[a] = decode_rate_params([r[1] if r[0] else None for r in v1], v2[0][1] if v2[0][0] else None,
                                        v2[1][1] if v2[1][0] else None, reserve_factor_bps[a])
        return out

    # ---------------------------------------------------------------- golden check
    def user_account_data(self, users: list[str], block: int) -> dict[str, AccountData]:
        pool, _, _ = self.addresses(block)
        res = self.multicall([(pool, _call("getUserAccountData(address)", ["address"], [u])) for u in users], block)
        out = {}
        for u, (_, rd) in zip(users, res):
            coll, debt, _avail, lt, _ltv, hf = decode(["uint256"] * 6, rd)
            out[u] = AccountData(int(coll), int(debt), int(lt), int(hf))
        return out
