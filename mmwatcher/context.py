"""Context enrichment from SQLite history: size vs the wallet's 7-day median, and dormancy ("first move in N days")."""
from __future__ import annotations
import statistics
from .models import Alert, Swap, Transfer, UtxoTx
from .baserates import BaseRates

class Enricher:
    def __init__(self, cfg, state, registry, btc_price):
        self.cfg, self.state, self.reg, self.btc_price = cfg, state, registry, btc_price
        self.base = BaseRates(cfg)

    def anomaly(self, a: Alert):
        """'largest <entity> <kind> in 30d' among this entity's alerted moves (needs anomaly.min_prior earlier alerts in the window)."""
        if not self.cfg["features"].get("anomaly_30d") or a.kind in ("bmove", "perp"): return
        an = self.cfg["anomaly"]
        prev = self.state.alerts_where("entity=? AND kind=? AND ts>=? AND ts<? AND key!=?", (a.entity, a.kind, a.ts - an["window_days"] * 86400, a.ts, a.key))
        prev = [p for p in prev if p.tier != "sub"]                  # unposted aggregate parts are not "alerted" moves
        if len(prev) >= an["min_prior"] and a.usd > max(p.usd for p in prev):
            a.badges.append(f"anomaly:🚨 largest {a.entity} {a.kind} in {an['window_days']}d (vs {len(prev)} alerted)")

    def enrich(self, a: Alert):
        """Call BEFORE recording the alert's own transfer in history, so it never counts as its own 'prior' transfer."""
        if a.kind in ("bmove", "perp") or not a.wallet: return
        self.anomaly(a)
        b = self.base.badge(a)
        if b: a.badges.append(b)
        f, h = self.cfg["features"], self.cfg["history"]
        if f.get("size_context"):
            vals = self.state.history_values(a.wallet, a.ts - h["window_days"] * 86400, a.ts, a.key)
            if len(vals) >= h["min_samples"]:
                med = statistics.median(vals)
                if med > 0: a.size_mult = round(a.usd / med, 1)
        if f.get("dormancy_context"):
            last = self.state.history_last_ts(a.wallet, a.ts, a.key)
            if last is not None and (a.ts - last) / 86400 >= h["dormant_days"]:
                a.dormant_days = int((a.ts - last) / 86400)

    def record(self, obs):
        """Add an observation (alerting or not) to wallet history if it is >= history.min_usd. Baseline observations count too."""
        mn = self.cfg["history"]["min_usd"]
        if isinstance(obs, Swap):
            if obs.usd and obs.usd >= mn: self.state.history_add(obs.wallet, obs.key, obs.ts, obs.chain, obs.entity, obs.usd)
        elif isinstance(obs, Transfer):
            if obs.usd and obs.usd >= mn: self.state.history_add(obs.wallet, obs.key, obs.ts, obs.chain, obs.entity, obs.usd)
        elif isinstance(obs, UtxoTx):
            watched_in = [a for a in obs.ins if self.reg.watch_row("bitcoin", a)]
            watched_out = [a for a in obs.outs if self.reg.watch_row("bitcoin", a)]
            if not (watched_in or watched_out): return
            price = self.btc_price()
            if not price: return
            w = (watched_in or watched_out)[0]
            if watched_in:
                sats = sum(v for a, v in obs.outs.items() if a not in obs.ins and not self.reg.watch_row("bitcoin", a))
            else:
                sats = sum(obs.outs[a] for a in watched_out)
            usd = sats / 1e8 * price
            if usd >= mn: self.state.history_add(w, f"btc:{obs.txid}", obs.ts, "bitcoin", self.reg.watch_row("bitcoin", w).entity, usd)
