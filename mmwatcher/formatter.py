"""Message templates. Pure functions: Alert(s) -> text. With every option off the output is identical to the v1 watcher.

Options (dict `opts`; unknown/missing = off): entity_emoji, hashtags, group_bursts, chart_links, size_context, dormancy_context,
net_flow_line, plus entity_emoji_map, stablecoins, max_tx_links, size_min_multiple_to_show, fire_multiple, net_flow_window_min."""
from __future__ import annotations
import datetime, html as _html
from typing import Dict, List, Optional, Tuple
from .classify import bmove_exchange, moves_title
from .models import Alert, Message

CHAIN_NAME = {"ethereum": "Ethereum", "solana": "Solana", "bitcoin": "Bitcoin", "base": "Base", "arbitrum": "Arbitrum", "bsc": "BNB Chain", "hyperliquid": "Hyperliquid"}
TX_URL = {"ethereum": "https://etherscan.io/tx/{}", "base": "https://basescan.org/tx/{}", "arbitrum": "https://arbiscan.io/tx/{}",
          "bsc": "https://bscscan.com/tx/{}", "solana": "https://solscan.io/tx/{}", "bitcoin": "https://mempool.space/tx/{}",
          "hyperliquid": "https://hypurrscan.io/address/{}"}
MAJOR_CHART = {"BTC": "https://www.tradingview.com/symbols/BTCUSD/", "ETH": "https://www.tradingview.com/symbols/ETHUSD/",
               "SOL": "https://www.tradingview.com/symbols/SOLUSD/", "BNB": "https://www.tradingview.com/symbols/BNBUSD/"}
DEX_SLUG = {"ethereum": "ethereum", "solana": "solana", "base": "base", "arbitrum": "arbitrum", "bsc": "bsc"}
DEFAULT_STABLES = {"USDC", "USDT", "DAI", "USDS", "FDUSD", "PYUSD", "RLUSD", "USD1", "USDE", "TUSD", "BUSD", "GUSD", "USDP", "LUSD", "FRAX", "USDD", "CRVUSD", "EURC"}
GUESS_FOOTER = "<i>Direction labels are guesses from on-chain flow, not confirmed trades.</i>"
SUP = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
GROUPABLE = ("deposit", "withdrawal", "out", "in")

def fmt_num(x: float) -> str:
    ax = abs(x)
    for lim, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if ax >= lim:
            return f"{x / lim:.2f}".rstrip("0").rstrip(".") + suf
    if ax >= 100: return f"{x:,.0f}"
    if ax >= 1: return f"{x:,.2f}".rstrip("0").rstrip(".")
    return f"{x:.4g}"
def fmt_usd(x: float) -> str: return "$" + fmt_num(x)
def fmt_price(p: float) -> str:
    if p >= 1000: return f"${p:,.0f}"
    if p >= 1: return f"${p:,.2f}"
    if p >= 0.01: return f"${p:.4g}"
    return "$" + (f"{p:.8f}".rstrip("0") if p >= 1e-8 else f"{p:.2e}")       # tiny prices: 0.000003 instead of 3e-06
def fmt_signed_usd(x: float) -> str: return ("+" if x >= 0 else "−") + "$" + fmt_num(abs(x))
def short(a: str) -> str: return a if len(a) <= 14 else a[:6] + "…" + a[-4:]
def tx_link(chain: str, h: str) -> str: return TX_URL[chain].format(h)
def sup(n: int) -> str: return str(n).translate(SUP)
def cst(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, datetime.timezone(datetime.timedelta(hours=-6))).strftime("%Y-%m-%d %H:%M CST")

