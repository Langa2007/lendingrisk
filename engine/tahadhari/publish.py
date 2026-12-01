"""Compute the headline metrics and publish them (Postgres risk_snapshot + Redis stream:metric, metric.v1)."""
from __future__ import annotations

import json
import time

import numpy as np

from . import db
from .book import Book
from .depth import CloseFactorPolicy, depth_curve, exposure_by_asset
from .priority import PriorityIndex
from .report import hf_histogram
from .settings import Settings

STREAM_METRIC = "stream:metric"
DEFAULT_MOVES = (0.05, 0.10, 0.20, 0.30)


def compute_metrics(book: Book, policy: CloseFactorPolicy, moves=DEFAULT_MOVES, top_assets: int = 6) -> list[dict]:
    """Flat list of {metric, params, value, unit} for the current Book."""
    out: list[dict] = []
    add = lambda metric, value, unit, **params: out.append(
        {"metric": metric, "params": params, "value": float(value), "unit": unit})

    total_debt = float(book.dsum.sum())
    hf = book.hf()
    idx = PriorityIndex(hf)
    add("health.accounts_with_debt", book.with_debt().sum(), "count")
    add("health.total_debt_usd", total_debt, "usd")
    add("health.total_collateral_usd", book.csum.sum(), "usd")
    for tier, n in idx.tiers().items():
        add("health.accounts_by_tier", n, "count", tier=tier)
    for row in hf_histogram(book):
        add("health.debt_share_by_hf_bin", row["debt_share"], "ratio", bin=row["bin"])
    if total_debt > 0:
        order = np.sort(book.dsum)[::-1]
        add("concentration.top1_debt_share", order[0] / total_debt, "ratio")
        add("concentration.top10_debt_share", order[:10].sum() / total_debt, "ratio")
        shares = book.dsum / total_debt
        add("concentration.hhi_debt", float((shares**2).sum()), "index")

    for sym, _w, _d in exposure_by_asset(book)[:top_assets]:
        for p in depth_curve(book, sym, moves, mode="price", policy=policy):
            add("depth.liquidatable_debt_usd", p.liquidatable_debt_usd, "usd", asset=sym, move=p.move, mode="price")
            add("depth.liquidatable_debt_ratio", p.ratio, "ratio", asset=sym, move=p.move, mode="price")
            add("depth.repayable_debt_usd", p.repayable_debt_usd, "usd", asset=sym, move=p.move, mode="price")
            add("depth.naive_shortfall_usd", p.naive_shortfall_usd, "usd", asset=sym, move=p.move, mode="price")
    return out


def publish_metrics(settings: Settings, conn, block_number: int, ts: int, metrics: list[dict], redis_client=None) -> int:
    """Write metrics to risk_snapshot and (if Redis is configured) to stream:metric (metric.v1). Returns rows written."""
    now = int(time.time())
    ts_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts or now))
    trace = f"{settings.chain_id}-{block_number}-{now}"
    ahash = settings.assumptions_hash()
    rows = [(ts or now, settings.protocol, settings.chain_id, m["metric"], json.dumps(m["params"], sort_keys=True),
             m["value"], block_number) for m in metrics]
    db.write_risk_snapshots(conn, rows)
    if redis_client is not None:
        pipe = redis_client.pipeline()
        for m in metrics:
            msg = {"schema_version": 1, "trace_id": trace, "protocol": settings.protocol, "chain_id": settings.chain_id,
                   "block_number": block_number, "ts": ts_iso, "metric": m["metric"], "params": m["params"],
                   "value": m["value"], "unit": m["unit"], "assumptions_hash": ahash}
            pipe.xadd(STREAM_METRIC, {"data": json.dumps(msg)}, maxlen=50_000, approximate=True)
        pipe.execute()
    return len(rows)


def publish(settings: Settings, conn, book: Book, metrics: list[dict], redis_client=None) -> int:
    """Publish the risk-engine metrics for a Book."""
    return publish_metrics(settings, conn, book.block_number, book.ts, metrics, redis_client)
