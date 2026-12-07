"""Public leaderboard (feature `leaderboard`): net exchange flow per tracked firm over 1h / 24h / 7d / 30d.

The watcher writes a small JSON file each run; `scripts/pages_sync.sh` force-pushes it (with the static page) as the only commit
on `gh-pages`, at most every `leaderboard.min_interval_min` (default 15). The page is https://aidenrichtwitter-glitch.github.io/mm-watcher/
(override with `leaderboard.url`). Windows that are longer than the collected history are marked incomplete
("collecting data since <date>"). No hit-rate percentages. Flows = alerted exchange deposits/withdrawals of tracked wallets only.
"""
from __future__ import annotations
import json, logging, os, time
from collections import defaultdict
from typing import Optional
from .scoreboard import cst_stamp

log = logging.getLogger("mmw.leaderboard")
NOTE = "Tracked wallets, alerted flows only. Direction is a guess, not a confirmed trade."
NOTE_UNLABELED = "Unlabeled wallets: transfers to or from addresses we could not match to an exchange or a tracked firm. Possible client/OTC, not confirmed."
DEFAULT_WINDOWS = {"1h": 3600, "24h": 86400, "7d": 604800, "30d": 2592000}
WINDOW_ORDER = ("1h", "24h", "7d", "30d")

def _usd(x) -> float:
    return round(float(x or 0), 2)

def _triple(dep, wd):
    dep, wd = _usd(dep), _usd(wd)
    return {"dep": dep, "wd": wd, "net": _usd(dep - wd)}

def _pair(out, inn):
    out, inn = _usd(out), _usd(inn)
    return {"out": out, "in": inn, "net": _usd(out - inn)}

