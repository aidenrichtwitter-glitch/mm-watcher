"""Holdings snapshots (feature `holdings`): balances of TRACKED wallets only, refreshed a few wallets per run (round-robin), so a
full refresh of the watchlist takes several runs and every run stays within its time budget. Free sources: Blockscout (ETH + tokens
with an exchange rate), mempool.space (BTC), Solana RPC + Jupiter price (SOL + SPL tokens). Unpriced/spam tokens are ignored."""
from __future__ import annotations
import datetime, logging, time
from .http import Backoff
from .pricing import SOL_MINT

log = logging.getLogger("mmw.holdings")
TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"     # SPL Token program

class Holdings:
    def __init__(self, cfg, state, registry, http, pricing):
        self.cfg, self.state, self.reg, self.http, self.pricing = cfg, state, registry, http, pricing
    def enabled(self): return bool(self.cfg["features"].get("holdings"))

    def _eth(self, w):
        base = self.cfg["chains"]["ethereum"].get("blockscout_url", "https://eth.blockscout.com/api/v2").rstrip("/")
        mn = self.cfg["holdings"]["min_usd"]; min_holders = self.cfg["chains"]["ethereum"].get("token_min_holders", 300)
        rows = []
        a = self.http.get("bs_hold", f"{base}/addresses/{w.address}", gap=0.4, retries=1, timeout=25)
        er = float(a.get("exchange_rate") or 0) or (self.pricing.eth() or 0)
        eth = int(a.get("coin_balance") or 0) / 1e18
        if eth * er >= mn: rows.append(("", "ETH", eth, eth * er))
        for it in self.http.get("bs_hold", f"{base}/addresses/{w.address}/token-balances", gap=0.4, retries=1, timeout=25) or []:
            t = it.get("token") or {}
            if t.get("type") != "ERC-20" or not t.get("exchange_rate") or int(t.get("holders_count") or 0) < min_holders: continue
            if t.get("reputation") not in (None, "ok"): continue
            amt = int(it.get("value") or 0) / 10 ** int(t.get("decimals") or 18); usd = amt * float(t["exchange_rate"])
            if usd >= mn: rows.append((t.get("address_hash", "").lower(), (t.get("symbol") or "?")[:12], amt, usd))
        return rows

    def _btc(self, w):
        base = self.cfg["chains"]["bitcoin"].get("mempool_url", "https://mempool.space/api").rstrip("/")
        d = self.http.get("mempool_hold", f"{base}/address/{w.address}", gap=0.5, retries=1, timeout=25)
        cs = d.get("chain_stats") or {}; btc = (cs.get("funded_txo_sum", 0) - cs.get("spent_txo_sum", 0)) / 1e8
        p = self.pricing.btc() or 0
        return [("", "BTC", btc, btc * p)] if btc * p >= self.cfg["holdings"]["min_usd"] else []

    def _sol(self, w):
        url = self.cfg["chains"]["solana"]["rpc_url"]; mn = self.cfg["holdings"]["min_usd"]
        rpc = lambda m, p: self.http.post("solana_rpc", url, {"jsonrpc": "2.0", "id": 1, "method": m, "params": p}, gap=0.3, retries=1, timeout=30)["result"]
        rows = []
        sol = rpc("getBalance", [w.address])["value"] / 1e9; ps = self.pricing.sol_mint(SOL_MINT) or 0
        if sol * ps >= mn: rows.append(("", "SOL", sol, sol * ps))
        accs = rpc("getTokenAccountsByOwner", [w.address, {"programId": TOKEN_PROGRAM}, {"encoding": "jsonParsed"}])["value"]
        bal = {}
        for acc in accs:
            info = acc["account"]["data"]["parsed"]["info"]; amt = float(info["tokenAmount"].get("uiAmount") or 0)
            if amt > 0: bal[info["mint"]] = bal.get(info["mint"], 0) + amt
        mints = sorted(bal, key=lambda m: -bal[m])[:40]
        if mints:
            try:
                pr = self.http.get("jupiter", "https://lite-api.jup.ag/price/v3", {"ids": ",".join(mints)}, gap=0.5, retries=1)
            except Backoff: pr = {}
            for m in mints:
                p = float((pr.get(m) or {}).get("usdPrice") or 0)
                if p and bal[m] * p >= mn: rows.append((m, (self.pricing.sol_symbol(m) or m[:4]) if bal[m] * p >= 1e6 else m[:4] + "…", bal[m], bal[m] * p))
        return rows

    def run(self, max_wallets=None) -> int:
        if not self.enabled(): return 0
        ws = sorted([w for w in self.reg.watch if w.chain in ("ethereum", "bitcoin", "solana") and self.cfg["chains"].get(w.chain, {}).get("enabled")],
                    key=lambda w: (w.chain, w.address))
        if not ws: return 0
        n = max_wallets or self.cfg["holdings"]["wallets_per_run"]; cur = int(self.state.get("holdings:cursor", 0)) % len(ws); done = 0
        for i in range(min(n, len(ws))):
            w = ws[(cur + i) % len(ws)]
            try:
                rows = {"ethereum": self._eth, "bitcoin": self._btc, "solana": self._sol}[w.chain](w)
                self.state.holdings_set(w.address, w.chain, w.entity, rows); done += 1
            except Exception as e:
                log.info("holdings %s %s skipped: %s", w.chain, w.address[:8], type(e).__name__)
        self.state.set("holdings:cursor", (cur + n) % len(ws))
        day = datetime.datetime.now(datetime.timezone.utc).date().isoformat()
        for ent, v in self.state.holdings_by_entity().items(): self.state.holdings_daily_set(day, ent, v["total"])
        log.info("holdings: refreshed %d wallets (%d/%d tracked wallets hold >= min_usd)", done, self.state.holdings_wallets(), len(ws))
        return done
