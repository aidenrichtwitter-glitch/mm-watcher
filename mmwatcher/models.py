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
class Swap:
    """An on-chain DEX swap by ONE watched wallet: in one atomic tx it gave `sold` and got `bought`. A definite trade (not a guess)."""
    chain: str
    tx: str
    ts: float
    key: str
    entity: str
    wallet: str
    sold_symbol: str
    sold_amount: float
    sold_token: str
    bought_symbol: str
    bought_amount: float
    bought_token: str
    usd: Optional[float]                # USD value of the swap (the priced side; the larger one if both are priced)
    venue: str = ""                     # e.g. "Uniswap", "Jupiter" ("" if unknown)
    confirmed_event: bool = False       # True = a DEX Swap event/program was seen in the tx (not just two transfer legs)
    baseline: bool = False

@dataclass
class Alert:
    key: str
    ts: float
    chain: str
    kind: str       # deposit | withdrawal | out | in | bmove | swap | perp | internal (backfill only: hop between one firm's own wallets, never counted)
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
    # --- bot-practice / upgrade fields
    tier: str = ""              # notify | silent | digest  (see tiers.py)
    side: str = ""              # swaps: buy | sell | swap ; matched flows: likely_sold | likely_bought
    badges: List[str] = field(default_factory=list)    # short context tags appended to the line (anomaly, matched flow, base rate)
    # --- aggregate threshold (aggregate.py)
    sub: bool = False           # below the single-transfer minimum: recorded (net flow, digest) but never posted on its own
    parts: List[dict] = field(default_factory=list)    # aggregate alerts: the member transfers [{key, ts, tx, chain, usd, amount}]
    # --- counterparty class (kinds out/in): "unknown" = unlabeled wallet (possible client/OTC), "firm" = a tracked wallet of another firm.
    cp_kind: str = ""           # "" on rows written before this field existed: classified at read time (see classify.py)
    cp_addr: str = ""           # full counterparty address (cp is only the label / shortened form)

    def to_dict(self): return asdict(self)
    @staticmethod
    def from_dict(d):
        known = Alert.__dataclass_fields__
        return Alert(**{k: v for k, v in d.items() if k in known})

@dataclass
class Message:
    html: str
    plain: str
    alerts: List[Alert]
    reply_to: Optional[int] = None      # Telegram message_id to reply to (price follow-ups)
    kind: str = "alert"                 # alert | followup | digest | weekly | perp | edit
    silent: bool = False                # Telegram disable_notification
    topic: str = ""                     # thread key -> telegram.threads[topic] (forum groups only); default = kind
    photo: Optional[bytes] = None       # PNG for sendPhoto (weekly chart); html is then the caption
    edit_of: Optional[int] = None       # editMessageText target message_id (matched-flow upgrade)
    buttons: Optional[List[List[dict]]] = None   # inline URL keyboard rows [[{"text":..,"url":..}]] (Telegram reply_markup)
    category: str = ""                  # BTC | ETH | Stables | Hyperliquid | Digest | "" -> telegram.topics routing (only when features.topics_routing)
    chart_req: Optional[dict] = None    # whale card: {symbol, ts, label} -> the batcher may attach a mini chart (photo)

@dataclass
class Delivery:
    """Result of Sink.send(). message_id is set by sinks that can return one (Telegram)."""
    ok: bool
    message_id: Optional[int] = None
