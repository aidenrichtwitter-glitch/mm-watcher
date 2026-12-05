"""USD pricing from free sources (all cached). Providers: mempool.space (BTC), Jupiter lite (Solana mints),
Blockscout rates (ETH, fed in by the Ethereum chain), CoinGecko (fallback), DefiLlama (EVM tokens, used with Etherscan provider)."""
from __future__ import annotations
import logging, time
from .http import Http

log = logging.getLogger("mmw.pricing")
SOL_MINT = "So11111111111111111111111111111111111111112"
STABLE_SOL = {"EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": ("USDC", 1.0), "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": ("USDT", 1.0)}

class Pricing:
    def __init__(self, http: Http, cfg=None):
        self.http = http; self.cfg = cfg; self._c = {}
    def _cached(self, key, ttl, fn):
        t = self._c.get(key)
        if t and time.time() - t[0] < ttl: return t[1]
        try:
            v = fn()
            if v: self._c[key] = (time.time(), v); return v
        except Exception as e:
            log.warning("price %s failed: %s", key, type(e).__name__)
        return t[1] if t else None
    def btc(self):
        base = (self.cfg or {}).get("chains", {}).get("bitcoin", {}).get("mempool_url", "https://mempool.space/api")
        return self._cached("BTC", 120, lambda: float(self.http.get("price_btc", base + "/v1/prices")["USD"]))
    def coingecko(self, cg_id):
        return self._cached(cg_id, 300, lambda: float(self.http.get("coingecko", "https://api.coingecko.com/api/v3/simple/price",
                            {"ids": cg_id, "vs_currencies": "usd"}, gap=2)[cg_id]["usd"]))
    def note_eth(self, price):           # Blockscout supplies a rate with every tx; reuse it
        self._c["ETH_seen"] = (time.time(), float(price))
    def eth(self):
        p = self._c.get("ETH_seen")
        if p and time.time() - p[0] < 900: return p[1]
        return self.coingecko("ethereum")
    def sol_mint(self, mint):
        if mint in STABLE_SOL: return STABLE_SOL[mint][1]
        def f():
            d = self.http.get("jupiter", "https://lite-api.jup.ag/price/v3", {"ids": mint}, gap=0.5)
            return float(d[mint]["usdPrice"])
        return self._cached("sol:" + mint, 600, f)
    def evm_token(self, chain, contract):
        """DefiLlama free price (no key). Returns None if unknown or low confidence."""
        def f():
            k = f"{chain if chain != 'bsc' else 'bsc'}:{contract}"
            d = self.http.get("defillama", f"https://coins.llama.fi/prices/current/{k}", gap=0.4)["coins"].get(k)
            return float(d["price"]) if d and d.get("confidence", 1) >= 0.9 else None
        return self._cached(f"evm:{chain}:{contract.lower()}", 600, f)

    def sol_symbol(self, mint):
        """Token symbol for a Solana mint via Jupiter's free token search (cached; None if unknown)."""
        if mint == SOL_MINT: return "SOL"
        if mint in STABLE_SOL: return STABLE_SOL[mint][0]
        def f():
            d = self.http.get("jupiter_meta", "https://lite-api.jup.ag/tokens/v2/search", {"query": mint}, gap=0.5)
            for t in d:
                if t.get("id") == mint and t.get("symbol"): return t["symbol"][:12]
            return None
        return self._cached("symbol:" + mint, 7 * 86400, f)

    def unit_price_now(self, chain, symbol, token):
        """Current USD price of one unit of the asset in an alert (used by the 1h follow-up). None if unknown."""
        if not token:
            if chain == "bitcoin" or symbol == "BTC": return self.btc()
            if symbol == "ETH": return self.coingecko("ethereum")
            if symbol == "SOL": return self.sol_mint(SOL_MINT)
            if symbol == "BNB": return self.coingecko("binancecoin")
            return None
        return self.sol_mint(token) if chain == "solana" else self.evm_token(chain, token)
