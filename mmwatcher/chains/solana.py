"""Solana via JSON-RPC (default: free public RPC; set SOLANA_RPC_URL or HELIUS_API_KEY for a keyed endpoint)."""
from __future__ import annotations
import logging, time
from typing import List
from ..http import Backoff
from ..models import Counterparty, Transfer
from ..pricing import SOL_MINT, STABLE_SOL
from ..formatter import short
from .base import Chain
from ..swaps import solana_swap

log = logging.getLogger("mmw.solana")

def analyze_tx(sig, tx, w, pricing, cfg) -> list:
    """Parsed Solana tx -> Transfers for watched wallet `w`; assets moving in both directions -> one Swap (feature dex_swaps) or nothing."""
    if not tx or tx.get("meta") is None or tx["meta"].get("err"): return []
    wa = w.address; meta = tx["meta"]; ts = tx.get("blockTime") or time.time()
    keys = [k["pubkey"] if isinstance(k, dict) else k for k in tx["transaction"]["message"]["accountKeys"]]
    deltas = {}
    fee = meta.get("fee", 0)
    for i, k in enumerate(keys):
        d = meta["postBalances"][i] - meta["preBalances"][i]
        if i == 0: d += fee
        if d: deltas[(k, SOL_MINT)] = d / 1e9
    tb = {}
    for side, sgn in (("preTokenBalances", -1), ("postTokenBalances", 1)):
        for b in meta.get(side) or []:
            o = b.get("owner") or keys[b["accountIndex"]]
            amt = int(b["uiTokenAmount"]["amount"]) / 10 ** b["uiTokenAmount"]["decimals"]
            tb[(o, b["mint"])] = tb.get((o, b["mint"]), 0) + sgn * amt
    for k, v in tb.items():
        if abs(v) > 0: deltas[k] = v
    mine = {a: d for (o, a), d in deltas.items() if o == wa and abs(d) > 0}
    if not mine: return []
    priced = {}
    for a, d in mine.items():
        p = pricing.sol_mint(a)
        if p: priced[a] = (d, d * p)
    if not priced: return []
    th = cfg["thresholds"]
    big = max(abs(u) for _, u in priced.values())
    floor = cfg["aggregate"]["min_part_usd"] if cfg["features"].get("aggregate_flows") else float("inf")
    if big < min(th["exchange_flow_usd"], th["other_transfer_usd"], floor, cfg["swaps"]["min_usd"]): return []
    sig_assets = [(a, v) for a, v in priced.items() if abs(v[1]) >= max(1000, 0.05 * big)]
    signs = {1 if v[0] > 0 else -1 for _, v in sig_assets}
    unpriced_signs = {1 if d > 0 else -1 for a, d in mine.items() if a not in priced and a != SOL_MINT}
    if len(signs) > 1 or (unpriced_signs - signs):                              # assets moved both ways: a swap, not a transfer
        if cfg["features"].get("dex_swaps"):
            sw = solana_swap(sig, ts, w, mine, priced, keys, pricing, cfg["swaps"]["min_usd"])
            return [sw] if sw else []
        return []
    out = []
    for a, (d, usd) in sig_assets:
        sent = d < 0
        cps = [Counterparty(o, abs(dl)) for (o, aa), dl in deltas.items() if aa == a and o != wa and ((dl > 0) if sent else (dl < 0))]
        sym = pricing.sol_symbol(a) or short(a)
        out.append(Transfer("solana", sig, ts, f"sol:{sig}:{a}", w.entity, wa, "sent" if sent else "recv", sym, abs(d), abs(usd), cps, token="" if a == SOL_MINT else a))
    return out

class SolanaChain(Chain):
    name = "solana"
    def _rpc(self, method, params):
        return self.ctx.http.post("solana_rpc", self.ccfg["rpc_url"], {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, gap=0.25, timeout=30)["result"]

    def poll(self) -> List[Transfer]:
        out: List[Transfer] = []; st = self.ctx.state
        ws = list(self.ctx.registry.watched("solana"))
        start = int(st.get("solana:rotate") or 0) % max(1, len(ws)); ws = ws[start:] + ws[:start]   # rotate so a cut-short run doesn't starve the tail
        done = 0
        for w in ws:
            if self.ctx.stopping or (self.ctx.chain_stop_at and time.time() > self.ctx.chain_stop_at):
                log.info("solana: per-run time share used; %d/%d wallets polled, next run continues from there", done, len(ws)); break
            done += 1; st.set("solana:rotate", (start + done) % max(1, len(ws)))
            a = w.address; cur_key = f"sol_last:{a}"
            try:
                last = st.get(cur_key)
                if last is None:
                    r = self._rpc("getSignaturesForAddress", [a, {"limit": 1}])
                    st.set(cur_key, r[0]["signature"] if r else "")
                    log.info("INIT solana %s (%s): baseline sig recorded", w.entity, short(a)); continue
                opts = {"limit": 200}
                if last: opts["until"] = last
                sigs = self._rpc("getSignaturesForAddress", [a, opts])
                if not sigs: continue
                ok = [s for s in sigs if not s.get("err")]
                cap = self.ccfg.get("max_tx_per_wallet_cycle", 25)
                if len(ok) > cap:
                    log.info("solana %s: %d successful txs this cycle, sampling newest %d", short(a), len(ok), cap); ok = ok[:cap]
                for s in reversed(ok):
                    try:
                        tx = self._rpc("getTransaction", [s["signature"], {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0, "commitment": "confirmed"}])
                        out.extend(analyze_tx(s["signature"], tx, w, self.ctx.pricing, self.ctx.cfg))
                    except Backoff as e:
                        log.warning("solana tx skipped: %s", e); break
                st.set(cur_key, sigs[0]["signature"])
            except Backoff as e:
                log.warning("solana %s skipped: %s", short(a), e)
            except Exception:
                log.exception("solana %s error", short(a))
        return out
