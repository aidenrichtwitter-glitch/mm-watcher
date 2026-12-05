"""Exchange trade confirmation (feature `trade_flow`): after a deposit/withdrawal of a listed major, read PUBLIC Binance spot klines
(data-api.binance.vision, market data only, no key) and compare the taker-buy share of volume since the move with the prior 24h.

What it says: whether aggressive buyers or sellers dominated Binance's <SYM>USDT market as a whole. It cannot attribute any of
that volume to the watched wallet; the follow-up says so explicitly."""
from __future__ import annotations
import logging, time
from typing import Optional

log = logging.getLogger("mmw.tradeflow")
API = "https://data-api.binance.vision/api/v3/klines"

class TradeFlow:
    def __init__(self, cfg, http):
        self.cfg, self.http = cfg, http
    def enabled(self): return bool(self.cfg["features"].get("trade_flow"))
    def pair(self, symbol: str) -> Optional[str]:
        t = self.cfg["trade_flow"]; s = t["aliases"].get(symbol.upper(), symbol.upper())
        return s + "USDT" if s in t["symbols"] else None

    @staticmethod
    def _share(rows):
        vol = sum(float(r[5]) for r in rows); tb = sum(float(r[9]) for r in rows)
        return (tb / vol if vol > 0 else None), sum(float(r[7]) for r in rows)

    def summary(self, symbol: str, t0: float, t1: Optional[float] = None) -> Optional[dict]:
        if not self.enabled(): return None
        pair = self.pair(symbol)
        if not pair: return None
        t1 = t1 or time.time()
        try:
            after = self.http.get("binance", API, {"symbol": pair, "interval": "1m", "startTime": int(t0 * 1000), "endTime": int(t1 * 1000), "limit": 1000}, gap=0.3, retries=1)
            before = self.http.get("binance", API, {"symbol": pair, "interval": "1h", "endTime": int(t0 * 1000), "limit": 24}, gap=0.3, retries=1)
        except Exception as e:
            log.info("trade flow %s unavailable: %s", pair, type(e).__name__); return None
        s1, q1 = self._share(after or []); s0, _ = self._share(before or [])
        if s1 is None or s0 is None: return None
        return {"pair": pair, "share": s1, "base": s0, "quote_vol": q1, "bars": len(after)}
