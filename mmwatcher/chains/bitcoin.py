"""Bitcoin via Esplora-compatible APIs (mempool.space, fallback blockstream.info; self-hosted Esplora works too)."""
from __future__ import annotations
import logging
from typing import List
from ..http import Backoff
from ..formatter import short
from ..models import UtxoTx
from .base import Chain

log = logging.getLogger("mmw.bitcoin")

def to_utxotx(tx) -> UtxoTx:
    ins, outs = {}, {}
    for v in tx["vin"]:
        po = v.get("prevout") or {}; a = po.get("scriptpubkey_address")
        if a: ins[a] = ins.get(a, 0) + po.get("value", 0)
    for o in tx["vout"]:
        a = o.get("scriptpubkey_address")
        if a: outs[a] = outs.get(a, 0) + o.get("value", 0)
    import time
    return UtxoTx(tx["txid"], tx["status"].get("block_time") or time.time(), ins, outs)

class BitcoinChain(Chain):
    name = "bitcoin"
    def _get(self, path):
        c = self.ccfg
        try: return self.ctx.http.get("mempool", c["mempool_url"] + path, gap=0.4, retries=1)
        except Backoff:
            return self.ctx.http.get("blockstream", c["fallback_url"] + path, gap=0.6, retries=1)

    def poll_set(self) -> List[str]:
        """Watched BTC addresses + addresses of the tracked exchanges (thresholds.exchange_whale_exchanges, default Binance) worth polling:
        cold/reserve always, hot only with a PoR balance >= threshold. Adding an exchange = rows in lists/exchanges.csv + its name in that config list."""
        reg = self.ctx.registry; poll = [w.address for w in reg.watched("bitcoin")]
        minbal = self.ctx.cfg["thresholds"]["binance_btc_poll_min_balance_btc"]
        tracked = set(self.ctx.cfg["thresholds"].get("exchange_whale_exchanges") or ["Binance"])
        for a, r in reg.exchanges.get("bitcoin", {}).items():
            if r["exchange"] in tracked and r["kind"] in ("cold", "reserve", "hot"):
                try: bal = float(r.get("por_balance_btc") or 0)
                except ValueError: bal = 0
                if r["kind"] in ("cold", "reserve") or bal >= minbal: poll.append(r["address"])
        return poll

    def poll(self) -> List[UtxoTx]:
        out: List[UtxoTx] = []; st = self.ctx.state; done = st.seen_set("btc_done")
        new_done = set()
        for a in self.poll_set():
            if self.ctx.stopping: break
            scope = f"btc:{a}"
            try:
                txs = self._get(f"/address/{a}/txs"); init = not st.initialized(scope); seen = st.seen_set(scope); new_ids = set()
                for tx in txs:
                    if tx["txid"] in seen: continue
                    new_ids.add(tx["txid"])
                    if tx["txid"] in done or tx["txid"] in new_done: continue
                    u = to_utxotx(tx)
                    if init and not self.ctx.emit_on_baseline(u.ts):
                        u.baseline = True                    # pre-existing history: feeds size/dormancy context only
                        out.append(u); continue
                    new_done.add(tx["txid"]); out.append(u)
                st.seen_add(scope, new_ids, keep=300)
                if init: st.mark_init(scope); log.info("INIT bitcoin %s: baseline %d txids", short(a), len(seen) + len(new_ids))
            except Backoff as e:
                log.warning("btc %s skipped: %s", short(a), e)
            except Exception:
                log.exception("btc %s error", short(a))
        st.seen_add("btc_done", new_done, keep=3000)
        return out
