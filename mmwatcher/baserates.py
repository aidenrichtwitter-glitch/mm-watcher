"""Historical base-rate line (feature `base_rates`). Reads the output of the OFFLINE study research/track_record.py
(pre-registered in docs/PREREG_track_record.md). Only cells with n >= base_rates.min_n are ever shown, always labelled as a
historical base rate with its 95% CI - never as a prediction."""
from __future__ import annotations
import json, logging, os
from typing import Optional

log = logging.getLogger("mmw.baserates")
ALIASES = {"WETH": "ETH", "WBTC": "BTC", "CBBTC": "BTC"}

class BaseRates:
    def __init__(self, cfg):
        self.cfg = cfg; self._cells = None; self._mtime = None
    def path(self):
        p = self.cfg["base_rates"]["file"]
        return p if os.path.isabs(p) else os.path.join(self.cfg["state"]["dir"], p)
    def cells(self):
        p = self.path()
        try: m = os.path.getmtime(p)
        except OSError: return {}
        if m != self._mtime:
            try:
                d = json.load(open(p)); self._cells = {tuple(c["cell"]): c for c in d.get("cells", [])}; self._mtime = m
            except Exception as e:
                log.warning("cannot read %s: %s", p, type(e).__name__); self._cells = {}
        return self._cells or {}

    def badge(self, a) -> Optional[str]:
        if not self.cfg["features"].get("base_rates") or a.kind not in ("deposit", "withdrawal") or not a.symbol: return None
        cells = self.cells()
        if not cells: return None
        h = self.cfg["base_rates"]["horizon"]; mn = self.cfg["base_rates"]["min_n"]
        sym = ALIASES.get(a.symbol.upper(), a.symbol.upper())
        if sym in {s.upper() for s in self.cfg.get("stablecoins", [])}: return None     # the study excludes stablecoins
        for cell in ((a.entity, sym, a.kind, h), (a.entity, "*", a.kind, h)):
            c = cells.get(cell)
            if c and c["n"] >= mn:
                what = "lower" if a.kind == "deposit" else "higher"
                k = c["share_lower"] if a.kind == "deposit" else c["share_higher"]
                lo, hi = c["ci_lower"] if a.kind == "deposit" else c["ci_higher"]
                scope = sym if cell[1] != "*" else "all tokens"
                return (f"base:📚 past {a.entity} {a.kind}s ({scope}): price {what} {h} later in {k * 100:.0f}% of {c['n']} "
                        f"(95% CI {lo * 100:.0f}–{hi * 100:.0f}%) · historical base rate, not a prediction")
        return None
