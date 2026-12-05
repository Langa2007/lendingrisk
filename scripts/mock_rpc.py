#!/usr/bin/env python3
"""
Mock Ethereum JSON-RPC server that speaks just enough of Aave v3 to exercise the real indexer AND the Python
risk engine end to end WITHOUT an RPC key: blocks, logs, Multicall3 reads, oracle prices, reserve parameters,
eMode, Pool.getUserAccountData (computed by an independent, literal port of Aave's algorithm), and admin switches.

  python scripts/mock_rpc.py                 # serves http://127.0.0.1:8545
  curl -X POST localhost:8545/admin/reorg    # replace the chain above block 32 with fork B
  curl -X POST "localhost:8545/admin/price?asset=WETH&usd=1500"   # move an oracle price
  curl localhost:8545/admin/truth            # ground-truth scaled positions at the current head

Needs:  pip install eth_abi "eth-hash[pycryptodome]" eth_utils
"""
import hashlib
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from eth_abi import decode, encode
from eth_utils import keccak

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8545
ADDRESSES_PROVIDER = "0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e"
POOL = "0x00000000000000000000000000000000000000aa"
DATA_PROVIDER = "0x00000000000000000000000000000000000000dd"
ORACLE = "0x000000000000000000000000000000000000000c"
MULTICALL3 = "0xca11bde05977b3631167028862be2a173976ca11"
WETH, USDC, WSTETH = ("0x00000000000000000000000000000000000000e1", "0x00000000000000000000000000000000000000c1",
                      "0x00000000000000000000000000000000000000f1")
AWETH, AUSDC, AWSTETH = ("0x00000000000000000000000000000000000000a1", "0x00000000000000000000000000000000000000a2",
                         "0x00000000000000000000000000000000000000a3")
VWETH, VUSDC, VWSTETH = ("0x0000000000000000000000000000000000000071", "0x0000000000000000000000000000000000000072",
                         "0x0000000000000000000000000000000000000073")
ALICE, BOB, CAROL, DAVE = ("0x0000000000000000000000000000000000000a11", "0x0000000000000000000000000000000000000b0b",
                     "0x0000000000000000000000000000000000000ca0", "0x0000000000000000000000000000000000000da0")
# (asset, aToken, variableDebtToken, symbol, decimals)
RESERVES = [(WETH, AWETH, VWETH, "WETH", 18), (USDC, AUSDC, VUSDC, "USDC", 6), (WSTETH, AWSTETH, VWSTETH, "WSTETH", 18)]
# reserve parameters (basis points) and indices (ray)
CONFIG = {WETH: dict(ltv=8000, lt=8300, bonus=10500, emode=1, rf=1000), USDC: dict(ltv=7700, lt=7800, bonus=10450, emode=0, rf=1000),
          WSTETH: dict(ltv=7800, lt=7900, bonus=10700, emode=1, rf=1500)}
# ---- liquidity model (token units): totals per reserve, interest-rate strategy, caps (whole tokens), status flags
LIQ0 = {WETH: (5_000, 1_500), USDC: (5_000_000, 4_500_000), WSTETH: (2_000, 100)}       # (total_supply, total_debt)
RATE = {WETH: dict(opt=0.80, base=0.0, s1=0.038, s2=0.80), USDC: dict(opt=0.90, base=0.0, s1=0.035, s2=0.60),
        WSTETH: dict(opt=0.45, base=0.0, s1=0.045, s2=0.80)}
CAPS = {WETH: dict(supply=60_000, borrow=40_000), USDC: dict(supply=5_500_000, borrow=4_800_000), WSTETH: dict(supply=10_000, borrow=1_000)}
STRATEGY = {WETH: "0x0000000000000000000000000000000000000051", USDC: "0x0000000000000000000000000000000000000052",
            WSTETH: "0x0000000000000000000000000000000000000053"}
