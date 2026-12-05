"""Card layout for alert messages (features.card_layout and friends; see docs/MESSAGE_FORMAT.md).

One card per alert group:
  🐋 <b>$5.56M BTC → Binance</b> · 🧊 Wintermute            headline: size badge, USD amount, token, direction, entity
  📥 <b>DEPOSIT</b> · Bitcoin · possible sell (guess)       tag line (DEPOSIT / WITHDRAWAL / TRANSFER / INTERNAL ...)
  🟥🟥🟥⬜⬜ 5.2× wallet median (7d) · 💤 first move in 10d   heat bar (only when the wallet has history)
  💵 BTC $91,240 (−0.8% 1h)                                 price at alert time
  <blockquote expandable> tx links, amounts, +N smaller moves, net flow, footer </blockquote>
and inline URL buttons (Tx / Chart / Wallet / Trade on OpenGrid) for the biggest move. Pure functions of the alerts + optional market data."""
from __future__ import annotations
import html as _html, math, re
from typing import Dict, List, Optional
from .models import Alert, Message

ADDR_URL = {"ethereum": "https://etherscan.io/address/{}", "base": "https://basescan.org/address/{}", "arbitrum": "https://arbiscan.io/address/{}",
            "bsc": "https://bscscan.com/address/{}", "solana": "https://solscan.io/account/{}", "bitcoin": "https://mempool.space/address/{}",
            "hyperliquid": "https://hypurrscan.io/address/{}"}
TAGS = {"deposit": "📥 DEPOSIT", "withdrawal": "📤 WITHDRAWAL", "out": "🔁 TRANSFER", "in": "🔁 TRANSFER", "bmove": "🟡 INTERNAL",
        "swap": "🟣 SWAP", "perp": "📐 PERPS"}
BTC_SYMS, ETH_SYMS = {"BTC", "WBTC", "CBBTC"}, {"ETH", "WETH", "STETH", "WSTETH"}
HEAT_CELLS = 5
VISIBLE_BADGES = ("matched", "anomaly")        # high-signal badges stay on the collapsed card; everything else goes into the expandable part

def e(s) -> str: return _html.escape(str(s), quote=False)
def esc_attr(u: str) -> str: return _html.escape(u, quote=True)

def to_plain(h: str) -> str:
    """HTML -> plain text for the stdout/webhook sinks: links keep their URL, tags are dropped."""
    h = h.replace("<blockquote expandable>", "▾ (tap to expand)\n")
    h = re.sub(r'<a href="([^"]+)">(.*?)</a>', lambda m: f"{m.group(2)} {_html.unescape(m.group(1))}", h)
    return _html.unescape(re.sub(r"<[^>]+>", "", h))

def size_badge(f, usd: float) -> str:
    c = f.o.get("card") or {}
    return "🐋" if usd >= c.get("whale_usd", 5_000_000) else "🐬" if usd >= c.get("dolphin_usd", 1_000_000) else "🐟"

def heat_cells(mult: float) -> int:
    """Display scale: one more cell per doubling of the move vs the wallet's own 7d median (1×→1, 2×→2, 4×→3, 8×→4, 16×+→5; below 1× → 0)."""
    if mult < 1: return 0
    return min(HEAT_CELLS, int(math.log2(mult)) + 1)
def heat_bar(mult: float) -> str:
    n = heat_cells(mult); return "🟥" * n + "⬜" * (HEAT_CELLS - n)

def wallet_url(a: Alert) -> Optional[str]:
    return ADDR_URL[a.chain].format(a.wallet) if a.wallet and a.chain in ADDR_URL else None

def category_of(f, a: Alert) -> str:
    sym = (a.symbol or "").upper()
    stables = {s.upper() for s in (f.o.get("stablecoins") or [])}
    if a.kind == "perp" or a.chain == "hyperliquid": return "Hyperliquid"
    if a.chain == "bitcoin" or sym in BTC_SYMS: return "BTC"
    if sym in ETH_SYMS: return "ETH"
    if sym in stables: return "Stables"
    return ""

