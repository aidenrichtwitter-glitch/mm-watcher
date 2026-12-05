"""Hyperliquid positions of PUBLICLY ATTRIBUTED market-maker accounts (feature `hyperliquid`).

Accounts come only from lists/hyperliquid.csv, each row citing its public source (no row = no monitoring). One public
`clearinghouseState` call per account per run (POST https://api.hyperliquid.xyz/info, no key). Positions are compared with an
anchor snapshot at least hyperliquid.anchor_min old; per-coin notional changes >= hyperliquid.change_usd produce one 'perp' alert
per account, then the anchor resets. Market makers hedge constantly, so a position change is NOT a directional view."""
from __future__ import annotations
import csv, logging, os, time
from typing import Dict, List
from .formatter import fmt_num, fmt_signed_usd
from .models import Alert

log = logging.getLogger("mmw.hyperliquid")

def load_accounts(cfg) -> List[dict]:
    p = os.path.join(cfg["lists"]["dir"], cfg["hyperliquid"]["list"])
    if not os.path.exists(p): return []
    with open(p, newline="") as f:
        return [r for r in csv.DictReader(f) if str(r.get("enabled", "1")).strip() in ("1", "true", "yes") and r.get("source_url")]

def positions(state_json) -> Dict[str, float]:
    """coin -> signed notional USD (short < 0)."""
    out = {}
    for ap in state_json.get("assetPositions") or []:
        p = ap.get("position") or {}
        try:
            szi = float(p.get("szi") or 0); val = abs(float(p.get("positionValue") or 0))
        except ValueError: continue
        if szi: out[p.get("coin", "?")] = val if szi > 0 else -val
    return out

def describe(coin, before, after) -> str:
    side = lambda v: "long" if v > 0 else "short" if v < 0 else "flat"
    if before == 0: return f"{coin} opened {side(after)} ${fmt_num(abs(after))}"
    if after == 0: return f"{coin} closed {side(before)} ${fmt_num(abs(before))}"
    if (before > 0) != (after > 0): return f"{coin} flipped {side(before)} ${fmt_num(abs(before))} → {side(after)} ${fmt_num(abs(after))}"
    grew = abs(after) > abs(before)
    return f"{coin} {side(after)} {'+' if grew else '−'}${fmt_num(abs(abs(after) - abs(before)))} → ${fmt_num(abs(after))}"

class Hyperliquid:
    def __init__(self, cfg, state, http):
        self.cfg, self.state, self.http = cfg, state, http
    def enabled(self): return bool(self.cfg["features"].get("hyperliquid"))

    def poll(self, now=None) -> List[Alert]:
        if not self.enabled(): return []
        now = now or time.time(); h = self.cfg["hyperliquid"]; out = []
        for acc in load_accounts(self.cfg):
            addr = acc["address"].lower(); k = f"hl:anchor:{addr}"
            try:
                d = self.http.post("hyperliquid", h["api"], {"type": "clearinghouseState", "user": addr}, gap=0.3, retries=1, timeout=20)
            except Exception as e:
                log.info("hyperliquid %s skipped: %s", addr[:8], type(e).__name__); continue
            pos = positions(d)
            self.state.set(f"hl:last:{addr}", {"ts": now, "pos": pos, "acct": float((d.get("marginSummary") or {}).get("accountValue") or 0)})
            anchor = self.state.get(k)
            if anchor is None:                       # first sight: silent baseline
                self.state.set(k, {"ts": now, "pos": pos}); continue
            if now - anchor["ts"] < h["anchor_min"] * 60: continue
            old = anchor["pos"]; ch = []
            for coin in set(old) | set(pos):
                b, a = old.get(coin, 0.0), pos.get(coin, 0.0)
                if abs(a - b) >= h["change_usd"]: ch.append((abs(a - b), coin, b, a))
            self.state.set(k, {"ts": now, "pos": pos})
            if not ch: continue
            ch.sort(reverse=True); total = sum(c[0] for c in ch)
            txt = "; ".join(describe(c, b, a) for _, c, b, a in ch[:4]) + (f"; +{len(ch) - 4} more" if len(ch) > 4 else "")
            mins = int((now - anchor["ts"]) / 60); span = f"{mins // 60}h" if mins >= 60 and mins % 60 < 10 else f"{mins}m"
            out.append(Alert(f"hl:{addr}:{int(now)}", now, "hyperliquid", "perp", acc["entity"], f"{acc['confidence']}-confidence public label",
                             total, txt, addr, span, wallet=addr))
        return out
