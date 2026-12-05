"""Data providers for EVM chains. A provider fetches raw pages and normalises them into EvmEvent.
Default: Blockscout (free, no key, sometimes flaky). Optional: Etherscan V2 (set ETHERSCAN_API_KEY) - more reliable."""
from __future__ import annotations
import os, re, time, datetime
from dataclasses import dataclass
from typing import Callable, List, Optional
from ..http import Http

@dataclass
class EvmEvent:
    id: str; dedupe: str; ts: float; hash: str
    fr: str; to: str
    fr_exchange: Optional[str]; to_exchange: Optional[str]
    fr_contract: bool; to_contract: bool
    to_label: Optional[str]; fr_label: Optional[str]
    symbol: str; amount: float; usd: Optional[float]
    token: str = ""

def parse_iso(s): return datetime.datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()

def blockscout_exchange_tag(obj) -> Optional[str]:
    """Exchange name from Blockscout address metadata tags (requires the generic 'Exchange' tag)."""
    try:
        tags = (obj.get("metadata") or {}).get("tags") or []
        if not any(t.get("slug") == "exchange" for t in tags): return None
        for t in tags:
            if t.get("tagType") == "name":
                m = (t.get("meta") or {}).get("main_entity")
                if m: return m
                n = (t.get("name") or "").split(":")[0]
                return re.sub(r"[\s\d]+$", "", n).strip() or None
    except Exception: pass
    return None

ENDPOINTS = ("tx", "token", "internal")

class BlockscoutProvider:
    name = "blockscout"
    def __init__(self, http: Http, pricing, api_base: str, chain: str, token_min_holders: int = 300):
        self.http, self.pricing, self.base, self.chain, self.min_holders = http, pricing, api_base.rstrip("/"), chain, token_min_holders
    def endpoints(self, include_internal): return ["tx", "token"] + (["internal"] if include_internal else [])

    def fetch_pages(self, addr, ep, pages, stop: Optional[Callable[[List[EvmEvent]], bool]] = None, cutoff=None):
        path = {"tx": "transactions", "internal": "internal-transactions", "token": "token-transfers"}[ep]
        base = {"type": "ERC-20"} if ep == "token" else {}
        params = dict(base); allitems = []
        for _ in range(pages):
            d = self.http.get(f"bs:{self.chain}:{addr.lower()}", f"{self.base}/addresses/{addr}/{path}", params, gap=0.35, retries=3, bo_base=20, timeout=40)
            items = d.get("items") or []; allitems += items
            npp = d.get("next_page_params")
            if not items or not npp: break
            if stop is not None and stop(self.normalize(ep, items)): break
            if cutoff is not None and parse_iso(items[-1]["timestamp"]) < cutoff: break
            params = {**base, **{k: v for k, v in npp.items() if v is not None}}
        return allitems

    def normalize(self, ep, items) -> List[EvmEvent]:
        out = []
        for it in items:
            try:
                ts = parse_iso(it["timestamp"]); fr, to = it["from"], it["to"]; tokaddr = ""
                if not fr or not to: continue
                if ep == "tx":
                    if it.get("status") != "ok" or int(it.get("value") or 0) == 0: continue
                    er = it.get("exchange_rate")
                    if er and self.chain == "ethereum": self.pricing.note_eth(er)
                    amt = int(it["value"]) / 1e18
                    price = float(er) if er else (self.pricing.eth() if self.chain == "ethereum" else None)
                    h = it["hash"]; sym = "ETH" if self.chain != "bsc" else "BNB"
                    id_, dd = h, f"{self.chain}:{h}:n:{fr['hash'].lower()}:{to['hash'].lower()}:{it['value']}"
                elif ep == "internal":
                    if not it.get("success", True) or int(it.get("value") or 0) == 0 or it.get("type") not in ("call", None): continue
                    amt = int(it["value"]) / 1e18
                    price = self.pricing.eth() if self.chain == "ethereum" else None
                    h = it["transaction_hash"]; sym = "ETH"
                    id_, dd = f"{h}:{it['index']}", f"{self.chain}:{h}:n:{fr['hash'].lower()}:{to['hash'].lower()}:{it['value']}"
                else:
                    tok = it.get("token") or {}
                    if tok.get("type") != "ERC-20": continue
                    tot = it.get("total") or {}
                    dec = int(tot.get("decimals") or tok.get("decimals") or 0)
                    amt = int(tot.get("value") or 0) / 10 ** dec
                    rate = tok.get("exchange_rate"); holders = int(tok.get("holders_count") or 0)
                    price = float(rate) if rate else None
                    if holders < self.min_holders or fr.get("is_scam") or to.get("is_scam") or tok.get("reputation") not in (None, "ok"): price = None
                    h = it.get("transaction_hash") or it.get("tx_hash"); sym = tok.get("symbol") or "?"
                    tokaddr = tok.get("address_hash") or tok.get("address") or ""
                    id_, dd = f"{h}:{it['log_index']}", f"{self.chain}:{h}:{it['log_index']}"
                out.append(EvmEvent(id_, dd, ts, h, fr["hash"], to["hash"], blockscout_exchange_tag(fr), blockscout_exchange_tag(to),
                                    bool(fr.get("is_contract")), bool(to.get("is_contract")), to.get("ens_domain_name"), fr.get("ens_domain_name"),
                                    sym, amt, amt * price if price else None, tokaddr))
            except Exception:
                continue
        return out

