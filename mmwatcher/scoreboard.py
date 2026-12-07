"""Pinned live scoreboard (feature `scoreboard`): ONE message with each market maker's 24h net exchange flow, edited in place.

- Created once (silent), message_id kept in state key `scoreboard`; pinned with disable_notification. If pinning fails (the bot needs admin
  rights with 'Pin messages') the message is still edited as usual; the failure is logged and stored (state `scoreboard`.pin) and retried
  every scoreboard.pin_retry_hours.
- Edit pace: at most one edit per scoreboard.min_interval_min (default 20 min, i.e. <= 3/hour) and only when the numbers changed (an unchanged board is
  refreshed at most every refresh_unchanged_min so the 'updated' time is honest). These edits are counted as kind 'scoreboard_edit': separate from
  telegram.max_edits_per_hour (matched-flow edits are never starved) and not counted in the 120/day message cap.
- If an edit keeps failing (message deleted), a new scoreboard message is created after 3 failures in a row.
Flows = alerted exchange deposits/withdrawals of tracked wallets (same data as the digest and the net-flow line); direction is a guess."""
from __future__ import annotations
import datetime, hashlib, html as _html, logging, time
from .batcher import daily_cap_ok, deliver
from .formatter import fmt_num, fmt_signed_usd
from .models import Message

log = logging.getLogger("mmw.scoreboard")
CST = datetime.timezone(datetime.timedelta(hours=-6))
CELLS = 5

def cst_stamp(ts: float) -> str:
    d = datetime.datetime.fromtimestamp(ts, CST); hr = d.hour % 12 or 12
    return f"{d.strftime('%b')} {d.day}, {hr}:{d.minute:02d} {'AM' if d.hour < 12 else 'PM'} CST"

def flow_bar(net: float, gross: float, maxabs: float) -> str:
    """🟥 = net deposits INTO exchanges, 🟩 = net withdrawals OUT of exchanges; ⬜ pads to 5 cells. Within 5% of balanced -> all ⬜."""
    if gross <= 0 or abs(net) < 0.05 * gross or maxabs <= 0: return "⬜" * CELLS
    n = max(1, min(CELLS, round(CELLS * abs(net) / maxabs)))
    return ("🟥" if net > 0 else "🟩") * n + "⬜" * (CELLS - n)

def unlabeled_by_firm(state, entities, since, now) -> dict:
    """{entity: (out_usd, in_usd)} for transfers to / from UNLABELED wallets (a separate category from exchange flows); only firms with any."""
    out = {}
    for ent in entities:
        rows = state.unknown_rows(ent, since, now, entities)
        o = sum(r[2] for r in rows if r[1] == "out"); i = sum(r[2] for r in rows if r[1] == "in")
        if o + i > 0: out[ent] = (o, i)
    return out

def whale_lines(alerts) -> list:
    """Lines for the 'Exchange whale moves' block: per exchange, one line per class (internal / apparent external / inflow); [] when none."""
    from . import whales
    out = []
    for ex, d in sorted(whales.by_exchange(alerts).items(), key=lambda kv: -sum(v[0] for v in kv[1].values())):
        out.append(f"🏦 <b>{_html.escape(ex)}</b>")
        for c in ("internal", "external", "inflow"):
            if c in d: out.append(f"    {whales.CLASS_LABEL[c]}: <b>${fmt_num(d[c][0])}</b> ({int(d[c][1])})")
    return out

UNLABELED_NOTE = "<i>Unlabeled = not matched to an exchange or\na tracked firm. Possible client/OTC, unconfirmed.</i>"

