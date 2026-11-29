"""Configuration from environment (and the repo's .env)."""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .depth import CloseFactorPolicy


def load_env() -> None:
    """Load KEY=VALUE lines from the nearest .env above this file (does not override real env vars)."""
    here = Path(__file__).resolve()
    for parent in [here.parent, *here.parents]:
        f = parent / ".env"
        if f.exists():
            for line in f.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip())
            return


@dataclass
class Settings:
    database_url: str = ""
    rpc_url: str = ""
    redis_url: str = ""
    chain_id: int = 1
    protocol: str = "aave_v3"
    addresses_provider: str = "0x2f39d218133AFaB8F2B819B1066c7E434Ad94E9e"
    close_factor: CloseFactorPolicy = field(default_factory=CloseFactorPolicy)
    emode_scan: int = 25   # how many eMode category ids to probe (1..N)

    @classmethod
    def from_env(cls) -> Settings:
        load_env()
        g = os.environ.get
        return cls(
            database_url=g("DATABASE_URL", ""),
            rpc_url=(g("RPC_URL", "").split(",")[0]).strip(),
            redis_url=g("REDIS_URL", ""),
            chain_id=int(g("CHAIN_ID", "1")),
            addresses_provider=g("AAVE_V3_ADDRESSES_PROVIDER", cls.addresses_provider),
            close_factor=CloseFactorPolicy(
                default=float(g("CLOSE_FACTOR_DEFAULT", "0.5")),
                full_below_hf=float(g("CLOSE_FACTOR_FULL_BELOW_HF", "0.95")),
                full_if_position_below_usd=float(g("CLOSE_FACTOR_DUST_USD", "2000")),
            ),
            emode_scan=int(g("EMODE_SCAN", "25")),
        )

    def assumptions_hash(self) -> str:
        """Stable fingerprint of every assumption that changes a metric's value (goes into metric.v1)."""
        blob = json.dumps({"close_factor": asdict(self.close_factor)}, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()[:16]

    def require(self, *names: str) -> None:
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise SystemExit(f"Missing configuration: {', '.join(missing)} (set in .env; see .env.example)")
