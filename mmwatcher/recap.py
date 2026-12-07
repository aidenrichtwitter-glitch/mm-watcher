"""Daily recap at 8 AM CST (feature `daily_recap`): top moves, net exchange flow per firm, and how the last 24h of 'possible sell / possible buy'
guesses looked in price since. Works with 5-minute one-shot runs: the first run at or after recap.hour_cst (CST = UTC-6) posts it and sets the state
flag `recap:last` = that CST date, so it posts once per day (a run that comes late, e.g. after a dropped cron, still posts it that day).
First start never posts a stale recap: the flag is set and the first one goes out at the next 08:00 CST.
The 'since' part is deliberately neutral: price change since the alert, a reminder that it is not proof, NO hit-rate percentages (none passed strict testing)."""
from __future__ import annotations
import datetime, html as _html, logging, time
from .batcher import daily_cap_ok, deliver
from .cards import Group, esc_attr, to_plain
from .formatter import CHAIN_NAME, fmt_num, fmt_price, fmt_signed_usd, tx_link
from .marketdata import base_symbol
from .models import Message
from . import whales
from .scoreboard import cst_stamp, flow_bar, unlabeled_by_firm, UNLABELED_NOTE, whale_lines

log = logging.getLogger("mmw.recap")
CST = datetime.timezone(datetime.timedelta(hours=-6))
NOTE = ("Price change since an alert is context only.\nIt is not proof the flow was a trade or\nthat it moved the price. Labels are guesses.")

