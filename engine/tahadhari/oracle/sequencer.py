"""L2 sequencer uptime feed (Chainlink): answer 0 = sequencer up, 1 = down; startedAt = when the CURRENT status began.

While the sequencer is down, on-chain prices are frozen and users cannot act; right after it recovers, the first
updates and the first liquidation race are chaotic. Chainlink recommends refusing to use prices until a grace period
(commonly one hour) after recovery.
"""
from __future__ import annotations


def classify_sequencer(answer: int, started_at: int, now: int, grace_s: int = 3600) -> tuple[str, int]:
    """(state, seconds_in_state): "down" | "grace" | "ok"."""
    since = max(0, now - started_at)
    if answer != 0:
        return "down", since
    if since <= grace_s:
        return "grace", since
    return "ok", since