class Formatter:
    def __init__(self, opts=None):
        self.o = opts if opts is not None else {}
    def on(self, k) -> bool: return bool(self.o.get(k))

    # ---------------------------------------------------------------- small pieces
    def _emoji(self, entity: str) -> str:
        return (self.o.get("entity_emoji_map") or {}).get(entity, "") if self.on("entity_emoji") else ""
    def _tag(self, a: Alert) -> str:
        e = self._emoji(a.entity); return e + " " if e else ""
    def _hash(self, a: Alert) -> str:
        if not self.on("hashtags"): return ""
        name = bmove_exchange(a.entity, a.cp) if a.kind == "bmove" else "".join(ch for ch in a.entity.title() if ch.isalnum())
        return " #" + name

    def chart_url(self, a: Alert) -> Optional[str]:
        """Short-labelled chart: TradingView for majors, DexScreener for tokens; none for stablecoins."""
        if not self.on("chart_links") or not a.symbol or a.kind == "perp": return None
        stables = {s.upper() for s in (self.o.get("stablecoins") or DEFAULT_STABLES)}
        if a.symbol.upper() in stables: return None
        if a.token:
            slug = DEX_SLUG.get(a.chain)
            return f"https://dexscreener.com/{slug}/{a.token}" if slug else None
        return MAJOR_CHART.get(a.symbol.upper())

    def _context(self, a: Alert) -> str:
        out = ""
        if self.on("size_context") and a.size_mult and a.size_mult >= self.o.get("size_min_multiple_to_show", 1.0):
            m = a.size_mult; ms = f"{m:.0f}×" if m >= 10 else f"{m:.1f}×"
            out += f" · {'🔥 ' if m >= self.o.get('fire_multiple', 10) else ''}{ms} median (7d)"
        if self.on("dormancy_context") and a.dormant_days:
            out += f" · 💤 first move in {int(a.dormant_days)}d"
        for b in a.badges or []:                    # matched flow / anomaly / base rate (each feature-flagged where it is computed)
            if b.startswith("base:") and self.o.get("show_base_rate_badge") is False: continue     # historical hit-rate lines are off by default
            out += " · " + b.split(":", 1)[1]
        return out

    def _core(self, a: Alert) -> str:
        c = CHAIN_NAME[a.chain]
        matched = (a.side or "").startswith("likely_")           # the matched-flow badge carries the (better) label instead of the guess
        if a.kind == "deposit":
            return f"🟠 {self._tag(a)}{a.entity} → {a.cp}: {a.amt} (${fmt_num(a.usd)}) on {c} · deposit" + ("" if matched else ", possible sell (guess)")
        if a.kind == "withdrawal":
            return f"🟢 {a.cp} → {self._tag(a)}{a.entity}: {a.amt} (${fmt_num(a.usd)}) on {c} · withdrawal" + ("" if matched else ", possible buy (guess)")
        unk = " to unknown wallet, possible client/OTC" if self.on("unknown_flows") and a.cp_kind == "unknown" else ""
        if a.kind == "out":
            return f"🔷 {self._tag(a)}{a.entity} → {a.cp}: {a.amt} (${fmt_num(a.usd)}) on {c} · large transfer" + (unk or "")
        if a.kind == "in":
            return f"🔷 {a.cp} → {self._tag(a)}{a.entity}: {a.amt} (${fmt_num(a.usd)}) on {c} · large transfer" + (unk.replace(" to ", " from ", 1) if unk else "")
        if a.kind == "swap":
            verb = {"buy": f"BOUGHT {a.symbol}", "sell": f"SOLD {a.symbol}"}.get(a.side, "swapped")
            ev = " (Swap event)" if a.extra else ""
            return f"🟣 {self._tag(a)}{a.entity} {verb} on {a.cp}{ev}: {a.amt} (${fmt_num(a.usd)}) on {c} · on-chain swap (definite)"
        if a.kind == "perp":
            return f"📐 {self._tag(a)}{a.entity} Hyperliquid perps, {a.extra or '1h'} change: {a.amt} · attributed account ({a.cp})"
        return f"🟡 {a.entity}: {a.amt} (${fmt_num(a.usd)}) on {c}" + (f" · {a.extra}" if a.extra else "")

    def text(self, a: Alert) -> str:
        return self._core(a) + self._context(a) + self._hash(a)

    # ---------------------------------------------------------------- one alert -> one line
    def line(self, a: Alert, html: bool = True) -> str:
        if a.parts: return self.agg_line(a, html)
        link, chart = tx_link(a.chain, a.tx), self.chart_url(a)
        lab = "acct" if a.kind == "perp" else "tx"
        if html:
            return _html.escape(self.text(a)) + (f' <a href="{chart}">📈</a>' if chart else "") + f' <a href="{link}">{lab}</a>'
        return self.text(a) + (f" 📈 {chart}" if chart else "") + " " + link

    def agg_line(self, a: Alert, html: bool = True) -> str:
        """Aggregate-threshold alert: one line, count + total + links to the member transfers."""
        text = self._core(a) + " · sum of smaller transfers" + self._context(a) + self._hash(a)
        chart = self.chart_url(a)
        maxn = int(self.o.get("agg_max_links", 6)); shown = a.parts[-maxn:]
        more = f" +{len(a.parts) - len(shown)} more" if len(a.parts) > len(shown) else ""
        if html:
            links = " ".join(f'<a href="{tx_link(p["chain"], p["tx"])}">tx{sup(i)}</a>' for i, p in enumerate(shown, 1))
            return _html.escape(text) + (f' <a href="{chart}">📈</a>' if chart else "") + " " + links + more
        links = " ".join(f"tx{sup(i)} {tx_link(p['chain'], p['tx'])}" for i, p in enumerate(shown, 1))
        return text + (f" 📈 {chart}" if chart else "") + " " + links + more

    # ---------------------------------------------------------------- burst grouping
    def groups(self, alerts: List[Alert]) -> List[List[Alert]]:
        if not self.on("group_bursts"): return [[a] for a in alerts]
        out: List[List[Alert]] = []; index: Dict[tuple, int] = {}
        for a in alerts:
            if a.kind not in GROUPABLE or a.parts or any(b.startswith(("matched:", "anomaly:")) for b in a.badges or []): out.append([a]); continue
            k = (a.entity, a.cp, a.kind, a.chain)
            if k in index: out[index[k]].append(a)
            else: index[k] = len(out); out.append([a])
        return out

    def group_line(self, g: List[Alert], html: bool = True) -> str:
        if len(g) == 1: return self.line(g[0], html)
        g = sorted(g, key=lambda a: a.ts); first = g[0]; big = max(g, key=lambda a: a.usd)
        total = sum(a.usd for a in g); c = CHAIN_NAME[first.chain]
        same_asset = len({(a.symbol, a.token) for a in g}) == 1 and first.symbol
        amt = f", {fmt_num(sum(a.amount for a in g))} {first.symbol}" if same_asset and all(a.amount for a in g) else ""
        head = f"{len(g)} transfers{amt}, ${fmt_num(total)} total (largest ${fmt_num(big.usd)})"
        probe = Alert(**{**first.to_dict(), "amt": head, "usd": total})
        core = self._core(probe).replace(f"{head} (${fmt_num(total)})", head)
        ctx = self._context(Alert(**{**big.to_dict(), "dormant_days": first.dormant_days}))   # size of the largest member, dormancy of the earliest
        text = core + ctx + self._hash(first)
        chart = self.chart_url(first) if same_asset else None
        maxn = int(self.o.get("max_tx_links", 10)); shown = g[:maxn]
        if html:
            links = " ".join(f'<a href="{tx_link(a.chain, a.tx)}">tx{sup(i)}</a>' for i, a in enumerate(shown, 1))
            more = f" +{len(g) - maxn} more" if len(g) > maxn else ""
            return _html.escape(text) + (f' <a href="{chart}">📈</a>' if chart else "") + " " + links + more
        links = " ".join(f"tx{sup(i)} {tx_link(a.chain, a.tx)}" for i, a in enumerate(shown, 1))
        more = f" +{len(g) - maxn} more" if len(g) > maxn else ""
        return text + (f" 📈 {chart}" if chart else "") + " " + links + more

    # ---------------------------------------------------------------- net flow line
    def net_flow_line(self, entity: str, dep: float, wd: float, html: bool = True) -> Optional[str]:
        if not self.on("net_flow_line") or dep + wd <= 0: return None
        net = dep - wd; gross = dep + wd
        win = int(self.o.get("net_flow_window_min", 60)); lab = f"{win // 60}h" if win % 60 == 0 else f"{win}m"
        if abs(net) < 0.05 * gross: view = "roughly balanced"
        elif net < 0: view = "coins leaving exchanges (guess: accumulating)"
        else: view = "coins entering exchanges (guess: selling pressure)"
        s = f"{self._emoji(entity) or '📊'} {entity} · {lab} net exchange flow: {fmt_signed_usd(net)} (deposits ${fmt_num(dep)} · withdrawals ${fmt_num(wd)}) · {view}"
        return _html.escape(s) if html else s

    # ---------------------------------------------------------------- whole message
    def message(self, alerts: List[Alert], netflows: Optional[Dict[str, Tuple[float, float]]] = None, market: Optional[Dict[str, dict]] = None) -> Message:
        if self.on("card_layout"):
            from .cards import card_message
            return card_message(self, alerts, netflows, market)
        gs = self.groups(alerts)
        head = "" if len(alerts) == 1 else f"<b>{moves_title(alerts)} ({len(alerts)})</b>\n"
        lines_h = [self.group_line(g, True) for g in gs]; lines_p = [self.group_line(g, False) for g in gs]
        nf_h, nf_p = [], []
        if netflows:
            seen = set()
            for a in alerts:
                if a.entity in seen or a.kind == "bmove" or a.entity not in netflows: continue
                seen.add(a.entity); dep, wd = netflows[a.entity]
                h = self.net_flow_line(a.entity, dep, wd, True)
                if h: nf_h.append(h); nf_p.append(self.net_flow_line(a.entity, dep, wd, False))
        foot = ("\n" + GUESS_FOOTER) if any(a.kind in ("deposit", "withdrawal") for a in alerts) else ""
        html = head + "\n".join(lines_h + nf_h) + foot
        plain = (f"{moves_title(alerts)} ({len(alerts)})\n" if len(alerts) > 1 else "") + "\n".join(lines_p + nf_p)
        from .cards import category_of
        return Message(html=html, plain=plain, alerts=alerts, category=category_of(self, max(alerts, key=lambda a: a.usd)))

    # ---------------------------------------------------------------- follow-up reply + daily digest templates
    def followup(self, entries: List[dict], delay_min: int, reply_to: Optional[int]) -> Message:
        """entries: [{'alerts': [Alert,...], 'p0': float, 'p1': float}] - one entry per asset moved in the original message."""
        lab = f"{delay_min // 60}h" if delay_min % 60 == 0 else f"{delay_min}m"
        lh, lp, alerts = [], [], []
        for e in entries:
            al = e["alerts"]; a = al[0]; alerts += al; pct = e["p1"] / e["p0"] - 1
            move = "flat" if abs(pct) < 0.0005 else f"{'▲' if pct > 0 else '▼'}{abs(pct) * 100:.1f}%"
            what = f"{a.entity}'s {a.amt} " + (f"deposit to {a.cp}" if a.kind == "deposit" else f"withdrawal from {a.cp}")
            more = f" (+{len(al) - 1} more)" if len(al) > 1 else ""
            sym = a.symbol or "price"
            base = f"↩️ {lab} later · {sym} {fmt_price(e['p0'])} → {fmt_price(e['p1'])} ({move}) since {self._emoji(a.entity) + ' ' if self._emoji(a.entity) else ''}{what}{more}"
            lh.append(_html.escape(base) + f' <a href="{tx_link(a.chain, a.tx)}">tx</a>'); lp.append(base + " " + tx_link(a.chain, a.tx))
            fl = e.get("flow")
            if fl:
                d = fl["share"] - fl["base"]
                tilt = ("more aggressive selling than the prior 24h" if d <= -0.03 else "more aggressive buying than the prior 24h" if d >= 0.03
                        else "no clear tilt vs the prior 24h")
                t = (f"   Binance {fl['pair']} (whole market, not this wallet): taker-buy share {fl['share'] * 100:.0f}% since the move "
                     f"vs {fl['base'] * 100:.0f}% prior 24h → {tilt}")
                lh.append(_html.escape(t)); lp.append(t)
        foot = "Price move ≠ proof the flow was a trade."
        return Message(html="\n".join(lh) + f"\n<i>{foot}</i>", plain="\n".join(lp) + "\n" + foot, alerts=alerts, reply_to=reply_to, kind="followup", silent=True)

    def digest(self, st: dict) -> Message:
        """st: label, total, entities[{entity,dep,wd,n}], largest[Alert], bmoves[Alert], quiet[names], more_entities"""
        h = [f"<b>📊 MM digest · {_html.escape(st['label'])}</b>"]; p = [f"📊 MM digest · {st['label']}"]
        if st["total"] == 0:
            msg = "No market-maker moves above the thresholds in the last 24h."
            h.append(msg); p.append(msg)
        for e in st["entities"]:
            net = e["dep"] - e["wd"]
            s = f"{self._emoji(e['entity']) or '•'} {e['entity']}: deposits ${fmt_num(e['dep'])} · withdrawals ${fmt_num(e['wd'])} · net {fmt_signed_usd(net)} ({e['n']} moves)"
            if e.get("net7") is not None: s += f" · 7d net {fmt_signed_usd(e['net7'])}"
            if e.get("swaps"): s += f" · {e['swaps']} DEX swaps"
            if e.get("small"): s += f" · {e['small']} small flows (digest-only)"
            if e.get("holdings"): s += f" · holdings ${fmt_num(e['holdings'])}"
            h.append(_html.escape(s)); p.append(s)
        if st.get("holdings_note"): h.append(f"<i>{_html.escape(st['holdings_note'])}</i>"); p.append(st["holdings_note"])
        if st.get("more_entities"): h.append(f"+{st['more_entities']} more entities"); p.append(f"+{st['more_entities']} more entities")
        if st["bmoves"]:
            big = max(st["bmoves"], key=lambda a: a.usd)
            s = f"🟡 Binance BTC wallet moves: {len(st['bmoves'])} (largest ${fmt_num(big.usd)})"
            h.append(_html.escape(s) + f' <a href="{tx_link(big.chain, big.tx)}">tx</a>'); p.append(s + " " + tx_link(big.chain, big.tx))
        if st["largest"]:
            h.append("<b>Largest:</b>"); p.append("Largest:")
            for a in st["largest"]:
                h.append(self.line(a, True)); p.append(self.line(a, False))
        if st["quiet"]:
            s = "Quiet (no alerts): " + ", ".join(st["quiet"]); h.append(_html.escape(s)); p.append(s)
        return Message(html="\n".join(h), plain="\n".join(p), alerts=[], kind="digest", silent=True, category="Digest")

    def weekly(self, st: dict, png: Optional[bytes]) -> Message:
        """st: label, rows[{entity, net7, dep7, wd7, hold, hold_chg}], largest[Alert], swaps, note. Caption <= 1024 chars (sendPhoto)."""
        p = [f"🗓 MM weekly · {st['label']}"]
        for r in st["rows"]:
            s = f"{self._emoji(r['entity']) or '•'} {r['entity']}: net {fmt_signed_usd(r['net7'])}"
            if r.get("hold"): s += f" · holdings ${fmt_num(r['hold'])}" + (f" ({fmt_signed_usd(r['hold_chg'])} w/w)" if r.get("hold_chg") is not None else "")
            p.append(s)
        if st.get("largest"):
            a = st["largest"][0]; p.append(f"Largest: {a.entity} {a.kind} {a.amt} (${fmt_num(a.usd)})")
        if st.get("swaps"): p.append(f"DEX swaps alerted: {st['swaps']}")
        p.append(st["note"])
        plain = "\n".join(p)
        while len(plain) > 1000 and len(p) > 3: p.pop(-3); plain = "\n".join(p)
        html = _html.escape(plain).replace(p[0], f"<b>{_html.escape(p[0])}</b>", 1)
        return Message(html=html, plain=plain, alerts=[], kind="weekly", photo=png, category="Digest")
