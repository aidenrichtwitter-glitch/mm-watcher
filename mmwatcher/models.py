"""Plain data types shared by all modules (chains emit Observations, rules turn them into Alerts)."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from typing import Dict, List, Optional

EVM_CHAINS = {"ethereum", "base", "arbitrum", "bsc"}

def norm_addr(chain: str, addr: str) -> str:
    """Canonical key for an address (EVM addresses are case-insensitive)."""
    return addr.lower() if chain in EVM_CHAINS else addr

@dataclass
class Counterparty:
    addr: str
    amount: float = 0.0                 # how much of the asset this counterparty got/gave (Solana multi-party txs)
    exchange_tag: Optional[str] = None  # exchange name if the chain data source itself labels it (e.g. Blockscout tag)
    is_contract: bool = False
    label: Optional[str] = None         # e.g. ENS name

@dataclass
class Transfer:
    """One asset movement into/out of ONE watched wallet (Ethereum-style chains, Solana)."""
    chain: str
    tx: str
    ts: float
    key: str                    # dedupe key, identical across wallets for the same on-chain movement
    entity: str
    wallet: str
    direction: str              # 'sent' | 'recv'
    symbol: str
    amount: float
    usd: Optional[float]
    counterparties: List[Counterparty] = field(default_factory=list)
    token: str = ""             # token contract / mint ("" for the chain's native coin) - used for chart links and price follow-ups
    baseline: bool = False      # True = pre-existing history seen on the first poll: feeds history only, never alerts

@dataclass
class UtxoTx:
    """A Bitcoin transaction as seen from a polled address. ins/outs map address -> satoshis."""
    txid: str
    ts: float
    ins: Dict[str, int]
    outs: Dict[str, int]
    chain: str = "bitcoin"
    baseline: bool = False

@dataclass
class Alert:
    key: str
    ts: float
    chain: str
    kind: str       # deposit | withdrawal | out | in | bmove
    entity: str
    cp: str         # counterparty label (exchange name / short address)
    usd: float
    amt: str        # preformatted "2.5M USDC"
    tx: str
    extra: str = ""
    queued_at: float = 0.0
    # --- enrichment (all optional; older rows/JSON without them still load)
    wallet: str = ""            # the watched wallet involved ("" for Binance-only moves)
    symbol: str = ""
    token: str = ""             # contract / mint, "" for native coins
    amount: float = 0.0         # numeric amount of `symbol`
    size_mult: float = 0.0      # usd / median transfer of this wallet over the last 7d (0 = not enough history)
    dormant_days: float = 0.0   # days since this wallet's previous >= history.min_usd move (0 = not dormant / unknown)

    def to_dict(self): return asdict(self)
    @staticmethod
    def from_dict(d): return Alert(**d)

@dataclass
class Message:
    html: str
    plain: str
    alerts: List[Alert]
    reply_to: Optional[int] = None      # Telegram message_id to reply to (price follow-ups)
    kind: str = "alert"                 # alert | followup | digest

@dataclass
class Delivery:
    """Result of Sink.send(). message_id is set by sinks that can return one (Telegram)."""
    ok: bool
    message_id: Optional[int] = None
