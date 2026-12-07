"""Re-class OLD out/in alert rows (written before counterparty classes existed) so the leaderboard / scoreboard history is not split in two.

alerts_log stores only a shortened counterparty (`0x1234…abcd`), not the full address, so matching is by that 6+4 character shape against
the exchange list, the wallets we track and the cached label hits. A collision needs the same 40-bit prefix/suffix, which is negligible
against a few thousand listed addresses; rows are still only ever moved when the match is unique.

  counterparty is a listed / tagged exchange address  -> kind deposit (was out) / withdrawal (was in), cp = exchange name
  counterparty is another wallet of the SAME firm     -> kind 'internal' (kept for audit, never counted)
  counterparty is a wallet of ANOTHER tracked firm    -> cp_kind 'firm'
  anything else                                       -> cp_kind 'unknown' (unlabeled wallet)

Idempotent: only rows with no cp_kind (or 'unknown' without a full address) are looked at; a signature of the lists makes the run a no-op
when nothing changed."""
from __future__ import annotations
import hashlib, json, logging
from typing import Dict
from .formatter import short
from .models import EVM_CHAINS

log = logging.getLogger("mmw.backfill")

def _key(chain: str, cp: str) -> str: return cp.lower() if chain in EVM_CHAINS else cp

EXTERNAL_OLD = ("cold wallet →", "reserve wallet →")      # old bmove rows whose source was a cold/reserve wallet (hot-wallet withdrawals are genuinely external)

class Backfill:
    def __init__(self, state, registry, cfg=None):
        self.state, self.reg, self.cfg = state, registry, cfg or {}

    def _index(self):
        ex: Dict[tuple, set] = {}; own: Dict[tuple, set] = {}
        for chain, rows in self.reg.exchanges.items():
            for addr, r in rows.items(): ex.setdefault((chain, _key(chain, short(addr))), set()).add(r["exchange"])
        for w in self.reg.watch: own.setdefault((w.chain, _key(w.chain, short(w.address))), set()).add(w.entity)
        for chain, addr, name in self.state.db.execute("SELECT chain, addr, exchange FROM addr_labels WHERE exchange!=''"):
            ex.setdefault((chain, _key(chain, short(addr))), set()).add(name)
        return ex, own

    def run(self) -> int:
        if not (self.cfg.get("features") or {}).get("unknown_flows", True): return 0
        ex, own = self._index()
        sig = hashlib.sha1(json.dumps([sorted((k, sorted(v)) for k, v in ex.items()), sorted((k, sorted(v)) for k, v in own.items())], default=str).encode()).hexdigest()[:16]
        if self.state.get("backfill:sig") == sig: return 0
        firms = {w.entity for w in self.reg.watch}; n = {"exchange": 0, "internal": 0, "firm": 0, "unknown": 0}
        for a in self.state.alerts_where("kind IN ('out','in') AND key NOT LIKE 'agg:%'"):
            if a.cp_kind not in ("",) and not (a.cp_kind == "unknown" and not a.cp_addr): continue
            k = (a.chain, _key(a.chain, a.cp)); names = ex.get(k, set()); mine = own.get(k, set())
            before = (a.kind, a.cp_kind)
            if len(names) == 1 and not mine:
                a.kind = "deposit" if a.kind == "out" else "withdrawal"; a.cp = next(iter(names)); a.cp_kind = "exchange"; a.extra = "reclassified"; n["exchange"] += 1
            elif a.entity in mine:
                a.kind = "internal"; a.extra = "reclassified:internal"; a.cp_kind = "firm"; n["internal"] += 1
            elif mine or a.cp in firms:
                a.cp_kind = "firm"; n["firm"] += 1
            else:
                a.cp_kind = "unknown"; n["unknown"] += 1
            if (a.kind, a.cp_kind) != before: self.state.alert_reclass(a)
        self.state.db.commit(); self.state.set("backfill:sig", sig)
        log.info("BACKFILL old out/in rows: %s", n)
        return sum(n.values())

    def run_bmoves(self, fetch_tx, max_fetch: int = 40) -> int:
        """Re-check OLD exchange whale rows (kind bmove) logged as 'external' whose source was a cold/reserve wallet: when the exchange later published new
        wallets (lists/exchanges.csv), such a move may have been an internal one. Each such tx is fetched once (fetch_tx(txid) -> Esplora tx json or None),
        re-run through the rules at the price the row was logged at, and the row is updated only if the rules now say a different class. Runs once per change of
        the tracked exchanges' BTC address list (signature); a fetch failure leaves the signature unset so the next run retries (max_fetch tx per run)."""
        if not (self.cfg.get("features") or {}).get("exchange_whales", True): return 0
        from .chains.bitcoin import to_utxotx
        from .classify import bmove_class
        from .rules import Rules
        tracked = set((self.cfg.get("thresholds") or {}).get("exchange_whale_exchanges") or ["Binance"])
        addrs = sorted(a for a, r in self.reg.exchanges.get("bitcoin", {}).items() if r["exchange"] in tracked)
        sig = hashlib.sha1(json.dumps(addrs).encode()).hexdigest()[:16]
        if self.state.get("backfill:bmove_sig") == sig: return 0
        cands = [a for a in self.state.alerts_where("kind='bmove' ORDER BY ts DESC")
                 if bmove_class(a.entity, a.cp_kind, a.extra) == "external" and any(m in a.entity for m in EXTERNAL_OLD) and a.amount > 0]
        changed = done = 0; ok_all = True
        for a in cands:
            if done >= max_fetch: ok_all = False; break
            try: tx = fetch_tx(a.tx)
            except Exception: tx = None
            done += 1
            if not tx: ok_all = False; continue
            price = a.usd / a.amount
            new = Rules(self.cfg, self.reg, lambda p=price: p).utxo(to_utxotx(tx))
            if new and new.kind == "bmove" and new.cp_kind and new.cp_kind != bmove_class(a.entity, a.cp_kind, a.extra):
                a.entity, a.extra, a.cp, a.cp_kind = new.entity, new.extra, new.cp, new.cp_kind
                self.state.alert_reclass(a); changed += 1
        self.state.db.commit()
        if ok_all: self.state.set("backfill:bmove_sig", sig)
        log.info("BACKFILL exchange whale rows: checked %d, reclassified %d%s", done, changed, "" if ok_all else " (will retry)")
        return changed