class Scoreboard:
    def __init__(self, cfg, state, registry, formatter, sinks):
        self.cfg, self.state, self.reg, self.fmt, self.sinks = cfg, state, registry, formatter, sinks
        self.last_action = ""
    def enabled(self): return bool(self.cfg["features"].get("scoreboard"))
    @property
    def c(self): return self.cfg["scoreboard"]
    def sink(self):
        tg = [s for s in self.sinks if s.name == "telegram"]
        return (tg or self.sinks[:1] or [None])[0]

    # ------------------------------------------------------------------ content
    def build(self, now: float):
        """-> (Message, content_hash). The hash ignores the 'updated' time so unchanged numbers are detected."""
        win = int(self.c["window_hours"]) * 3600
        rows = []
        for ent in sorted({w.entity for w in self.reg.watch}):
            dep, wd = self.state.flow_sums(ent, now - win, now)
            rows.append({"entity": ent, "dep": dep, "wd": wd, "net": dep - wd, "gross": dep + wd})
        live = sorted([r for r in rows if r["gross"] > 0], key=lambda r: -abs(r["net"])); quiet = [r["entity"] for r in rows if r["gross"] <= 0]
        maxabs = max([abs(r["net"]) for r in live] or [0])
        emo = self.fmt.o.get("entity_emoji_map") or {}
        vis = [f"📌 <b>MM scoreboard · {self.c['window_hours']}h net exchange flow</b>"]
        det = []
        for r in live:
            em = (emo.get(r["entity"]) if self.fmt.on("entity_emoji") else "") or "•"
            vis.append(f"{em} {_html.escape(r['entity'])}  {flow_bar(r['net'], r['gross'], maxabs)}  <b>{fmt_signed_usd(r['net'])}</b>")
            det.append(f"{em} {_html.escape(r['entity'])}: dep ${fmt_num(r['dep'])} · wd ${fmt_num(r['wd'])}")
        if not live: vis.append("No flows above the alert\nthresholds in this window.")
        if quiet: vis.append("Quiet: " + ", ".join(_html.escape(q) for q in quiet))
        tot_d, tot_w = sum(r["dep"] for r in rows), sum(r["wd"] for r in rows)
        vis.append("🟥 into exchanges · 🟩 out of exchanges")
        det.append(f"All: net {fmt_signed_usd(tot_d - tot_w)} · dep ${fmt_num(tot_d)} · wd ${fmt_num(tot_w)}")
        if self.fmt.on("unknown_flows"):
            ents = sorted({w.entity for w in self.reg.watch}); unk = unlabeled_by_firm(self.state, ents, now - win, now)
            if unk:
                det.append("\n<b>Unlabeled wallets</b> (not in net)")
                for ent, (o, i) in sorted(unk.items(), key=lambda kv: -(kv[1][0] + kv[1][1])):
                    em = (emo.get(ent) if self.fmt.on("entity_emoji") else "") or "•"
                    det.append(f"{em} {_html.escape(ent)}: to ${fmt_num(o)} · from ${fmt_num(i)}")
                det.append(f"All: to ${fmt_num(sum(v[0] for v in unk.values()))} · from ${fmt_num(sum(v[1] for v in unk.values()))}")
                det.append(UNLABELED_NOTE)
        if self.fmt.on("exchange_whales"):
            from . import whales
            wr = whales.rows(self.state, now - win, now); wl = whale_lines(wr)
            if wl:
                t = whales.summary(wr); parts = [f"{c} ${fmt_num(t[c][0])}" for c in ("internal", "external", "inflow") if t[c][1]]
                vis.append(f"🏦 Exchange whales: {' · '.join(parts)}\n(own section, not in net)")
                det.append(f"\n<b>Exchange whale moves</b> · {self.c['window_hours']}h (not in net)"); det.extend(wl); det.append(f"<i>{_html.escape(whales.NOTE_SHORT)}</i>")
        det.append("<i>Tracked wallets, alerted flows only.\nDirection is a guess, not a confirmed trade.</i>")
        body = "\n".join(vis)
        expandable = self.fmt.on("expandable")
        tail_det = ("<blockquote expandable>" + "\n".join(det) + "</blockquote>") if expandable else "\n".join(det)
        stamp = f"🕒 Updated {cst_stamp(now)}"
        html = body + "\n" + tail_det + "\n" + stamp
        h = hashlib.sha1((body + tail_det).encode()).hexdigest()
        from .cards import nav_buttons, to_plain
        btns = [nav_buttons(self.fmt)] if (self.fmt.on("url_buttons") and nav_buttons(self.fmt)) else None
        return Message(html=html, plain=to_plain(html), alerts=[], kind="scoreboard", silent=True, category="Digest", buttons=btns), h

    # ------------------------------------------------------------------ pin / create / edit
    def _pin(self, sink, mid, st, now) -> None:
        ok = False
        try: ok = bool(sink.pin(mid))
        except Exception as e: log.error("pin error: %s", type(e).__name__)
        st["pin"] = {"ok": ok, "err": "" if ok else str(getattr(sink, "last_error", ""))[:160], "ts": now}
        if ok: log.info("scoreboard pinned (message %s)", mid)
        else: log.warning("SCOREBOARD NOT PINNED: %s. The bot needs admin rights with 'Pin messages'; the scoreboard keeps updating unpinned.", st["pin"]["err"])

    def _create(self, sink, st, now) -> bool:
        if not daily_cap_ok(self.state, self.cfg): log.warning("daily cap: scoreboard creation postponed"); return False
        msg, h = self.build(now)
        ok, ids = deliver([sink], msg)
        if not ok or not ids: return False
        self.state.add_post_time("scoreboard")
        st.update({"message_id": ids[0][1], "sink": sink.name, "last_ts": now, "hash": h, "fails": 0, "created_ts": now, "buttons": msg.buttons})
        if self.c.get("pin", True): self._pin(sink, ids[0][1], st, now)
        self.last_action = "created"; log.info("SCOREBOARD created (message %s)", ids[0][1]); return True

    def maybe_update(self, now=None) -> str:
        """Create / edit / skip. Returns 'created' | 'edited' | 'skipped' | 'failed' | 'off'."""
        if not self.enabled(): return "off"
        sink = self.sink()
        if not sink: return "off"
        now = now or time.time(); st = dict(self.state.get("scoreboard") or {})
        if not st.get("message_id"):
            ok = self._create(sink, st, now); self.state.set("scoreboard", st); return "created" if ok else "failed"
        if self.c.get("pin", True) and not (st.get("pin") or {}).get("ok") and now - (st.get("pin") or {}).get("ts", 0) >= self.c["pin_retry_hours"] * 3600:
            self._pin(sink, st["message_id"], st, now)
        msg, h = self.build(now)
        buttons_changed = msg.buttons != st.get("buttons")          # format upgrade (e.g. a new Leaderboard button): edit even inside the interval
        if not buttons_changed and now - st.get("last_ts", 0) < self.c["min_interval_min"] * 60:
            self.state.set("scoreboard", st); return "skipped"
        if not buttons_changed and h == st.get("hash") and now - st.get("last_ts", 0) < self.c["refresh_unchanged_min"] * 60:
            self.state.set("scoreboard", st); return "skipped"
        ok = False
        try: ok = bool(sink.edit(st["message_id"], msg.html, buttons=msg.buttons))
        except Exception as e: log.error("scoreboard edit error: %s", type(e).__name__)
        if ok:
            st.update({"last_ts": now, "hash": h, "fails": 0, "buttons": msg.buttons}); self.state.add_post_time("scoreboard_edit"); res = "edited"
        else:
            st["fails"] = st.get("fails", 0) + 1; st["last_ts"] = now; res = "failed"       # also paces retries by the edit interval
            if st["fails"] >= 3:
                log.warning("scoreboard edit failed %d times in a row: creating a new scoreboard message", st["fails"])
                if self._create(sink, st, now): res = "created"
        self.state.set("scoreboard", st); return res
