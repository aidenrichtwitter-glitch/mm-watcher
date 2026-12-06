"""The one interface every chain module implements.

To add a chain: subclass Chain, set `name` (must match the `chain` column in watchlist.csv / exchanges.csv and the key under
`chains:` in config.yaml), implement poll(), and register it in chains/__init__.py::CHAIN_FACTORIES.

poll() contract:
  * return NEW observations since the last poll: Transfer (account-style chains) or UtxoTx (Bitcoin-like chains);
  * on the first poll of a wallet/address ("baseline") record the current position in State and emit nothing historical
    (ctx.lookback_sec > 0 relaxes this, for dry-run demos only);
  * never raise for a single failing wallet/API call - catch http.Backoff, log, continue with the next wallet;
  * all HTTP goes through ctx.http (pacing + backoff), prices through ctx.pricing.
"""
from __future__ import annotations
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import List

@dataclass
class Context:
    cfg: object
    registry: object
    pricing: object
    state: object
    http: object
    lookback_sec: float = 0.0          # >0 only in dry mode: treat events newer than this as "new" even on baseline
    health: dict = field(default_factory=dict)
    stopping: bool = False             # set by the engine on SIGTERM; chains stop after the current wallet
    labels: object = None              # labels.AddressLabels (cached exchange-tag lookup) or None
    chain_stop_at: float = 0.0         # >0: soft per-chain deadline (oneshot), checked between wallets by slow chains

    def emit_on_baseline(self, ts: float) -> bool:
        return self.lookback_sec > 0 and ts >= time.time() - self.lookback_sec

class Chain(ABC):
    name = ""
    def __init__(self, ctx: Context):
        self.ctx = ctx
    @property
    def ccfg(self): return self.ctx.cfg["chains"][self.name]
    @abstractmethod
    def poll(self) -> List[object]: ...