class Group:
    """One or several alerts merged into one card (a burst: same entity, counterparty, direction, chain)."""
    def __init__(self, f, g: List[Alert]):
        from .models import Alert as A
        self.f, self.members = f, sorted(g, key=lambda a: a.ts)
        self.big = max(g, key=lambda a: a.usd); self.n = len(g)
        self.usd = sum(a.usd for a in g) if self.n > 1 else g[0].usd
        first = self.members[0]; self.first = first
        self.same_asset = len({(a.symbol, a.token) for a in g}) == 1 and bool(first.symbol)
        self.rep = g[0] if self.n == 1 else A(**{**first.to_dict(), "usd": self.usd})

    # ---- text pieces
    def headline(self) -> str:
        f, a, n = self.f, self.rep, self.n
        usd = "$" + _fmt(self.usd); sym = a.symbol or ""; x = f" ×{n}" if n > 1 else ""
        if a.parts: x = f" (sum of {len(a.parts)})"
        c = f.o.get("entity_emoji_map") or {}
        emo = (c.get(a.entity, "") if f.on("entity_emoji") else "")
        who = f" · {emo + ' ' if emo else ''}{e(a.entity)}"
        if a.kind in ("deposit", "out"): body, tail = f"{usd} {sym}{x} → {a.cp}", who
        elif a.kind in ("withdrawal", "in"): body, tail = f"{usd} {sym}{x} ← {a.cp}", who
        elif a.kind == "swap":
            verb = {"buy": f"BOUGHT {sym}", "sell": f"SOLD {sym}"}.get(a.side, "swapped")
            body, tail = f"{usd} {verb} on {a.cp}", who
        elif a.kind == "perp": body, tail = f"{usd} Hyperliquid position change ({a.extra or '1h'})", who
        elif a.kind == "bmove": body, tail = f"{usd} {sym or 'BTC'}{x} · {a.entity}", ""
        else: body, tail = f"{usd} {sym}{x} · {a.entity}", ""
        return f"{size_badge(f, self.usd)} <b>{e(body)}</b>{tail}"

    def tag(self) -> str:
        from .formatter import CHAIN_NAME
        a, f = self.rep, self.f
        t = TAGS.get(a.kind, "🟡 MOVE")
        if a.kind == "bmove" and "inflow" in (a.extra or ""): t = "📥 DEPOSIT"
        word = t.split(" ", 1)
        s = f"{word[0]} <b>{word[1]}</b> · {e(CHAIN_NAME.get(a.chain, a.chain))}"
        matched = (a.side or "").startswith("likely_")
        if a.kind == "deposit" and not matched: s += " · possible sell (guess)"
        elif a.kind == "withdrawal" and not matched: s += " · possible buy (guess)"
        elif a.kind == "swap": s += " · on-chain swap (definite)"
        elif a.kind == "bmove" and a.extra: s += f" · {e(a.extra)}"
        if f.on("hashtags"):
            s += " #" + ("Binance" if a.kind == "bmove" else "".join(ch for ch in a.entity.title() if ch.isalnum()))
        return s

    def heat_line(self) -> Optional[str]:
        f, big = self.f, self.big; parts = []
        if f.on("heat_bar") and big.size_mult > 0:
            m = big.size_mult; ms = f"{m:.0f}×" if m >= 10 else f"{m:.1f}×"
            parts.append(f"{heat_bar(m)} {ms} wallet median (7d)")
        if f.on("dormancy_context") and self.first.dormant_days:
            parts.append(f"💤 first move in {int(self.first.dormant_days)}d")
        return " · ".join(parts) or None

    def visible_badges(self) -> List[str]:
        return [e(b.split(":", 1)[1]) for a in self.members for b in a.badges or [] if b.split(":", 1)[0] in VISIBLE_BADGES]

    def hidden_badges(self) -> List[str]:
        out = []
        for a in self.members:
            for b in a.badges or []:
                k = b.split(":", 1)[0]
                if k in VISIBLE_BADGES or (k == "base" and self.f.o.get("show_base_rate_badge") is False): continue
                out.append(e(b.split(":", 1)[1]))
        return out

    def links(self) -> str:
        from .formatter import tx_link, sup
        f, a = self.f, self.rep
        if a.parts:
            maxn = int(f.o.get("agg_max_links", 6)); shown = a.parts[-maxn:]
            more = f" +{len(a.parts) - len(shown)} more" if len(a.parts) > len(shown) else ""
            return " ".join(f'<a href="{esc_attr(tx_link(p["chain"], p["tx"]))}">tx{sup(i)}</a>' for i, p in enumerate(shown, 1)) + more
        if self.n == 1:
            return f'<a href="{esc_attr(tx_link(a.chain, a.tx))}">{"acct" if a.kind == "perp" else "tx"}</a>'
        maxn = int(f.o.get("max_tx_links", 10)); shown = self.members[:maxn]
        more = f" +{self.n - maxn} more" if self.n > maxn else ""
        return " ".join(f'<a href="{esc_attr(tx_link(m.chain, m.tx))}">tx{sup(i)}</a>' for i, m in enumerate(shown, 1)) + more

    def detail(self, num: Optional[int] = None) -> str:
        """The expandable-part line(s) of this card: amounts, links, quiet badges."""
        from .formatter import CHAIN_NAME, fmt_num
        f, a = self.f, self.rep
        c = f.o.get("entity_emoji_map") or {}
        emo = (c.get(a.entity, "") if f.on("entity_emoji") else "")
        if a.kind == "perp": amt = e(a.amt)
        elif self.n > 1:
            amt_sum = f", {fmt_num(sum(m.amount for m in self.members))} {self.first.symbol}" if self.same_asset and all(m.amount for m in self.members) else ""
            amt = e(f"{self.n} transfers{amt_sum}, ${fmt_num(self.usd)} total (largest ${fmt_num(self.big.usd)})")
        else: amt = e(f"{a.amt} (${fmt_num(a.usd)})")
        bits = [amt, e(CHAIN_NAME.get(a.chain, a.chain)), self.links()]
        ch = f.chart_url(self.first) if self.same_asset else None
        if ch: bits.append(f'<a href="{esc_attr(ch)}">📈</a>')
        w = wallet_url(a)
        if w: bits.append(f'<a href="{esc_attr(w)}">👛</a>')
        pre = (f"{num}. " if num else "") + (f"{emo} " if emo else "") + (e(a.entity) + " · " if a.kind != "bmove" else "")
        s = pre + " · ".join(bits)
        if a.parts: s += " · sum of smaller transfers"
        hb = self.hidden_badges()
        return s + "".join("\n   " + b for b in hb)

    def price_line(self, market: Optional[Dict[str, dict]], shown: set) -> Optional[str]:
        from .formatter import fmt_price
        from .marketdata import base_symbol
        f = self.f
        if not f.on("price_line") or not self.same_asset or self.rep.kind == "perp": return None
        sym = base_symbol(self.rep.symbol)
        stables = {s.upper() for s in (f.o.get("stablecoins") or [])}
        if sym in stables or sym in shown: return None
        ctx = (market or {}).get(sym)
        if ctx:
            p = ctx["price"]; pc = ctx.get("pct1h")
        else:                                           # fallback: the price implied by the alert itself (no 1h change available)
            if not (self.rep.amount and self.rep.amount > 0 and not self.rep.parts and self.n == 1): return None
            p = self.rep.usd / self.rep.amount; pc = None
        shown.add(sym)
        ch = "" if pc is None else f" ({'+' if pc >= 0.05 else '−' if pc <= -0.05 else ''}{abs(pc):.1f}% 1h)"
        return f"💵 {e(self.rep.symbol if sym == self.rep.symbol.upper() else sym)} {fmt_price(p)}{ch}"