class EtherscanProvider:
    """Etherscan V2 multichain API (https://docs.etherscan.io/). Needs ETHERSCAN_API_KEY. Free tier covers Ethereum;
    L2/BSC chains need a paid plan. Token prices via DefiLlama (free), contract detection via eth_getCode (cached)."""
    name = "etherscan"
    URL = "https://api.etherscan.io/v2/api"
    def __init__(self, http: Http, pricing, chain: str, chainid: int, api_key: str, **_):
        self.http, self.pricing, self.chain, self.chainid, self.key = http, pricing, chain, int(chainid), api_key
        self._code = {}
    def endpoints(self, include_internal): return ["tx", "token"] + (["internal"] if include_internal else [])
    def _call(self, **p):
        p.update(chainid=self.chainid, apikey=self.key)
        d = self.http.get(f"etherscan:{self.chain}", self.URL, p, gap=0.25, retries=2)
        return d
    def fetch_pages(self, addr, ep, pages, stop=None, cutoff=None):
        action = {"tx": "txlist", "token": "tokentx", "internal": "txlistinternal"}[ep]
        out = []
        for page in range(1, pages + 1):
            d = self._call(module="account", action=action, address=addr, page=page, offset=100, sort="desc", startblock=0, endblock=99999999)
            res = d.get("result")
            if not isinstance(res, list) or not res: break          # "No transactions found" arrives as a string
            out += res
            if len(res) < 100: break
            if stop is not None and stop(self.normalize(ep, res)): break
            if cutoff is not None and int(res[-1]["timeStamp"]) < cutoff: break
        return out
    def is_contract(self, addr):
        k = addr.lower()
        if k not in self._code:
            try:
                d = self._call(module="proxy", action="eth_getCode", address=addr, tag="latest")
                self._code[k] = (d.get("result") or "0x") not in ("0x", "0x0")
            except Exception: self._code[k] = False
        return self._code[k]
    def normalize(self, ep, items) -> List[EvmEvent]:
        out = []
        for it in items:
            try:
                ts = float(it["timeStamp"]); fr, to = it["from"], it.get("to") or ""; tokaddr = ""
                if not to: continue
                if ep in ("tx", "internal"):
                    if int(it.get("value") or 0) == 0 or str(it.get("isError", "0")) == "1": continue
                    amt = int(it["value"]) / 1e18; price = self.pricing.eth() if self.chain == "ethereum" else None
                    h = it["hash"]; sym = "ETH" if self.chain != "bsc" else "BNB"
                    uniq = it.get("traceId") or ""
                    id_, dd = f"{h}:{uniq}:{fr.lower()}:{to.lower()}:{it['value']}", f"{self.chain}:{h}:n:{fr.lower()}:{to.lower()}:{it['value']}"
                else:
                    dec = int(it.get("tokenDecimal") or 0); amt = int(it["value"]) / 10 ** dec
                    price = self.pricing.evm_token(self.chain, it["contractAddress"]); h = it["hash"]; sym = it.get("tokenSymbol") or "?"; tokaddr = it["contractAddress"]
                    uniq = f"{h}:{it['contractAddress'].lower()}:{fr.lower()}:{to.lower()}:{it['value']}"
                    id_, dd = uniq, f"{self.chain}:{uniq}"
                out.append(EvmEvent(id_, dd, ts, h, fr, to, None, None, False, False, None, None, sym, amt, amt * price if price else None, tokaddr))
            except Exception:
                continue
        return out

def build_provider(chain: str, ccfg: dict, http, pricing):
    prov = ccfg.get("provider", "blockscout")
    key = os.environ.get("ETHERSCAN_API_KEY", "")
    if prov == "auto": prov = "etherscan" if key else "blockscout"
    if prov == "etherscan":
        if not key: raise RuntimeError("provider 'etherscan' needs ETHERSCAN_API_KEY in the environment")
        return EtherscanProvider(http, pricing, chain, ccfg.get("etherscan_chainid", 1), key)
    return BlockscoutProvider(http, pricing, ccfg["blockscout_url"], chain, ccfg.get("token_min_holders", 300))
