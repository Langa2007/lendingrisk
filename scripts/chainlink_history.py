#!/usr/bin/env python3
"""
Download recent rounds of ONE Chainlink feed into a CSV, ready for `tahadhari oracle replay --csv`.

  python scripts/chainlink_history.py 0x<feed proxy> --rounds 500 --grid 60 --out eth_usd.csv
  tahadhari oracle replay --csv eth_usd.csv --symbol "ETH / USD"

How: latestRoundData() gives the newest round id; getRoundData(id - 1), (id - 2) ... walk backwards. These are plain
eth_calls against the CURRENT state, so no archive node is needed (a feed proxy keeps every round of its current
phase). It stops at the start of the current phase or when a round cannot be read. Rounds from earlier phases
(after an aggregator upgrade) are not included.

--grid SECONDS   resample to a regular time grid (forward-filling the latest round), which is what staleness needs:
                 the replay columns are  ts,oracle,updated_at  (add a `ref` column yourself, or use --ref).
--ref FILE.csv   CSV with  ts,ref  (market reference prices); the latest ref at-or-before each grid time is attached.
                 To replay a real depeg you need a market reference series (a DEX TWAP export from Dune, a CEX
                 candle file, ...). This script cannot invent one.
"""
import argparse
import bisect
import csv
import os
import sys

from web3 import Web3

ABI = [
    {"type": "function", "name": n, "stateMutability": "view", "inputs": i, "outputs": o}
    for n, i, o in [
        ("decimals", [], [{"type": "uint8"}]),
        ("description", [], [{"type": "string"}]),
        ("latestRoundData", [], [{"type": t} for t in ("uint80", "int256", "uint256", "uint256", "uint80")]),
        ("getRoundData", [{"name": "r", "type": "uint80"}], [{"type": t} for t in ("uint80", "int256", "uint256", "uint256", "uint80")]),
    ]
]
MASK = (1 << 64) - 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("feed")
    ap.add_argument("--rpc", default=os.environ.get("RPC_URL", "").split(",")[0])
    ap.add_argument("--rounds", type=int, default=300)
    ap.add_argument("--grid", type=int, default=0)
    ap.add_argument("--ref", help="CSV with ts,ref")
    ap.add_argument("--until", type=int, default=0, help="grid end (unix); default = latest block time, so a feed that "
                    "has stopped updating shows its growing staleness")
    ap.add_argument("--out", default="-")
    a = ap.parse_args()
    if not a.rpc:
        print("set RPC_URL or pass --rpc", file=sys.stderr)
        return 2

    w3 = Web3(Web3.HTTPProvider(a.rpc, request_kwargs={"timeout": 30}))
    c = w3.eth.contract(address=Web3.to_checksum_address(a.feed), abi=ABI)
    dec, desc = c.functions.decimals().call(), c.functions.description().call()
    latest = c.functions.latestRoundData().call()
    rid = latest[0]
    print(f"{desc}: decimals {dec}, latest round {rid & MASK} (phase {rid >> 64})", file=sys.stderr)

    rounds = [(latest[3], rid, latest[1])]
    for i in range(1, a.rounds):
        r = rid - i
        if (r & MASK) < 1:
            break
        try:
            d = c.functions.getRoundData(r).call()
        except Exception as e:  # round missing / phase start: stop cleanly
            print(f"stopped at round {r & MASK}: {type(e).__name__}", file=sys.stderr)
            break
        if d[3] == 0:           # an incomplete round has updatedAt = 0
            break
        rounds.append((d[3], r, d[1]))
    rounds.sort()
    print(f"fetched {len(rounds)} rounds, {rounds[0][0]} .. {rounds[-1][0]}", file=sys.stderr)

    out = sys.stdout if a.out == "-" else open(a.out, "w", newline="")
    w = csv.writer(out)
    refs = []
    if a.ref:
        with open(a.ref, newline="") as f:
            refs = sorted((int(float(r["ts"])), float(r["ref"])) for r in csv.DictReader(f))
    ref_ts = [t for t, _ in refs]

    def ref_at(t):
        i = bisect.bisect_right(ref_ts, t) - 1
        return refs[i][1] if i >= 0 else ""

    if a.grid <= 0:
        w.writerow(["updated_at", "round_id", "answer", "decimals"])
        for upd, r, ans in rounds:
            w.writerow([upd, r, ans, dec])
    else:
        w.writerow(["ts", "oracle", "ref", "updated_at"])
        times = [r[0] for r in rounds]
        end = a.until or int(w3.eth.get_block("latest")["timestamp"])
        for t in range(rounds[0][0], max(end, rounds[-1][0]) + 1, a.grid):
            i = bisect.bisect_right(times, t) - 1
            upd, _, ans = rounds[i]
            w.writerow([t, ans / 10**dec, ref_at(t), upd])
    if out is not sys.stdout:
        out.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