def _fmt(x):
    from .formatter import fmt_num
    return fmt_num(x)

def buttons_for(f, big: Alert) -> Optional[List[List[dict]]]:
    from .formatter import tx_link
    if not f.on("url_buttons"): return None
    row = [{"text": "🔎 Tx", "url": tx_link(big.chain, big.tx)}]
    ch = f.chart_url(big)
    if ch: row.append({"text": "📈 Chart", "url": ch})
    w = wallet_url(big)
    if w: row.append({"text": "👛 Wallet", "url": w})
    url = (f.o.get("card") or {}).get("opengrid_url", "https://opengrid.us")
    return [row, [{"text": "⚡ Trade on OpenGrid", "url": url}]]

def card_message(f, alerts: List[Alert], netflows=None, market: Optional[Dict[str, dict]] = None) -> Message:
    """Build the redesigned message. Falls back to fewer cards until the HTML fits Telegram's 4096 limit."""
    from .formatter import GUESS_FOOTER, fmt_num
    groups = [Group(f, g) for g in f.groups(alerts)]
    if f.on("sort_by_usd"): groups.sort(key=lambda g: -g.usd)
    top_n = max(1, int((f.o.get("card") or {}).get("top_n", 5)))
    while True:
        html = _build(f, alerts, groups, netflows, market, top_n)
        if len(html) <= 3900 or top_n == 1: break
        top_n -= 1
    top = groups[0]
    msg = Message(html=html, plain=to_plain(html), alerts=alerts, buttons=buttons_for(f, top.big), category=category_of(f, top.big))
    stables = {x.upper() for x in (f.o.get("stablecoins") or [])}
    if (f.on("mini_chart") and (top.rep.symbol or "").upper() not in stables and top.usd >= (f.o.get("card") or {}).get("whale_usd", 5_000_000) and top.same_asset
            and top.rep.kind in ("deposit", "withdrawal", "out", "in", "swap")):
        a = top.rep
        msg.chart_req = {"symbol": a.symbol, "ts": top.big.ts, "label": f"{a.entity} {a.kind} {('→' if a.kind in ('deposit', 'out') else '←')} {a.cp} · ${fmt_num(top.usd)}"}
    return msg

