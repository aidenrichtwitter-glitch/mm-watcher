"""Exchange attribution from public address tags, and a cached batch lookup.

Why: the exchange CSVs only know hot wallets (plus Bitget deposit addresses). A firm that pays into a per-customer deposit address
(e.g. "OKX Deposit") or withdraws from a wallet tagged only "Kraken: Hot Wallet 5" would otherwise look like an unlabeled transfer.

Two sources, both free and keyless:
  1. tags embedded in Blockscout transfer lists (often empty), parsed by `exchange_from_tags`;
  2. Blockscout's metadata service, batched per chain (`AddressLabels`), cached in the state DB so oneshot runs stay fast.
     (The plain /addresses/<hash> endpoint returns `metadata: null`; the metadata service is where the tags actually are.)

A tag counts as an exchange only when the NAME resolves to a known venue AND the tag set says exchange / deposit address / hot-cold wallet
(a generic slug, the cexDeposit flag, or a name like 'Kraken: Hot Wallet 5').
That keeps "Beacon Deposit Contract", "Bitget Wallet" (the app) or "Coinbase Commerce" out."""
from __future__ import annotations
import json, logging, re, time
from typing import Dict, Iterable, List, Optional
from .http import Backoff

log = logging.getLogger("mmw.labels")

# canonical venue names; keys are normalised (lowercase, no "exchange"/"deposit"/"hot wallet" words, no trailing digits)
VENUES = {
    "binance": "Binance", "binance us": "Binance US", "coinbase": "Coinbase", "kraken": "Kraken", "okx": "OKX", "okex": "OKX", "bybit": "Bybit",
    "bitget": "Bitget", "kucoin": "KuCoin", "htx": "HTX", "huobi": "HTX", "gate": "Gate.io", "gate.io": "Gate.io", "crypto.com": "Crypto.com",
    "bullish": "Bullish", "bitvavo": "Bitvavo", "bitstamp": "Bitstamp", "gemini": "Gemini", "bitfinex": "Bitfinex", "upbit": "Upbit",
    "bithumb": "Bithumb", "bitpanda": "Bitpanda", "coinspot": "CoinSpot", "revolut": "Revolut", "robinhood": "Robinhood", "hashkey": "HashKey",
    "mexc": "MEXC", "deribit": "Deribit", "bitso": "Bitso", "poloniex": "Poloniex", "lbank": "LBank", "bingx": "BingX", "whitebit": "WhiteBIT",
    "coinex": "CoinEx", "bitflyer": "bitFlyer", "bitmart": "BitMart", "phemex": "Phemex", "backpack": "Backpack", "coinone": "Coinone",
}
EXCHANGE_FLAGS = {"exchange", "deposit-address", "hot-wallet", "cold-wallet"}      # generic Blockscout slugs that say "this is a venue wallet"
_WALLET_NAME = re.compile(r"\b(hot|cold) wallet\b|\bdeposit\b|\bexchange\b", re.I)         # name tags like "Kraken: Hot Wallet 5" (no generic slug on the address)
_STRIP = re.compile(r"\b(exchange|deposit address|deposit|dep|hot wallet|cold wallet|user)\b")

def canon_exchange(name: Optional[str]) -> Optional[str]:
    """'OKX Deposit' / 'Kraken: Hot Wallet 5' / 'Crypto.com Exchange: Hot Wallet' / 'Coinbase10' -> canonical venue, else None."""
    if not name: return None
    s = name.lower().split(":")[0]
    s = _STRIP.sub(" ", s)
    s = re.sub(r"\d+$", "", re.sub(r"\s+", " ", s).strip()).strip()
    return VENUES.get(s)

def _meta(t: dict) -> dict:
    m = t.get("meta")
    if isinstance(m, str):                                   # the metadata service sends meta as a JSON string
        try: m = json.loads(m)
        except ValueError: m = {}
    return m if isinstance(m, dict) else {}

def tags_of(obj) -> List[dict]:
    """Tag list from a Blockscout address object ({'metadata': {'tags': [...]}}), a metadata-service record ({'tags': [...]}) or a bare list."""
    if isinstance(obj, list): return obj
    if not isinstance(obj, dict): return []
    if isinstance(obj.get("tags"), list): return obj["tags"]
    return ((obj.get("metadata") or {}).get("tags")) or []

