"""Daily digest at digest.hour_utc (default 00:00 UTC = 6 PM CST): per-entity deposits/withdrawals/net over the last 24h from the alert log."""
from __future__ import annotations
import datetime, logging, time
from .batcher import deliver

log = logging.getLogger("mmw.digest")
CST = datetime.timezone(datetime.timedelta(hours=-6))

class Digest:
    def __init__(self, cfg, state, registry, formatter, sinks):
        self.cfg, self.state, self.reg, self.fmt, self.sinks = cfg, state, registry, formatter, sinks
    def enabled(self): return bool(self.cfg["features"].get("daily_digest"))

    def _boundary(self, now_utc: datetime.datetime) -> datetime.datetime:
        return now_utc.replace(hour=self.cfg["digest"]["hour_utc"], minute=0, second=0, microsecond=0)

    def build(self, now: float):
        since = now - 86400; alerts = self.state.alerts_between(since, now)
        per = {}
        for a in alerts:
            if a.kind in ("bmove", "perp") or a.key.startswith("agg:"): continue      # aggregate rows: their parts are already counted
            e = per.setdefault(a.entity, {"entity": a.entity, "dep": 0.0, "wd": 0.0, "n": 0, "gross": 0.0, "swaps": 0, "small": 0})
            e["n"] += 1; e["gross"] += a.usd
            if a.kind == "deposit": e["dep"] += a.usd
            elif a.kind == "withdrawal": e["wd"] += a.usd
            elif a.kind == "swap": e["swaps"] += 1
            if a.tier in ("digest", "sub"): e["small"] += 1
        hold = self.state.holdings_by_entity() if self.cfg["features"].get("holdings") else {}
        for e in per.values():
            d7, w7 = self.state.flow_sums(e["entity"], now - 7 * 86400, now)
            e["net7"] = d7 - w7
            if e["entity"] in hold: e["holdings"] = hold[e["entity"]]["total"]
        rows = sorted(per.values(), key=lambda e: -e["gross"]); top = self.cfg["digest"]["top_entities"]
        watched = sorted({w.entity for w in self.reg.watch})
        end_cst = datetime.datetime.fromtimestamp(now, CST)
        hr = end_cst.hour % 12 or 12; ap = "AM" if end_cst.hour < 12 else "PM"
        label = f"24h to {hr} {ap} CST · {end_cst.strftime('%b')} {end_cst.day}"
        st = {"label": label, "total": len(alerts), "entities": rows[:top], "more_entities": max(0, len(rows) - top),
              "largest": sorted([a for a in alerts if a.kind not in ("bmove", "perp") and a.tier != "sub"], key=lambda a: -a.usd)[: self.cfg["digest"]["top_flows"]],
              "holdings_note": ("Holdings = latest balance snapshots of tracked wallets only (not the firms' total books)." if hold else ""),
              "bmoves": [a for a in alerts if a.kind == "bmove"], "quiet": [e for e in watched if e not in per]}
        return self.fmt.digest(st)

    def send_now(self, now=None) -> bool:
        msg = self.build(now or time.time())
        ok, _ = deliver(self.sinks, msg)
        if ok: self.state.add_post_time("digest")
        return ok

    def maybe_send(self, now=None) -> bool:
        if not self.enabled(): return False
        now = now or time.time(); utc = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        b = self._boundary(utc); today = utc.date().isoformat(); last = self.state.get("digest:last")
        if last is None:                        # first start: don't send a stale digest, wait for the next boundary
            self.state.set("digest:last", today if utc >= b else (utc.date() - datetime.timedelta(days=1)).isoformat()); return False
        if utc < b or last == today: return False
        if self.send_now(now):
            self.state.set("digest:last", today); log.info("DIGEST sent"); return True
        return False