FROZEN_RESERVE, PAUSED_RESERVE = set(), set()
LIQ_DRIFT = {}          # asset -> (d_supply, d_debt) per mined block (tokens)
LIQ_SET = {}            # asset -> (supply, debt) applied once at the next mined block
MISREAD = {}            # asset -> factor applied to what the strategy getters REPORT as slope2 (simulates a misread parameter)
NORM_INCOME = {WETH: 102 * 10**25, USDC: 105 * 10**25, WSTETH: 101 * 10**25}
NORM_DEBT = {WETH: 103 * 10**25, USDC: 106 * 10**25, WSTETH: 102 * 10**25}
EMODE_CATS = {1: dict(ltv=9300, lt=9500, bonus=10100, label="ETH correlated")}
USER_EMODE = {CAROL: 1}
PRICES = {WETH: 2000 * 10**8, USDC: 1 * 10**8, WSTETH: 2300 * 10**8}   # USD x 1e8, mutable via /admin/price
SYMBOL_TO_ASSET = {r[3]: r[0] for r in RESERVES}
RAY = 10**27
# ---- Chainlink feeds (proxy addresses). Aave's oracle reads the LATEST feed answer, exactly like production.
ETHFEED, USDCFEED, WSTETHFEED, SEQFEED = ("0x000000000000000000000000000000000000fe01", "0x000000000000000000000000000000000000fe02",
                                          "0x000000000000000000000000000000000000fe03", "0x000000000000000000000000000000000000fe0f")
FEED_OF = {WETH: ETHFEED, USDC: USDCFEED, WSTETH: WSTETHFEED}
FEED_META = {ETHFEED: ("ETH / USD", 8), USDCFEED: ("USDC / USD", 8), WSTETHFEED: ("WSTETH / USD", 8), SEQFEED: ("SEQUENCER", 0)}
HEARTBEAT_S, DEVIATION_BPS = 60, 50          # mock feeds: update after 60 s or when the market moves 0.5%
FROZEN = set()                                # assets whose feed has stopped updating (admin switch)
SEQ_STATUS = 0                                # 0 up, 1 down (takes effect on the next mined block)
REF_OVERRIDE = {}                             # asset -> market reference price served at /ref/<SYMBOL>
PHASE = 1 << 64                               # proxy roundId = phaseId << 64 | aggregatorRound
MINE_SEQ = [0]
WETH_U, USDC_U = 10**17, 150_000_000   # scale tiny scripted numbers into realistic token units


def sel(sig): return keccak(text=sig)[:4]
def topic(sig): return "0x" + keccak(text=sig).hex()
def addr_topic(a): return "0x" + "00" * 12 + a[2:].lower()
def num_topic(n): return "0x" + format(n, "064x")
def h(b): return "0x" + b.hex()


EV = {
    "Supply": topic("Supply(address,address,address,uint256,uint16)"),
    "Borrow": topic("Borrow(address,address,address,uint256,uint8,uint256,uint16)"),
    "ReserveDataUpdated": topic("ReserveDataUpdated(address,uint256,uint256,uint256,uint256,uint256)"),
    "BalanceTransfer": topic("BalanceTransfer(address,address,uint256,uint256)"),
    "UserEModeSet": topic("UserEModeSet(address,uint8)"),
    "LiquidationCall": topic("LiquidationCall(address,address,address,uint256,uint256,address,bool)"),
}


