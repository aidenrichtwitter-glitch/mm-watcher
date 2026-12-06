"""Matched flows (feature `matched_flows`): an entity deposits token X to an exchange and, within matched_flows.window_hours,
withdraws stablecoins of a similar USD size from the SAME exchange (or the reverse: stables in, X out). That pattern upgrades the
label to 'likely sold X' / 'likely bought X'. Still an inference: the exchange's internal trades are not visible on-chain.

The later alert carries the badge (and notifies, it is high-signal); the ORIGINAL Telegram message is edited in place
(editMessageText, no extra notification) when it was posted, instead of posting yet another message.
Defaults: window 12h, size ratio >= 0.5 - our defaults, not researched values."""
from __future__ import annotations
import html as _html, logging, time
from typing import List, Optional, Tuple
from .formatter import fmt_num, tx_link
from .models import Alert

log = logging.getLogger("mmw.matched")

class Matcher:
    def __init__(self, cfg, state, sinks):
        self.cfg, self.state, self.sinks = cfg, state, sinks
        self.todo: List[Tuple[Alert, Alert, str]] = []         # (original, later, label) waiting for an edit
    def enabled(self): return bool(self.cfg["features"].get("matched_flows"))
    def stables(self): return {s.upper() for s in self.cfg.get("stablecoins", [])}

    def check(self, a: Alert) -> Optional[str]:
        if not self.enabled() or a.kind not in ("deposit", "withdrawal") or not a.symbol: return None
        m = self.cfg["matched_flows"]; W = m["window_hours"] * 3600; st = self.stables()
        a_stable = a.symbol.upper() in st
        opp = "withdrawal" if a.kind == "deposit" else "deposit"
        cands = [c for c in self.state.alerts_where("entity=? AND kind=? AND ts>=? AND ts<=? AND key!=?", (a.entity, opp, a.ts - W, a.ts + 60, a.key))
                 if c.tier != "sub" and not c.extra.startswith("reclassified") and c.cp == a.cp and c.symbol and (c.symbol.upper() in st) != a_stable
                 and min(c.usd, a.usd) / max(c.usd, a.usd) >= m["min_ratio"] and not any(b.startswith("matched:") for b in c.badges)]
        if not cands: return None
        c = min(cands, key=lambda c: abs(a.ts - c.ts))
        token_alert = a if not a_stable else c
        sold = token_alert.kind == "deposit"            # token went IN to the exchange and stables came OUT -> sold
        label = f"likely {'sold' if sold else 'bought'} {token_alert.symbol}"
        hrs = abs(a.ts - c.ts) / 3600
        a.badges.append(f"matched:🔗 {label} (matches {c.amt} {c.kind} {hrs:.1f}h {'earlier' if c.ts <= a.ts else 'later'} on {a.cp})")
        a.side = "likely_sold" if sold else "likely_bought"
        c.badges.append(f"matched:🔗 {label} (matched by {a.amt} {a.kind})"); c.side = a.side
        self.state.alert_update(c)
        if c.key in self.state.pending_keys():         # still queued: the badge simply rides along, nothing to edit
            c.queued_at = next((p.queued_at for p in self.state.pending_all() if p.key == c.key), time.time()); self.state.pending_add(c)
        else:
            self.todo.append((c, a, label))
        log.info("MATCHED %s %s: %s", a.entity, a.cp, label)
        return label

    def apply_edits(self) -> int:
        """Edit the original posted messages (append an update line). Capped by telegram.max_edits_per_hour; max 3 edits per message."""
        if not self.todo or not self.cfg["matched_flows"].get("edit_original", True): self.todo = []; return 0
        done = 0; cap = self.cfg["telegram"]["max_edits_per_hour"]
        for c, a, label in self.todo:
            info = self.state.message_for_alert(c.key)
            if not info: continue                          # original was digest-only or never posted: the later alert carries the badge
            sink_name, mid, html, edits = info
            if edits >= 3 or len(self.state.post_times(3600, "edit")) >= cap: log.info("edit skipped (cap)"); continue
            add = (f"\n🔗 <b>Update:</b> {_html.escape(label)} · matched by {_html.escape(a.amt)} {a.kind} "
                   f"({'from' if a.kind == 'withdrawal' else 'to'} {_html.escape(a.cp)}) <a href=\"{tx_link(a.chain, a.tx)}\">tx</a>")
            new = html + add
            meta = self.state.message_meta(sink_name, mid); extra = {}
            if meta.get("buttons"): extra["buttons"] = meta["buttons"]          # keep the URL buttons (an edit without reply_markup drops them)
            if meta.get("photo"):
                extra["photo"] = True
                if len(new) > 1024: log.info("edit skipped (caption would exceed 1024 chars)"); continue
            for s in self.sinks:
                if s.name == sink_name and s.edit(mid, new, **extra):
                    self.state.message_update(sink_name, mid, new); self.state.add_post_time("edit"); done += 1
        self.todo = []
        return done