def _build(f, alerts, groups: List[Group], netflows, market, top_n) -> str:
    from .formatter import GUESS_FOOTER, fmt_num, tx_link, sup
    shown, folded = groups[:top_n], groups[top_n:]
    seen_price: set = set(); blocks: List[str] = []
    for g in shown:
        lines = [g.headline(), g.tag()]
        for ln in (g.heat_line(), g.price_line(market, seen_price)):
            if ln: lines.append(ln)
        lines += g.visible_badges()
        blocks.append("\n".join(lines))
    head = "" if len(alerts) == 1 else f"<b>Market maker moves ({len(alerts)})</b>\n"
    # ---- details (expandable): per-card amounts + links, the folded tail, net flows, footer
    det: List[str] = []
    multi = len(shown) > 1
    for i, g in enumerate(shown, 1):
        det.append(g.detail(i if multi else None))
    if folded:
        fa = [a for g in folded for a in g.members]; big = max(fa, key=lambda a: a.usd)
        links = " ".join(f'<a href="{esc_attr(tx_link(a.chain, a.tx))}">tx{sup(i)}</a>' for i, a in enumerate(sorted(fa, key=lambda a: -a.usd)[:8], 1))
        det.append(f"➕ <b>+{len(fa)} smaller moves</b> · ${fmt_num(sum(a.usd for a in fa))} total · largest ${fmt_num(big.usd)} · {links}")
    if netflows:
        seen = set()
        for a in alerts:
            if a.entity in seen or a.kind == "bmove" or a.entity not in netflows: continue
            seen.add(a.entity); dep, wd = netflows[a.entity]
            ln = f.net_flow_line(a.entity, dep, wd, True)
            if ln: det.append(ln)
    if any(a.kind in ("deposit", "withdrawal") for a in alerts): det.append(GUESS_FOOTER)
    body = "\n\n".join(blocks)
    if not det: return head + body
    inner = "\n".join(det)
    if f.on("expandable"): return head + body + "\n<blockquote expandable>" + inner + "</blockquote>"
    return head + body + "\n\n" + inner