class Block:
    def __init__(self, number, salt, parent_hash, logs, deltas, feeds=None, liq=None):
        self.number, self.salt, self.parent_hash = number, salt, parent_hash
        self.feeds = feeds or {}     # feed -> (round_id, answer, started_at, updated_at) as of this block
        self.liq = liq or {}         # asset -> (total_supply, total_debt) in tokens as of this block
        self.hash = "0x" + hashlib.sha256(f"{number}:{salt}".encode()).hexdigest()
        self.timestamp = 1_700_000_000 + number * 12
        for i, lg in enumerate(logs):
            lg.update(blockNumber=hex(number), blockHash=self.hash, logIndex=hex(i), transactionIndex="0x0",
                      transactionHash="0x" + hashlib.sha256(f"tx{number}:{salt}:{i}".encode()).hexdigest(), removed=False)
        self.logs, self.deltas = logs, deltas   # deltas: {(asset, account): (scaled_supply, scaled_debt, collateral)}

    def header_json(self):
        z32 = "0x" + "00" * 32
        return {"hash": self.hash, "parentHash": self.parent_hash, "sha3Uncles": z32, "miner": "0x" + "00" * 20,
                "stateRoot": z32, "transactionsRoot": z32, "receiptsRoot": z32, "logsBloom": "0x" + "00" * 256,
                "difficulty": "0x0", "number": hex(self.number), "gasLimit": "0x1c9c380", "gasUsed": "0x0",
                "timestamp": hex(self.timestamp), "extraData": "0x", "mixHash": z32, "nonce": "0x0000000000000000",
                "baseFeePerGas": "0x1", "size": "0x200", "transactions": [], "uncles": []}


def log(emitter, topics, data): return {"address": emitter, "topics": topics, "data": h(data)}
def supply(who, amount, asset=WETH):
    return log(POOL, [EV["Supply"], addr_topic(asset), addr_topic(who), num_topic(0)], encode(["address", "uint256"], [who, amount]))
def borrow(who, amount, asset=USDC):
    return log(POOL, [EV["Borrow"], addr_topic(asset), addr_topic(who), num_topic(0)],
               encode(["address", "uint256", "uint8", "uint256"], [who, amount, 2, 1]))
def reserve_update(n): return log(POOL, [EV["ReserveDataUpdated"], addr_topic(WETH)], encode(["uint256"] * 5, [10**25, 0, 2 * 10**25, 10**27 + n, 10**27 + 2 * n]))
def atoken_transfer(frm, to, v): return log(AWETH, [EV["BalanceTransfer"], addr_topic(frm), addr_topic(to)], encode(["uint256", "uint256"], [v, 10**27]))
def liquidation(user, usdc_amount):
    return log(POOL, [EV["LiquidationCall"], addr_topic(WETH), addr_topic(USDC), addr_topic(user)],
               encode(["uint256", "uint256", "address", "bool"], [usdc_amount * 10**6, 10**18, CAROL, False]))
def emode_set(who, cat): return log(POOL, [EV["UserEModeSet"], addr_topic(who)], encode(["uint8"], [cat]))


def derive_feeds(parent, timestamp):
    """Feed state for a new block on top of `parent`: heartbeat / deviation rules, frozen feeds, sequencer status."""
    out = dict(parent.feeds)
    for asset, feed in FEED_OF.items():
        rid, ans, _, upd = out[feed]
        if asset in FROZEN:
            continue
        target = PRICES[asset]
        if timestamp - upd >= HEARTBEAT_S or abs(target - ans) * 10_000 >= DEVIATION_BPS * ans:
            out[feed] = (rid + 1, target, timestamp, timestamp)
    rid, ans, started, upd = out[SEQFEED]
    if SEQ_STATUS != ans:
        out[SEQFEED] = (rid + 1, SEQ_STATUS, timestamp, timestamp)
    return out


def derive_liq(parent):
    out = dict(parent.liq)
    for a, (ds, dd) in LIQ_DRIFT.items():
        s, d = out[a]
        s += ds
        out[a] = (s, min(d + dd, s))       # debt can never exceed supply: utilization saturates at 100%
    for a, v in list(LIQ_SET.items()):
        out[a] = v
    LIQ_SET.clear()
    return out


def genesis_feeds(ts):
    f = {feed: (PHASE + 1, PRICES[a], ts, ts) for a, feed in FEED_OF.items()}
    f[SEQFEED] = (PHASE + 1, 0, ts - 100_000, ts - 100_000)
    return f


