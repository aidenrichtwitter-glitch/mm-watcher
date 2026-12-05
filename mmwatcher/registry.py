"""Labels registry: watched wallets + known exchange addresses, loaded from CSV or JSON files (re-read every cycle)."""
from __future__ import annotations
import csv, json, os
from dataclasses import dataclass
from typing import Dict, List, Optional
from .models import norm_addr

@dataclass
class WatchRow:
    chain: str; address: str; entity: str; label: str = ""; confidence: str = ""
    key: str = ""

class Registry:
    def __init__(self, lists_dir: str, watchlist: str, exchanges: List[str]):
        self.dir, self.watchlist_file, self.exchange_files = lists_dir, watchlist, exchanges
        self.watch: List[WatchRow] = []
        self.watch_by_key: Dict[tuple, WatchRow] = {}
        self.exchanges: Dict[str, Dict[str, dict]] = {}
        self.reload()

    @staticmethod
    def _rows(path):
        if path.endswith(".json"):
            with open(path) as f: return json.load(f)
        with open(path, newline="") as f: return list(csv.DictReader(f))

    def reload(self):
        w, by = [], {}
        p = os.path.join(self.dir, self.watchlist_file)
        for r in self._rows(p):
            if str(r.get("enabled", "")).strip() not in ("1", "true", "True") or r["address"].startswith("#"): continue
            row = WatchRow(r["chain"], r["address"], r["entity"], r.get("label", ""), r.get("confidence", ""), norm_addr(r["chain"], r["address"]))
            w.append(row); by[(row.chain, row.key)] = row
        ex: Dict[str, Dict[str, dict]] = {}
        for fn in self.exchange_files:
            p = os.path.join(self.dir, fn)
            if not os.path.exists(p): continue
            for r in self._rows(p):
                if r["address"].startswith("#"): continue
                ex.setdefault(r["chain"], {}).setdefault(norm_addr(r["chain"], r["address"]), r)
        self.watch, self.watch_by_key, self.exchanges = w, by, ex

    def watched(self, chain: str) -> List[WatchRow]: return [w for w in self.watch if w.chain == chain]
    def watch_row(self, chain: str, addr: str) -> Optional[WatchRow]: return self.watch_by_key.get((chain, norm_addr(chain, addr)))
    def exchange_row(self, chain: str, addr: str) -> Optional[dict]: return self.exchanges.get(chain, {}).get(norm_addr(chain, addr))
    def exchange_name(self, chain: str, addr: str) -> Optional[str]:
        r = self.exchange_row(chain, addr); return r["exchange"] if r else None