class Recap:
    def __init__(self, cfg, state, registry, formatter, sinks, pricing=None, market=None):
        self.cfg, self.state, self.reg, self.fmt, self.sinks, self.pricing, self.market = cfg, state, registry, formatter, sinks, pricing, market
    def enabled(self): return bool(self.cfg["features"].get("daily_recap"))
    @property
    def c(self): return self.cfg["recap"]

    # ------------------------------------------------------------------ data
    def price_now(self, a):
        p = None
        if self.pricing:
            try: p = self.pricing.unit_price_now(a.chain, a.symbol, a.token)
            except Exception: p = None
        if not p and self.market:
            try:
                ctx = self.market.price_ctx(base_symbol(a.symbol), time.time()); p = ctx["price"] if ctx else None
            except Exception: p = None
        return p

    def calls(self, alerts, now):
        stables = {s.upper() for s in self.cfg.get("stablecoins", [])}
        cands = [a for a in alerts if a.kind in ("deposit", "withdrawal") and a.tier in ("notify", "silent", "") and a.amount > 0
                 and a.symbol and a.symbol.upper() not in stables and not a.parts]
        out = []
        for a in sorted(cands, key=lambda a: -a.usd)[: int(self.c["max_calls"])]:
            p1 = self.price_now(a)
            out.append((a, a.usd / a.amount, p1))
        return out

    def build(self, now: float) -> Message:
        f = self.fmt; since = now - 86400
        alerts = self.state.alerts_between(since, now)
        wh_on = f.on("exchange_whales")
        kinds = ("deposit", "withdrawal", "out", "in", "swap") + (("bmove",) if wh_on else ())
        moves = sorted([a for a in alerts if a.kind in kinds and a.tier != "sub"], key=lambda a: -a.usd)[: int(self.c["top_moves"])]
        d = datetime.datetime.fromtimestamp(now, CST); label = f"24h to {cst_stamp(now)}"
        vis = [f"🌅 <b>MM daily recap</b>\n{_html.escape(label)}\n"]
        vis.append("<b>Top moves</b>")
        if not moves: vis.append("No moves above the thresholds\nin the last 24h.")
        for i, a in enumerate(moves, 1):
            g = Group(f, [a]); tag = f" · {_html.escape(whales.type_tag(a))}" if wh_on else ""
            vis.append(f'{i}. {g.headline()}{tag}\n    {g.who()} · <a href="{esc_attr(tx_link(a.chain, a.tx))}">tx</a>')
        emo = f.o.get("entity_emoji_map") or {}
        flows = {}
        for ent in sorted({w.entity for w in self.reg.watch}):
            dep, wd = self.state.flow_sums(ent, since, now)
            if dep + wd > 0: flows[ent] = (dep, wd)
        rows = sorted(flows.items(), key=lambda kv: -abs(kv[1][0] - kv[1][1])); maxabs = max([abs(v[0] - v[1]) for _, v in rows] or [0])
        vis.append("\n<b>Net exchange flow</b>\n🟥 into · 🟩 out of exchanges")
        det = []
        for ent, (dep, wd) in rows:
            em = (emo.get(ent) if f.on("entity_emoji") else "") or "•"
            vis.append(f"{em} {_html.escape(ent)}  {flow_bar(dep - wd, dep + wd, maxabs)}  <b>{fmt_signed_usd(dep - wd)}</b>")
            det.append(f"{em} {_html.escape(ent)}: dep ${fmt_num(dep)} · wd ${fmt_num(wd)}")
        if not rows: vis.append("No flows above the thresholds.")
        if f.on("unknown_flows"):
            unk = unlabeled_by_firm(self.state, sorted({w.entity for w in self.reg.watch}), since, now)
            if unk:
                vis.append("\n<b>Unlabeled wallets</b>\nsent to · received from (not in net)")
                for ent, (o, i) in sorted(unk.items(), key=lambda kv: -(kv[1][0] + kv[1][1])):
                    em = (emo.get(ent) if f.on("entity_emoji") else "") or "•"
                    vis.append(f"{em} {_html.escape(ent)}: <b>${fmt_num(o)}</b> · ${fmt_num(i)}")
                det.append(UNLABELED_NOTE)
        if wh_on:
            wl = whale_lines([a for a in alerts if a.kind == "bmove"])
            if wl:
                vis.append("\n<b>Exchange whale moves</b>\nnot in net · internal = not a trade"); vis.extend(wl)
                det.append(f"<i>{_html.escape(whales.NOTE_CHAT)}</i>")
        det.append("")
        det.append('<b>Price since each guess</b>\n📥 deposit = possible sell\n📤 withdrawal = possible buy')
        calls = self.calls(alerts, now)
        if not calls: det.append("No priced non-stablecoin flows.")
        for a, p0, p1 in calls:
            if p1:
                pct = (p1 / p0 - 1) * 100
                mv = "flat" if abs(pct) < 0.05 else f"{'▲' if pct > 0 else '▼'}{abs(pct):.1f}%"
                px = f"{fmt_price(p0)} → {fmt_price(p1)} {mv}"
            else: px = "price n/a"
            em = (emo.get(a.entity) if f.on("entity_emoji") else "") or ""
            hhmm = datetime.datetime.fromtimestamp(a.ts, CST).strftime("%H:%M")
            det.append(f'{"📥" if a.kind == "deposit" else "📤"} {em + " " if em else ""}{_html.escape(a.entity)} ${fmt_num(a.usd)} {_html.escape(a.symbol)}\n'
                       f'    {hhmm} CST · {_html.escape(px)} · <a href="{esc_attr(tx_link(a.chain, a.tx))}">tx</a>')
        det.append(f"<i>{_html.escape(NOTE)}</i>")
        body = "\n".join(vis); inner = "\n".join(det)
        html = body + ("\n<blockquote expandable>" + inner + "</blockquote>" if f.on("expandable") else "\n\n" + inner)
        from .cards import nav_buttons
        btns = [nav_buttons(f)] if (f.on("url_buttons") and nav_buttons(f)) else None
        return Message(html=html, plain=to_plain(html), alerts=[], kind="recap", silent=True, category="Digest", buttons=btns)

    # ------------------------------------------------------------------ schedule
    def maybe_send(self, now=None) -> bool:
        if not self.enabled(): return False
        now = now or time.time(); cst = datetime.datetime.fromtimestamp(now, CST); today = cst.date().isoformat()
        last = self.state.get("recap:last"); due = cst.hour >= int(self.c["hour_cst"])
        if last is None:                                           # first start: never post a stale recap
            self.state.set("recap:last", today if due else (cst.date() - datetime.timedelta(days=1)).isoformat()); return False
        if not due or last == today: return False
        if not daily_cap_ok(self.state, self.cfg): log.warning("daily cap reached: recap held for the next run"); return False
        ok, _ = deliver(self.sinks, self.build(now))
        if ok:
            self.state.set("recap:last", today); self.state.add_post_time("recap"); log.info("RECAP sent"); return True
        return False