def mine(n=1, logs=None):
    """Append n empty blocks to the canonical chain (each 12 s later). Feeds update by the rules above."""
    with LOCK:
        for _ in range(n):
            parent = CHAIN[-1]
            MINE_SEQ[0] += 1
            number = parent.number + 1
            ts = 1_700_000_000 + number * 12
            CHAIN.append(Block(number, f"M{MINE_SEQ[0]}", parent.hash, [], {}, derive_feeds(parent, ts), derive_liq(parent)))


def build_chain_a():
    g0 = Block(0, "g", "0x" + "00" * 32, [], {}, None)
    g0.feeds = genesis_feeds(g0.timestamp)
    g0.liq = dict(LIQ0)
    chain = [g0]
    scripted = {  # block -> (logs, deltas)
        5:  ([supply(ALICE, 100)],                    {(WETH, ALICE): (100 * WETH_U, 0, True)}),            # 10 WETH
        9:  ([borrow(ALICE, 50)],                     {(USDC, ALICE): (0, 50 * USDC_U, False)}),            # 7,500 USDC
        12: ([emode_set(CAROL, 1)],                   {}),
        13: ([supply(CAROL, 100, WSTETH)],            {(WSTETH, CAROL): (100 * WETH_U, 0, True)}),          # 10 wstETH
        14: ([borrow(CAROL, 80, WETH)],               {(WETH, CAROL): (0, 80 * WETH_U, False)}),            # 8 WETH
        16: ([supply(DAVE, 1_900_000, USDC)],         {(USDC, DAVE): (1_900_000 * 10**6, 0, True)}),        # ~2.0M USDC deposit
        20: ([supply(BOB, 10)],                       {(WETH, BOB): (10 * WETH_U, 0, True)}),               # 1 WETH
        30: ([reserve_update(30), liquidation(ALICE, 2_500)], {}),
        33: ([supply(BOB, 60), reserve_update(33)],   {(WETH, BOB): (70 * WETH_U, 0, True)}),
        35: ([atoken_transfer(ALICE, BOB, 40)],       {(WETH, ALICE): (60 * WETH_U, 0, True), (WETH, BOB): (110 * WETH_U, 0, True)}),
    }
    for n in range(1, 41):
        logs, deltas = scripted.get(n, ([], {}))
        chain.append(Block(n, "A", chain[-1].hash, logs, deltas,
                           derive_feeds(chain[-1], 1_700_000_000 + n * 12), derive_liq(chain[-1])))
    return chain


LOCK = threading.Lock()
CHAIN = build_chain_a()


def reorg():
    """Fork B: keep blocks <= 32, then a different history (Bob's supply never happened; Alice borrows more)."""
    global CHAIN
    with LOCK:
        base = CHAIN[:33]
        scripted = {34: ([borrow(ALICE, 999)], {(USDC, ALICE): (0, 999 * USDC_U, False)}),
                    36: ([supply(BOB, 7)], {(WETH, BOB): (17 * WETH_U, 0, True)})}
        for n in range(33, 39):
            logs, deltas = scripted.get(n, ([], {}))
            base.append(Block(n, "B", base[-1].hash, logs, deltas, derive_feeds(base[-1], 1_700_000_000 + n * 12), derive_liq(base[-1])))
        CHAIN = base


def resolve(blk):
    """eth_call block parameter -> Block (hash object, hex number, or 'latest')."""
    if isinstance(blk, dict) and blk.get("blockHash"):
        return next((b for b in CHAIN if b.hash == blk["blockHash"]), CHAIN[-1])
    if isinstance(blk, str) and blk.startswith("0x"):
        n = int(blk, 16)
        return CHAIN[n] if n < len(CHAIN) else CHAIN[-1]
    return CHAIN[-1]


def rate_at(asset, util):
    p = RATE[asset]
    if util <= p["opt"]:
        return p["base"] + p["s1"] * util / p["opt"]
    return p["base"] + p["s1"] + p["s2"] * (util - p["opt"]) / (1 - p["opt"])


def reserve_totals(block, asset):
    s, d = block.liq[asset]
    return s, d, s - d          # supply, debt, cash (tokens)