def exchange_from_tags(obj) -> Optional[str]:
    """Venue name if the tags identify an exchange wallet (hot/cold wallet, deposit address, or the generic 'Exchange' tag), else None."""
    tags = [t for t in tags_of(obj) if isinstance(t, dict)]
    if not tags: return None
    generic = {t.get("slug") for t in tags if t.get("tagType") == "generic"}
    flagged = (bool(generic & EXCHANGE_FLAGS) or any(_meta(t).get("cexDeposit") for t in tags)
               or any(t.get("tagType") == "name" and _WALLET_NAME.search(t.get("name") or "") for t in tags))
    if not flagged: return None
    cands = [_meta(t).get("main_entity") for t in tags] + [t.get("name") for t in tags if t.get("tagType") in ("protocol", "name")]
    for c in cands:
        v = canon_exchange(c)
        if v: return v
    if "exchange" in generic:                                # a venue we do not list: keep the tag's own name (legacy behaviour)
        for t in tags:
            if t.get("tagType") == "name":
                m = _meta(t).get("main_entity")
                if m: return m
                n = (t.get("name") or "").split(":")[0]
                return re.sub(r"[\s\d]+$", "", n).strip() or None
    return None

# ---- contract counterparties: keep deposit routers / forwarders, ignore DEX / bridge / staking noise
_FORWARDER = re.compile(r"forward|deposit|disperse|multisend|sweep|batch", re.I)
_NOISE = re.compile(r"beacon|eth2|staking|stake|swap|router|pool|bridge|aggregator|uniswap|1inch|paraswap|cow|0x|permit|vault|lido|aave|compound|curve|balancer", re.I)
def is_forwarder_name(name: Optional[str]) -> bool:
    return bool(name) and bool(_FORWARDER.search(name)) and not _NOISE.search(name)

CHAIN_IDS = {"ethereum": 1, "base": 8453, "arbitrum": 42161, "bsc": 56}

class AddressLabels:
    """Cached batch lookup: resolve(chain, addrs) -> {addr_lower: venue | None}. An address missing from the result could not be checked this run
    (service in backoff / per-run budget used up); it is NOT cached, so the next run tries again."""
    def __init__(self, cfg, state, http):
        self.cfg, self.state, self.http = cfg, state, http
        self.used = 0
    @property
    def c(self): return self.cfg.get("labels") or {}
    def enabled(self) -> bool: return bool(self.c.get("enabled"))
    def begin_run(self): self.used = 0

    def resolve(self, chain: str, addrs: Iterable[str]) -> Dict[str, Optional[str]]:
        cid = CHAIN_IDS.get(chain)
        addrs = list(dict.fromkeys(a.lower() for a in addrs))
        if not (self.enabled() and cid and addrs): return {}
        now = time.time(); ttl_hit = float(self.c["ttl_hit_days"]) * 86400; ttl_miss = float(self.c["ttl_miss_hours"]) * 3600
        out: Dict[str, Optional[str]] = {}; todo: List[str] = []
        for a, (ts, ex) in self.state.label_get(chain, addrs).items():
            if now - ts < (ttl_hit if ex else ttl_miss): out[a] = ex or None
        todo = [a for a in addrs if a not in out]
        budget = max(0, int(self.c["max_lookups_per_run"]) - self.used)
        if len(todo) > budget:
            log.warning("labels: %d addresses to look up, budget %d left this run; the rest stay unlabeled for now", len(todo), budget); todo = todo[:budget]
        size = max(1, int(self.c["batch"]))
        for i in range(0, len(todo), size):
            chunk = todo[i:i + size]
            try:
                d = self.http.get(f"labels:{chain}", self.c["url"], {"addresses": ",".join(chunk), "chainId": cid, "tagsLimit": 10}, gap=0.3, retries=1, timeout=15, bo_base=60)
            except Backoff as e:
                log.warning("labels lookup skipped: %s", e); break
            self.used += len(chunk)
            found = {k.lower(): v for k, v in (d.get("addresses") or {}).items()}
            rows = []
            for a in chunk:
                ex = exchange_from_tags(found.get(a)) if found.get(a) else None
                out[a] = ex; rows.append((a, ex or ""))
                if ex: log.info("LABEL %s %s -> %s", chain, a[:10], ex)
            self.state.label_put(chain, rows, now)
        return out
