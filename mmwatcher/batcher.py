"""Queue -> batch (window) -> rate cap -> sinks. Dedupe via State. Same semantics as the v1 watcher, plus per-entity net-flow data,
alert logging (for net flow / digest) and a hook so follow-ups can learn the posted message_id."""
from __future__ import annotations
import logging, time
from typing import Callable, List, Optional
from .formatter import Formatter
from .models import Alert, Delivery, Message
from .state import State
from . import minichart
from .tiers import batch_silent, tier_of

log = logging.getLogger("mmw.batcher")

def daily_cap_ok(state, cfg) -> bool:
    cap = (cfg.get("telegram") or {}).get("max_messages_per_day")
    return not cap or state.post_count(86400) < cap

def deliver(sinks, msg: Message):
    """Send to every sink. Returns (all_required_ok, [(sink_name, message_id)])."""
    ok = True; ids = []
    for s in sinks:
        try: r = s.send(msg)
        except Exception as e: log.error("sink %s error: %s", s.name, type(e).__name__); r = Delivery(False)
        if isinstance(r, bool): r = Delivery(r)
        if r.ok and r.message_id: ids.append((s.name, r.message_id))
        if not r.ok and s.required: ok = False
    return ok, ids

class Batcher:
    def __init__(self, cfg, state: State, formatter: Formatter, sinks: list, on_posted: Optional[Callable] = None, market=None):
        self.cfg, self.state, self.fmt, self.sinks, self.on_posted, self.market = cfg, state, formatter, sinks, on_posted, market
    def b(self, k): return self.cfg["batching"][k]

    def queue(self, alerts: List[Alert]):
        now = time.time(); known = self.state.pending_keys()
        for a in alerts:
            if a.key in known or self.state.is_posted(a.key): continue
            if now - a.ts > self.b("stale_alert_max_age_min") * 60: continue
            if not a.tier: a.tier = tier_of(a, self.cfg)
            self.state.log_alert(a)
            if a.tier == "digest":                       # low-priority: logged for net flows + digest, never posted to the chat
                self.state.mark_posted([a.key]); log.info("DIGEST-ONLY %s", self.fmt.line(a, False)); continue
            a.queued_at = now; self.state.pending_add(a); known.add(a.key)
            log.info("QUEUED [%s] %s", a.tier, self.fmt.line(a, False))

    def netflows(self, batch: List[Alert]):
        if not self.fmt.on("net_flow_line"): return None
        now = time.time(); since = now - self.cfg["net_flow"]["window_min"] * 60
        return {e: self.state.flow_sums(e, since, now + 60) for e in {a.entity for a in batch if a.kind != "bmove"}}

    def market_ctx(self, batch: List[Alert]):
        """Price at alert time + 1h change for the assets of the biggest cards (free candle sources; {} when unavailable)."""
        if not self.market or not self.fmt.on("card_layout") or not (self.fmt.on("price_line") or self.fmt.on("mini_chart")): return None
        top_n = int((self.cfg.get("card") or {}).get("top_n", 5)); pairs = []; seen = set()
        for a in sorted(batch, key=lambda a: -a.usd):
            if not a.symbol or a.kind == "perp" or a.symbol.upper() in seen: continue
            seen.add(a.symbol.upper()); pairs.append((a.symbol, a.ts))
            if len(pairs) >= top_n: break
        try: return self.market.context(pairs)
        except Exception: log.exception("market context failed"); return None

    def attach_chart(self, msg: Message):
        """Whale card: render the mini chart and send the card as its caption (only if it fits 1024 chars; otherwise the card stays text)."""
        if not (msg.chart_req and self.market and self.fmt.on("mini_chart")): return
        if len(msg.html) > 1024: log.info("whale card too long for a caption (%d chars): text only", len(msg.html)); return
        png = minichart.make(self.market, msg.chart_req)
        if png: msg.photo = png

    def flush(self, force: bool = False) -> int:
        """Send due batches; returns number of messages sent."""
        sent = 0; now = time.time()
        stale = [a.key for a in self.state.pending_all() if now - a.ts > self.b("stale_alert_max_age_min") * 60]
        if stale: self.state.pending_remove(stale)
        while True:
            pend = self.state.pending_all()
            if not pend: break
            for a in pend:
                if not a.tier: a.tier = tier_of(a, self.cfg)        # alerts queued by an older version
            now = time.time()
            if not force and now - min(a.queued_at for a in pend) < self.b("window_sec"): break
            if len(self.state.post_times(3600, "alert")) >= self.b("max_messages_per_hour"):
                log.warning("hourly cap reached (%d); holding %d alerts", self.b("max_messages_per_hour"), len(pend)); break
            if not daily_cap_ok(self.state, self.cfg):
                log.warning("daily message cap reached; holding %d alerts", len(pend)); break
            # notify-tier alerts first; then exchange flows / swaps before transfers to unlabeled wallets (so the new category can never crowd them
            # out of a capped hour); then oldest first
            # Silent exchange whale moves (below the notify bar; ~40/day) share the second class with unlabeled-wallet transfers, so neither crowds the
            # core flows out of a capped hour; anything waiting longer than batching.promote_after_min moves up to the first class (nothing starves).
            # Notify-tier whale moves (>= tiers.exchange_whale_notify_usd) are already first via their tier. Everything is logged before it queues.
            promote = self.b("promote_after_min") * 60
            low = lambda a: 1 if (((a.kind in ("out", "in") and a.cp_kind == "unknown") or a.kind == "bmove") and now - a.ts < promote) else 0
            batch = sorted(pend, key=lambda a: (0 if (a.tier or "notify") == "notify" else 1, low(a), a.ts))[: self.b("max_lines_per_message")]
            batch.sort(key=lambda a: a.ts)
            msg = self.fmt.message(batch, self.netflows(batch), self.market_ctx(batch))
            msg.silent = batch_silent(batch, self.cfg, now)
            self.attach_chart(msg)
            ok, ids = deliver(self.sinks, msg)
            if not ok: break
            keys = [a.key for a in batch]
            for sink_name, mid in ids:
                snk = next((x for x in self.sinks if x.name == sink_name), None)
                photo = bool(msg.photo) and bool(getattr(snk, "last_photo", True))
                self.state.message_add(sink_name, mid, "alert", msg.html, keys, meta=({"buttons": msg.buttons, "photo": photo} if (msg.buttons or photo) else None))
            self.state.mark_posted(keys); self.state.pending_remove(keys); self.state.add_post_time("alert"); sent += 1
            log.info("POSTED message with %d alerts (%d still pending)", len(batch), len(pend) - len(batch))
            if self.on_posted and ids:
                try: self.on_posted(batch, ids[0][0], ids[0][1])
                except Exception: log.exception("on_posted hook failed")
        self.state.prune()
        return sent