def price_at(block, asset):
    """What Aave's oracle returns: the feed's latest answer as of that block."""
    return block.feeds[FEED_OF[asset]][1]


def feed_rounds(feed):
    seen, out = set(), []
    for b in CHAIN:
        r = b.feeds.get(feed)
        if r and r[0] not in seen:
            seen.add(r[0]); out.append(r)
    return out


def state_at(block):
    state = {}
    for blk in CHAIN[: block.number + 1]:
        state.update(blk.deltas)
    return state


def truth():
    s = state_at(CHAIN[-1])
    return {f"{a}|{u}": [int(v[0]), int(v[1]), bool(v[2])] for (a, u), v in s.items()}


# ---- independent, literal port of Aave's GenericLogic.calculateUserAccountData (for getUserAccountData) ----
def ray_mul(a, b): return (a * b + RAY // 2) // RAY
def percent_mul(v, p): return (v * p + 5000) // 10000
def wad_div(a, b): return (a * 10**18 + b // 2) // b


def user_account_data(user, state, block):
    emode = USER_EMODE.get(user, 0)
    total_coll = total_debt = avg_lt = 0
    for asset, _a, _v, _s, dec in RESERVES:
        sup, debt, coll = state.get((asset, user), (0, 0, False))
        if sup == 0 and debt == 0:
            continue
        cfg = CONFIG[asset]
        in_cat = emode != 0 and cfg["emode"] == emode
        lt = EMODE_CATS[emode]["lt"] if in_cat else cfg["lt"]
        price = price_at(block, asset)
        unit = 10 ** dec
        if lt != 0 and coll and sup:
            base = price * ray_mul(sup, NORM_INCOME[asset]) // unit
            total_coll += base
            avg_lt += base * lt
        if debt:
            total_debt += price * ray_mul(debt, NORM_DEBT[asset]) // unit
    avg_lt = avg_lt // total_coll if total_coll else 0
    hf = 2**256 - 1 if total_debt == 0 else wad_div(percent_mul(total_coll, avg_lt), total_debt)
    return total_coll, total_debt, 0, avg_lt, 0, hf


def call(to, data, block):
    to = to.lower(); s4 = data[:4]
    if to == ADDRESSES_PROVIDER.lower():
        if s4 == sel("getPool()"): return encode(["address"], [POOL])
        if s4 == sel("getPoolDataProvider()"): return encode(["address"], [DATA_PROVIDER])
        if s4 == sel("getPriceOracle()"): return encode(["address"], [ORACLE])
    if to == ORACLE and s4 == sel("getAssetPrice(address)"):
        (a,) = decode(["address"], data[4:])
        return encode(["uint256"], [price_at(block, a.lower())])
    if to == ORACLE and s4 == sel("getSourceOfAsset(address)"):
        (a,) = decode(["address"], data[4:])
        return encode(["address"], [FEED_OF[a.lower()]])
    if to in FEED_META:
        desc, dec = FEED_META[to]
        if s4 == sel("decimals()"): return encode(["uint8"], [dec])
        if s4 == sel("description()"): return encode(["string"], [desc])
        if s4 == sel("latestRoundData()"):
            rid, ans, started, upd = block.feeds[to]
            return encode(["uint80", "int256", "uint256", "uint256", "uint80"], [rid, ans, started, upd, rid])
        if s4 == sel("getRoundData(uint80)"):
            (want,) = decode(["uint80"], data[4:])
            r = next((x for x in feed_rounds(to) if x[0] == want), None)
            if r is None: raise ValueError("No data present")
            return encode(["uint80", "int256", "uint256", "uint256", "uint80"], [r[0], r[1], r[2], r[3], r[0]])
    if to == POOL:
        if s4 == sel("getReservesList()"): return encode(["address[]"], [[r[0] for r in RESERVES]])
        if s4 == sel("getReserveNormalizedIncome(address)"):
            (a,) = decode(["address"], data[4:]); return encode(["uint256"], [NORM_INCOME[a.lower()]])
        if s4 == sel("getReserveNormalizedVariableDebt(address)"):
            (a,) = decode(["address"], data[4:]); return encode(["uint256"], [NORM_DEBT[a.lower()]])
        if s4 == sel("getEModeCategoryData(uint8)"):
            (i,) = decode(["uint8"], data[4:])
            c = EMODE_CATS.get(i)
            if not c: raise ValueError("no such eMode category")
            return encode(["(uint16,uint16,uint16,address,string)"], [(c["ltv"], c["lt"], c["bonus"], "0x" + "00" * 20, c["label"])])
        if s4 == sel("getUserAccountData(address)"):
            (u,) = decode(["address"], data[4:])
            return encode(["uint256"] * 6, list(user_account_data(u.lower(), state_at(block), block)))
        if s4 in (sel("getEModeCategoryCollateralBitmap(uint8)"), sel("getReserveData(address)")):
            raise ValueError("not a v3.2+ pool")      # exercise the legacy path
    if to == DATA_PROVIDER:
        if s4 == sel("getReserveTokensAddresses(address)"):
            (asset,) = decode(["address"], data[4:])
            r = next(x for x in RESERVES if x[0] == asset.lower())
            return encode(["address", "address", "address"], [r[1], "0x" + "00" * 20, r[2]])
        if s4 == sel("getReserveConfigurationData(address)"):
            (asset,) = decode(["address"], data[4:])
            r = next(x for x in RESERVES if x[0] == asset.lower()); c = CONFIG[r[0]]
            return encode(["uint256"] * 5 + ["bool"] * 5, [r[4], c["ltv"], c["lt"], c["bonus"], c["rf"], True, True, False, True,
                                                           r[0] in FROZEN_RESERVE])
        if s4 == sel("getReserveData(address)"):
            (asset,) = decode(["address"], data[4:]); a = asset.lower()
            dec = next(x for x in RESERVES if x[0] == a)[4]
            s, d, cash = reserve_totals(block, a)
            u = d / s if s else 0.0
            br = rate_at(a, u)
            sr = br * u * (1 - CONFIG[a]["rf"] / 10_000)
            return encode(["uint256"] * 11 + ["uint40"], [0, 0, int(s * 10**dec), 0, int(d * 10**dec), int(sr * RAY), int(br * RAY), 0, 0,
                                                          NORM_INCOME[a], NORM_DEBT[a], block.timestamp])
        if s4 == sel("getReserveCaps(address)"):
            (asset,) = decode(["address"], data[4:]); c = CAPS[asset.lower()]
            return encode(["uint256", "uint256"], [c["borrow"], c["supply"]])
        if s4 == sel("getPaused(address)"):
            (asset,) = decode(["address"], data[4:]); return encode(["bool"], [asset.lower() in PAUSED_RESERVE])
        if s4 == sel("getInterestRateStrategyAddress(address)"):
            (asset,) = decode(["address"], data[4:]); return encode(["address"], [STRATEGY[asset.lower()]])
        if s4 == sel("getReserveEModeCategory(address)"):
            (asset,) = decode(["address"], data[4:]); return encode(["uint256"], [CONFIG[asset.lower()]["emode"]])
        if s4 == sel("getUserReserveData(address,address)"):
            asset, user = decode(["address", "address"], data[4:])
            sup, debt, coll = state_at(block).get((asset.lower(), user.lower()), (0, 0, False))
            return encode(["uint256", "uint256", "uint256", "uint256", "uint256", "uint256", "uint256", "uint40", "bool"],
                          [sup, 0, debt, 0, debt, 0, 0, 0, coll])
    for a, strat in STRATEGY.items():
        if to == strat:
            p = RATE[a]
            if s4 == sel("OPTIMAL_USAGE_RATIO()"): return encode(["uint256"], [int(p["opt"] * RAY)])
            if s4 == sel("getBaseVariableBorrowRate()"): return encode(["uint256"], [int(p["base"] * RAY)])
            if s4 == sel("getVariableRateSlope1()"): return encode(["uint256"], [int(p["s1"] * RAY)])
            if s4 == sel("getVariableRateSlope2()"): return encode(["uint256"], [int(p["s2"] * MISREAD.get(a, 1.0) * RAY)])
            raise ValueError("strategy v2 getters not implemented in the mock")
    for r in RESERVES:
        if to == r[0]:
            if s4 == sel("symbol()"): return encode(["string"], [r[3]])
            if s4 == sel("decimals()"): return encode(["uint8"], [r[4]])
            if s4 == sel("balanceOf(address)"):
                (who,) = decode(["address"], data[4:])
                if who.lower() == r[1]:                       # the aToken's underlying balance = cash
                    return encode(["uint256"], [int(reserve_totals(block, r[0])[2] * 10 ** r[4])])
                return encode(["uint256"], [0])
        if to == r[1] and s4 == sel("scaledBalanceOf(address)"):
            (user,) = decode(["address"], data[4:])
            return encode(["uint256"], [state_at(block).get((r[0], user.lower()), (0, 0, False))[0]])
    if to == MULTICALL3 and s4 == sel("aggregate3((address,bool,bytes)[])"):
        (calls,) = decode(["(address,bool,bytes)[]"], data[4:])
        out = []
        for t, allow, cd in calls:
            try:
                out.append((True, call(t, cd, block)))
            except Exception:
                if not allow:
                    raise
                out.append((False, b""))
        return encode(["(bool,bytes)[]"], [out])
    raise ValueError(f"unhandled call to {to} selector {s4.hex()}")


def rpc(method, params):
    with LOCK:
        if method == "eth_chainId": return "0x1"
        if method == "eth_blockNumber": return hex(CHAIN[-1].number)
        if method == "eth_getBlockByNumber":
            n = params[0]
            blk = CHAIN[-1] if n == "latest" else (CHAIN[int(n, 16)] if int(n, 16) < len(CHAIN) else None)
            return blk.header_json() if blk else None
        if method == "eth_getLogs":
            f = params[0]
            addrs = f.get("address"); addrs = [addrs] if isinstance(addrs, str) else addrs
            t0 = (f.get("topics") or [[]])[0]; t0 = [t0] if isinstance(t0, str) else t0
            if "blockHash" in f: blocks = [b for b in CHAIN if b.hash == f["blockHash"]]
            else: blocks = [b for b in CHAIN if int(f["fromBlock"], 16) <= b.number <= int(f["toBlock"], 16)]
            return [lg for b in blocks for lg in b.logs
                    if (not addrs or lg["address"].lower() in [a.lower() for a in addrs]) and (not t0 or lg["topics"][0] in t0)]
        if method == "eth_call":
            tx, blk = params[0], params[1] if len(params) > 1 else "latest"
            raw = tx.get("input") or tx.get("data")
            return h(call(tx["to"], bytes.fromhex(raw[2:]), resolve(blk)))
    raise ValueError(f"unsupported method {method}")


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
    def do_GET(self):
        if self.path == "/admin/truth": return self._send(truth())
        if self.path.startswith("/ref/"):
            a = SYMBOL_TO_ASSET.get(self.path[5:].upper())
            if a is None: return self._send({"error": "unknown symbol"}, 404)
            return self._send({"price": REF_OVERRIDE.get(a, PRICES[a] / 1e8)})
        if self.path == "/admin/state":
            head = CHAIN[-1]
            return self._send({"head": head.number, "ts": head.timestamp, "frozen": sorted(FROZEN), "sequencer": SEQ_STATUS,
                               "liquidity": {r[3]: head.liq[r[0]] for r in RESERVES},
                               "feeds": {FEED_META[f][0]: {"round": r[0] - PHASE, "answer": r[1], "updated_at": r[3]} for f, r in head.feeds.items()}})
        self._send({"error": "not found"}, 404)
    def do_POST(self):
        u = urlparse(self.path)
        if u.path == "/admin/reorg":
            reorg(); return self._send({"ok": True, "head": CHAIN[-1].number})
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/admin/price":      # market price moves; one block is mined so the feed can react
            PRICES[SYMBOL_TO_ASSET[q["asset"].upper()]] = int(float(q["usd"]) * 10**8)
            mine(int(q.get("mine", 1)))
            return self._send({"ok": True, "head": CHAIN[-1].number, "market_usd": {r[3]: PRICES[r[0]] / 1e8 for r in RESERVES}})
        if u.path == "/admin/mine":
            mine(int(q.get("n", 1))); return self._send({"ok": True, "head": CHAIN[-1].number})
        if u.path in ("/admin/freeze", "/admin/unfreeze"):
            a = SYMBOL_TO_ASSET[q["asset"].upper()]
            (FROZEN.add if u.path.endswith("/freeze") else FROZEN.discard)(a)
            return self._send({"ok": True, "frozen": sorted(r[3] for r in RESERVES if r[0] in FROZEN)})
        if u.path == "/admin/sequencer":
            global SEQ_STATUS
            SEQ_STATUS = 1 if q["status"] == "down" else 0
            mine(int(q.get("mine", 1))); return self._send({"ok": True, "head": CHAIN[-1].number, "status": q["status"]})
        if u.path == "/admin/ref":        # market reference price (e.g. a DEX) independent of the Chainlink feed
            REF_OVERRIDE[SYMBOL_TO_ASSET[q["asset"].upper()]] = float(q["usd"])
            return self._send({"ok": True})
        if u.path == "/admin/drift":      # per-block drift of a reserve's totals (tokens), applies to blocks mined from now on
            a = SYMBOL_TO_ASSET[q["asset"].upper()]
            LIQ_DRIFT[a] = (float(q.get("supply", 0)), float(q.get("debt", 0)))
            return self._send({"ok": True, "drift": {r[3]: LIQ_DRIFT.get(r[0]) for r in RESERVES}})
        if u.path == "/admin/liquidity":  # set totals at the next mined block
            a = SYMBOL_TO_ASSET[q["asset"].upper()]
            LIQ_SET[a] = (float(q["supply"]), float(q["debt"]))
            return self._send({"ok": True})
        if u.path == "/admin/param":      # governance changes something
            a = SYMBOL_TO_ASSET[q["asset"].upper()]; f, v = q["field"], q["value"]
            if f in ("ltv", "lt", "bonus", "rf"): CONFIG[a][f] = int(v)
            elif f in ("supply_cap", "borrow_cap"): CAPS[a][f.split("_")[0]] = int(v)
            elif f in ("opt", "base", "s1", "s2"): RATE[a][f] = float(v)
            elif f == "freeze": (FROZEN_RESERVE.add if v == "1" else FROZEN_RESERVE.discard)(a)
            elif f == "pause": (PAUSED_RESERVE.add if v == "1" else PAUSED_RESERVE.discard)(a)
            elif f == "misread_slope2": MISREAD[a] = float(v)
            else: return self._send({"error": f"unknown field {f}"}, 400)
            return self._send({"ok": True})
        if u.path == "/admin/ref_clear":
            REF_OVERRIDE.clear(); return self._send({"ok": True})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        def one(req):
            try: return {"jsonrpc": "2.0", "id": req["id"], "result": rpc(req["method"], req.get("params", []))}
            except Exception as e:
                print("RPC ERROR", req.get("method"), e, file=sys.stderr)
                return {"jsonrpc": "2.0", "id": req["id"], "error": {"code": -32000, "message": str(e)}}
        self._send([one(r) for r in body] if isinstance(body, list) else one(body))


if __name__ == "__main__":
    print(f"mock Aave RPC on http://127.0.0.1:{PORT}  (head {CHAIN[-1].number})", flush=True)
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
