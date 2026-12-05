"""Price follow-up: ~1h after an alert is posted, reply to the ORIGINAL Telegram message with the price change since the alert.
Only sendMessage is used (with reply_parameters). Capped separately from alerts; stablecoins and small moves are skipped."""
from __future__ import annotations
import logging, time
from collections import OrderedDict
from typing import List
from .batcher import daily_cap_ok, deliver
from .models import Alert

log = logging.getLogger("mmw.followups")

class FollowUps:
    def __init__(self, cfg, state, pricing, formatter, sinks, tradeflow=None):
        self.cfg, self.state, self.pricing, self.fmt, self.sinks, self.tradeflow = cfg, state, pricing, formatter, sinks, tradeflow
    @property
    def f(self): return self.cfg["followups"]
    def enabled(self): return bool(self.cfg["features"].get("followups"))

    def eligible(self, a: Alert) -> bool:
        stables = {s.upper() for s in self.cfg.get("stablecoins", [])}
        return (self.enabled() and a.kind in self.f["kinds"] and a.usd >= self.f["min_usd"] and a.amount > 0
                and bool(a.symbol) and a.symbol.upper() not in stables)

    def schedule(self, batch: List[Alert], sink: str, message_id: int):
        """Hook called by the batcher right after an alert message was delivered (message_id = id returned by the sink)."""
        due = time.time() + self.f["delay_min"] * 60
        for a in batch:
            if self.eligible(a): self.state.followup_add(a, due, message_id, sink)

    def run(self, force: bool = False) -> int:
        """Send due follow-ups (one reply per original message). force=True treats everything as due (dry-mode demos). Returns messages sent."""
        if not self.enabled(): return 0
        now = time.time(); sent = 0
        due = self.state.followups_due(now + (10 ** 9 if force else 0))
        groups: "OrderedDict[tuple, List[Alert]]" = OrderedDict()
        for a, mid, sink in due: groups.setdefault((mid, sink), []).append(a)
        for (mid, sink), alerts in groups.items():
            if now - min(a.ts for a in alerts) > 8 * 3600 and not force:       # too late to be meaningful
                self.state.followup_done([a.key for a in alerts]); continue
            if len(self.state.post_times(3600, "followup")) >= self.f["max_per_hour"] or not daily_cap_ok(self.state, self.cfg):
                log.warning("follow-up hourly cap reached; holding %d", len(alerts)); break
            by_asset: "OrderedDict[tuple, List[Alert]]" = OrderedDict()
            for a in alerts: by_asset.setdefault((a.chain, a.symbol, a.token), []).append(a)
            entries, answered = [], []
            for (chain, sym, tok), al in list(by_asset.items())[: self.f["max_lines"]]:
                p1 = self.pricing.unit_price_now(chain, sym, tok); a0 = al[0]
                if not p1 or not a0.amount:
                    n = self.state.followup_attempts(a0.key) + 1
                    if n >= self.f["max_attempts"]: self.state.followup_done([a.key for a in al])
                    else: self.state.followup_attempt([a.key for a in al], 300)
                    continue
                flow = self.tradeflow.summary(sym, a0.ts) if self.tradeflow else None
                entries.append({"alerts": al, "p0": a0.usd / a0.amount, "p1": p1, "flow": flow}); answered += [a.key for a in al]
            if not entries: continue
            msg = self.fmt.followup(entries, self.f["delay_min"], mid)
            ok, _ = deliver([s for s in self.sinks if s.name == sink], msg)
            if ok:
                self.state.followup_done(answered); self.state.add_post_time("followup"); sent += 1
                log.info("FOLLOWUP sent as reply to message %s (%d assets)", mid, len(entries))
            else:
                self.state.followup_attempt(answered, 300)
        return sent
