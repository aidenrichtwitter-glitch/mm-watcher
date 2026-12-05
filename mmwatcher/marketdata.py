"""Free price history for the card's price line and the whale mini chart (no keys).

Candle sources, tried in order (each is its own backoff domain in Http, so one blocked host never stops the others):
  1. data-api.binance.vision  (Binance public market data; reachable from GitHub runners)
  2. api.binance.com          (geo-blocked from some US ranges: HTTP 451 -> skipped)
  3. Coinbase Exchange        (api.exchange.coinbase.com, USD pairs; no BNB)
If every source fails the caller falls back to the price implied by the alert itself (usd / amount) or shows no price - never a made-up one.
Everything is cached per (symbol, 5-minute bucket) for the life of the process; each fetch uses a short timeout and no retries."""
from __future__ import annotations
import logging, time
from typing import Dict, List, Optional, Tuple
from .http import Backoff, Http

log = logging.getLogger("mmw.market")
ALIASES = {"WETH": "ETH", "WBTC": "BTC", "CBBTC": "BTC", "WSOL": "SOL", "STETH": "ETH", "WSTETH": "ETH", "WBNB": "BNB"}
BINANCE_HOSTS = ("https://data-api.binance.vision", "https://api.binance.com")
COINBASE = "https://api.exchange.coinbase.com"
IV = 300                                   # candle size, seconds

def base_symbol(symbol: str) -> str:
    s = (symbol or "").upper(); return ALIASES.get(s, s)

class MarketData:
    def __init__(self, http: Http, cfg=None):
        self.http = http; self.cfg = cfg or {}; self._c: Dict[tuple, List[Tuple[float, float]]] = {}
        m = self.cfg.get("market") or {}
        self.timeout = float(m.get("timeout_sec", 8)); self.half_window = int(m.get("chart_hours", 6)) * 1800     # +/- half of the chart span
        self.stables = {s.upper() for s in self.cfg.get("stablecoins", [])}

    def supported(self, symbol: str) -> bool:
        s = base_symbol(symbol)
        return bool(s) and s not in self.stables and s.isalnum() and len(s) <= 10

    def _binance(self, sym: str, start: float, end: float) -> List[Tuple[float, float]]:
        last = None
        for i, host in enumerate(BINANCE_HOSTS):
            try:
                d = self.http.get(f"binance_klines{i}", host + "/api/v3/klines",
                                  {"symbol": sym + "USDT", "interval": "5m", "startTime": int(start * 1000), "endTime": int(end * 1000), "limit": 200},
                                  gap=0.2, timeout=self.timeout, retries=0, bo_base=60)
                rows = [(r[0] / 1000.0, float(r[4])) for r in d if isinstance(r, list) and len(r) > 4]
                if rows: return rows
            except Backoff as e: last = e
            except Exception as e: last = e
        raise Backoff(f"binance: {type(last).__name__ if last else 'empty'}")

    def _coinbase(self, sym: str, start: float, end: float) -> List[Tuple[float, float]]:
        iso = lambda t: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))
        d = self.http.get("coinbase_candles", f"{COINBASE}/products/{sym}-USD/candles", {"granularity": IV, "start": iso(start), "end": iso(end)},
                          gap=0.3, timeout=self.timeout, retries=0, bo_base=60)
        rows = sorted((float(r[0]), float(r[4])) for r in d if isinstance(r, list) and len(r) > 4)     # [time, low, high, open, close, volume]
        if not rows: raise Backoff("coinbase: empty")
        return rows

    def candles(self, symbol: str, ts: float) -> List[Tuple[float, float]]:
        """5-minute closes [(open_ts, close)] from ~3h before ts to ~3h after (clipped to now). [] if no source answers."""
        sym = base_symbol(symbol)
        if not self.supported(sym): return []
        key = (sym, int(ts // IV)); hit = self._c.get(key)
        if hit is not None: return hit
        start = ts - max(self.half_window, 3600 + IV); end = min(time.time(), ts + self.half_window)
        if end <= start: return []
        rows: List[Tuple[float, float]] = []
        for fn in (self._binance, self._coinbase):
            try:
                rows = fn(sym, start, end)
                if rows: break
            except Exception as e:
                log.info("candles %s via %s failed: %s", sym, fn.__name__, type(e).__name__)
        if rows: self._c[key] = rows
        return rows

    @staticmethod
    def price_at(rows: List[Tuple[float, float]], ts: float) -> Optional[float]:
        """Close of the last candle that opened at or before ts (the first candle if ts is earlier than the data)."""
        if not rows: return None
        best = rows[0][1]
        for t, c in rows:
            if t <= ts: best = c
            else: break
        return best

    def price_ctx(self, symbol: str, ts: float) -> Optional[dict]:
        """{'price': USD at alert time, 'pct1h': % change vs 1h before (None if the lead-in is missing), 'src': 'candles'}"""
        rows = self.candles(symbol, ts)
        p = self.price_at(rows, ts)
        if not p: return None
        p0 = self.price_at(rows, ts - 3600) if rows[0][0] <= ts - 3600 + IV else None      # need data reaching back ~1h
        return {"price": p, "pct1h": (p / p0 - 1) * 100 if p0 else None}

    def context(self, symbols_ts: List[Tuple[str, float]]) -> Dict[str, dict]:
        """For the batcher: {BASE_SYMBOL: price_ctx} for a few (symbol, alert_ts) pairs; never raises."""
        out: Dict[str, dict] = {}
        for sym, ts in symbols_ts:
            b = base_symbol(sym)
            if b in out: continue
            try:
                c = self.price_ctx(b, ts)
                if c: out[b] = c
            except Exception as e: log.info("price ctx %s failed: %s", b, type(e).__name__)
        return out
