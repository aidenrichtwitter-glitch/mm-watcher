"""Account-style EVM chains (Ethereum live; Base / Arbitrum / BNB Chain are the same class, disabled by default - see README)."""
from __future__ import annotations
import logging, time
from typing import List
from ..http import Backoff
from ..models import Counterparty, Transfer
from .base import Chain
from .evm_providers import build_provider
from ..swaps import evm_group_swaps, confirm_evm_swap

log = logging.getLogger("mmw.evm")

class EvmChain(Chain):
    def __init__(self, ctx, name):
        self.name = name
        super().__init__(ctx)
        self.provider = build_provider(name, self.ccfg, ctx.http, ctx.pricing)

    def _contract_check_min(self) -> float:
        c = self.ctx.cfg; m = c["thresholds"]["other_transfer_usd"]
        return min(m, c["aggregate"]["min_part_usd"]) if c["features"].get("aggregate_flows") else m

    def _transfer(self, ev, w) -> Transfer | None:
        wa = w.address.lower()
        sent, recv = ev.fr.lower() == wa, ev.to.lower() == wa
        if sent == recv or not ev.usd: return None
        if sent: cp = Counterparty(ev.to, ev.amount, ev.to_exchange, ev.to_contract, ev.to_label)
        else: cp = Counterparty(ev.fr, ev.amount, ev.fr_exchange, ev.fr_contract, ev.fr_label)
        if getattr(self.provider, "name", "") == "etherscan" and not cp.exchange_tag:
            cp.is_contract = self.provider.is_contract(cp.addr) if ev.usd >= self._contract_check_min() else False
        return Transfer(self.name, ev.hash, ev.ts, ev.dedupe, w.entity, w.address, "sent" if sent else "recv", ev.symbol, ev.amount, ev.usd, [cp], token=ev.token or "")

    def _label_counterparties(self, fresh) -> None:
        """Attach an exchange name to new counterparties the chain's transfer list left untagged (deposit addresses, hot wallets), via the cached
        batch metadata lookup. Largest transfers first, so if the per-run budget runs out the big ones are checked."""
        labels = getattr(self.ctx, "labels", None)
        if labels is None or not labels.enabled(): return
        reg = self.ctx.registry; floor = self._contract_check_min(); need = {}
        for _, t in fresh:
            if not t or (t.usd or 0) < floor: continue
            cp = t.counterparties[0]; a = cp.addr.lower()
            if cp.exchange_tag or reg.exchange_name(self.name, cp.addr) or reg.watch_row(self.name, cp.addr): continue
            need[a] = max(need.get(a, 0), t.usd)
        if not need: return
        res = labels.resolve(self.name, sorted(need, key=lambda a: -need[a]))
        for _, t in fresh:
            if t and not t.counterparties[0].exchange_tag:
                t.counterparties[0].exchange_tag = res.get(t.counterparties[0].addr.lower())

    def poll(self) -> List[Transfer]:
        out: List[Transfer] = []; st = self.ctx.state; cfg = self.ccfg
        for w in self.ctx.registry.watched(self.name):
            if self.ctx.stopping: break
            scope = f"{self.name}:{w.key}"; init = not st.initialized(scope); seen = st.seen_set(scope); new_ids = set()
            try:
                fresh = []                                   # (event, transfer|None) that are NEW (not baseline)
                for ep in self.provider.endpoints(cfg.get("include_internal_txs", True)):
                    items = self.provider.fetch_pages(w.address, ep, 1 if init else cfg.get("max_pages", 4),
                                                      stop=None if init else (lambda evs: any(e.id in seen for e in evs)))
                    for ev in self.provider.normalize(ep, items):
                        if ev.id in seen or ev.id in new_ids: continue
                        new_ids.add(ev.id)
                        t = self._transfer(ev, w)
                        if init and not self.ctx.emit_on_baseline(ev.ts):
                            if t: t.baseline = True; out.append(t)          # pre-existing history: feeds size/dormancy context only
                            continue
                        fresh.append((ev, t))
                if fresh: self._label_counterparties(fresh)
                used = set()
                if fresh and self.ctx.cfg["features"].get("dex_swaps"):
                    stables = {x.upper() for x in self.ctx.cfg.get("stablecoins", [])}
                    swaps, used = evm_group_swaps(self.name, w, [e for e, _ in fresh], stables,
                                                  lambda a: self.ctx.registry.exchange_name(self.name, a))
                    for sw in swaps:
                        if (sw.usd or 0) >= self.ctx.cfg["swaps"]["min_usd"] and getattr(self.provider, "name", "") == "blockscout":
                            confirm_evm_swap(self.ctx.http, self.ccfg.get("blockscout_url", ""), sw)
                        out.append(sw)
                out.extend(t for e, t in fresh if t and e.id not in used)
                st.seen_add(scope, new_ids)
                if init:
                    st.mark_init(scope); log.info("INIT %s %s (%s): baseline %d ids", self.name, w.entity, w.address[:8], len(seen) + len(new_ids))
            except Backoff as e:
                log.warning("%s %s skipped: %s", self.name, w.address[:8], e); self.ctx.health.setdefault("errors", {})[self.name] = self.ctx.health.get("errors", {}).get(self.name, 0) + 1
            except Exception:
                log.exception("%s %s error", self.name, w.address[:8])
        return out