class Leaderboard:
    def __init__(self, cfg, state, registry, formatter=None):
        self.cfg, self.state, self.reg, self.fmt = cfg, state, registry, formatter
    def enabled(self): return bool(self.cfg["features"].get("leaderboard"))
    @property
    def c(self): return self.cfg.get("leaderboard") or {}
    def url(self) -> str:
        return (self.c.get("url") or "https://aidenrichtwitter-glitch.github.io/mm-watcher/").rstrip("/") + "/"
    def windows(self):
        w = self.c.get("windows") or DEFAULT_WINDOWS
        return [(k, int(w[k])) for k in WINDOW_ORDER if k in w]

    def _start(self, now: float) -> Optional[float]:
        """Earliest moment we have data for (first logged alert, else the stored history:start)."""
        t = self.state.earliest_alert_ts()
        marked = self.state.get("history:start")
        cands = [x for x in (t, marked) if isinstance(x, (int, float)) and x > 0]
        return min(cands) if cands else None

    def _mark_start(self, now: float):
        if self.state.get("history:start") is None:
            self.state.set("history:start", self.state.earliest_alert_ts() or now)

    def build(self, now=None) -> dict:
        now = now or time.time()
        self._mark_start(now)
        start = self._start(now)
        wins = self.windows()
        topn = int(self.c.get("breakdown_top", 8))
        emo_map = (self.fmt.o.get("entity_emoji_map") or {}) if self.fmt else {}
        entities = sorted({w.entity for w in self.reg.watch})
        win_meta = {}
        for name, sec in wins:
            complete = bool(start is not None and (now - start) >= sec - 60)    # 60s slack so a just-matured window counts
            win_meta[name] = {"seconds": sec, "complete": complete,
                              "collecting_since": cst_stamp(start) if start and not complete else None,
                              "collecting_since_ts": (start if start and not complete else None)}
        firms = []
        totals = {name: {"dep": 0.0, "wd": 0.0, "net": 0.0} for name, _ in wins}
        unk_on = bool(self.cfg["features"].get("unknown_flows")); unk_tot = {name: [0.0, 0.0] for name, _ in wins}
        longest = max((sec for _, sec in wins), default=0)
        for ent in entities:
            row = {"entity": ent, "emoji": emo_map.get(ent, ""), "windows": {}, "breakdown": {}}
            if unk_on:
                urows = self.state.unknown_rows(ent, now - longest, now, entities)       # one query per firm; windows filter it
                row["unlabeled"], row["unlabeled_breakdown"] = {}, {}
            for name, sec in wins:
                since = now - sec
                dep, wd = self.state.flow_sums(ent, since, now)
                t = _triple(dep, wd); row["windows"][name] = t
                totals[name]["dep"] = _usd(totals[name]["dep"] + t["dep"])
                totals[name]["wd"] = _usd(totals[name]["wd"] + t["wd"])
                totals[name]["net"] = _usd(totals[name]["dep"] - totals[name]["wd"])
                br = self.state.flow_breakdown(ent, since, now)[:topn]
                row["breakdown"][name] = [{"chain": c, "symbol": s, **_triple(d, w)} for c, s, d, w in br]
                if unk_on:
                    o = i = 0.0; acc = {}
                    for ts, kind, usd, chain, sym in urows:
                        if ts < since: continue
                        a = acc.setdefault((chain, sym), [0.0, 0.0])
                        if kind == "out": o += usd; a[0] += usd
                        else: i += usd; a[1] += usd
                    row["unlabeled"][name] = _pair(o, i)
                    unk_tot[name][0] += o; unk_tot[name][1] += i
                    top = sorted(acc.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:topn]
                    row["unlabeled_breakdown"][name] = [{"chain": c, "symbol": s, **_pair(a[0], a[1])} for (c, s), a in top]
            firms.append(row)
        firms.sort(key=lambda r: -abs(r["windows"].get("24h", {}).get("net") or 0))
        out = {"updated_ts": now, "updated": cst_stamp(now),
               "collecting_since_ts": start, "collecting_since": cst_stamp(start) if start else None,
               "windows": win_meta, "firms": firms, "totals": {k: _triple(v["dep"], v["wd"]) for k, v in totals.items()},
               "note": NOTE, "url": self.url()}
        if self.cfg["features"].get("exchange_whales"): out["exchange_whales"] = self._whales(wins, now, longest)
        if unk_on:
            out["totals_unlabeled"] = {k: _pair(*v) for k, v in unk_tot.items()}; out["note_unlabeled"] = NOTE_UNLABELED
        return out

    def _whales(self, wins, now, longest) -> dict:
        """Separate section: exchange whale moves per window (internal / apparent external / inflow per exchange + the largest moves). Never in `windows`/`totals`."""
        from . import whales
        from .formatter import tx_link
        allr = whales.rows(self.state, now - longest, now); n_top = int(self.c.get("whale_top", 5)); per = {}
        for name, sec in wins:
            rs = [a for a in allr if a.ts >= now - sec]
            ex = {e: {c: {"usd": _usd(v[0]), "n": int(v[1])} for c, v in d.items()} for e, d in whales.by_exchange(rs).items()}
            tot = {c: {"usd": _usd(v[0]), "n": int(v[1])} for c, v in whales.summary(rs).items()}
            top = [{"ts": a.ts, "time": cst_stamp(a.ts), "usd": _usd(a.usd), "amount": a.amt, "class": whales.cls(a), "exchange": whales.exchange(a),
                    "label": a.entity, "chain": a.chain, "tx": a.tx, "url": tx_link(a.chain, a.tx)} for a in sorted(rs, key=lambda a: -a.usd)[:n_top]]
            per[name] = {"exchanges": ex, "totals": tot, "largest": top}
        return {"note": whales.NOTE, "labels": whales.CLASS_LABEL, "windows": per}

    def write(self, path=None, now=None) -> Optional[dict]:
        if not self.enabled(): return None
        data = self.build(now)
        path = path or os.path.join(self.cfg["state"]["dir"], "leaderboard.json")
        os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f: json.dump(data, f, separators=(",", ":"))
        os.replace(tmp, path)
        log.info("leaderboard.json written (%d firms, since %s)", len(data["firms"]), data["collecting_since"] or "n/a")
        return data
