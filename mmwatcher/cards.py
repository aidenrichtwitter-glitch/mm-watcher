"""Card layout for alert messages (features.card_layout and friends; see docs/MESSAGE_FORMAT.md).

Mobile first: every line is short (~35 characters on a phone, nothing wraps past 2 lines), one blank line between cards.

  🐋 <b>$5.56M BTC deposit</b>              line 1: size badge, bold USD amount, token, direction
  🧊 Wintermute → Binance                  line 2: entity and counterparty
  📥 Bitcoin · BTC $91,240 (−0.8% 1h)      line 3: tag icon, chain, price at alert time
  possible sell · 🟥🟥🟥⬜⬜ 5.2×           optional: label guess + heat bar (only when the wallet has history)
  <blockquote expandable> amounts + tx/chart/wallet links, +N smaller moves, 1h net flow per firm </blockquote>
  <i>one disclaimer</i>
  #Wintermute #Binance                      hashtags: one final line
and inline URL buttons (Tx / Chart / Wallet / Trade on OpenGrid) for the biggest move.
Telegram HTML subset only: b, i, a, blockquote expandable."""
from __future__ import annotations
import html as _html, math, re
from typing import Dict, List, Optional
from .classify import bmove_class, bmove_exchange, moves_title
from .models import Alert, Message

ADDR_URL = {"ethereum": "https://etherscan.io/address/{}", "base": "https://basescan.org/address/{}", "arbitrum": "https://arbiscan.io/address/{}",
            "bsc": "https://bscscan.com/address/{}", "solana": "https://solscan.io/account/{}", "bitcoin": "https://mempool.space/address/{}",
            "hyperliquid": "https://hypurrscan.io/address/{}"}
TAG_ICON = {"deposit": "📥", "withdrawal": "📤", "out": "🔁", "in": "🔁", "bmove": "🟡", "swap": "🟣", "perp": "📐"}
WORD = {"deposit": "deposit", "withdrawal": "withdrawal", "out": "transfer", "in": "transfer", "bmove": "internal move", "perp": "perp change"}
INTERNAL_TXT = "internal reshuffle (not a trade)"
EXTERNAL_TXT = "apparent external · not necessarily a sale"
BTC_SYMS, ETH_SYMS = {"BTC", "WBTC", "CBBTC"}, {"ETH", "WETH", "STETH", "WSTETH"}
HEAT_CELLS = 5
NB = "\u00a0"                                   # no-break space: keeps "BTC $91,240" and "(−0.8% 1h)" from splitting across lines
VISIBLE_BADGES = ("matched", "anomaly")        # high-signal badges stay on the collapsed card (short part only); the rest goes into the expandable part
UNKNOWN_NOTE = "<i>Unlabeled wallet: not matched to an\nexchange or a tracked firm. Client/OTC\nis a possibility, not confirmed.</i>"
DISCLAIMER = "<i>Direction labels are guesses from\non-chain flow, not confirmed trades.</i>"

def e(s) -> str: return _html.escape(str(s), quote=False)
def esc_attr(u: str) -> str: return _html.escape(u, quote=True)

def to_plain(h: str) -> str:
    """HTML -> plain text for the stdout/webhook sinks: links keep their URL, tags are dropped."""
    h = h.replace("<blockquote expandable>", "▾ (tap to expand)\n")
    h = re.sub(r'<a href="([^"]+)">(.*?)</a>', lambda m: f"{m.group(2)} {_html.unescape(m.group(1))}", h)
    return _html.unescape(re.sub(r"<[^>]+>", "", h)).replace(NB, " ")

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

def _fmt(x):
    from .formatter import fmt_num
    return fmt_num(x)

def short_flow_line(f, entity: str, dep: float, wd: float, window_min: int = 60) -> Optional[str]:
    """One short line per firm for the expandable part: '🧊 Wintermute 1h: −$9.73M net (leaving exchanges)'."""
    from .formatter import fmt_signed_usd
    if not f.on("net_flow_line") or dep + wd <= 0: return None
    net = dep - wd; gross = dep + wd
    lab = f"{window_min // 60}h" if window_min % 60 == 0 else f"{window_min}m"
    view = "balanced" if abs(net) < 0.05 * gross else "leaving exchanges" if net < 0 else "entering exchanges"
    emo = (f.o.get("entity_emoji_map") or {}).get(entity, "") if f.on("entity_emoji") else ""
    return f"{emo or '📊'} {e(entity)} {lab}: {fmt_signed_usd(net)} net ({view})"

class Group:
    """One or several alerts merged into one card (a burst: same entity, counterparty, direction, chain)."""
    def __init__(self, f, g: List[Alert]):
        self.f, self.members = f, sorted(g, key=lambda a: a.ts)
        self.big = max(g, key=lambda a: a.usd); self.n = len(g)
        self.usd = sum(a.usd for a in g) if self.n > 1 else g[0].usd
        first = self.members[0]; self.first = first
        self.same_asset = len({(a.symbol, a.token) for a in g}) == 1 and bool(first.symbol)
        self.rep = g[0] if self.n == 1 else Alert(**{**first.to_dict(), "usd": self.usd})

    @property
    def unknown(self) -> bool:
        """Transfer to/from an unlabeled wallet (own category: never mixed into exchange flows)."""
        return self.f.on("unknown_flows") and self.rep.kind in ("out", "in") and self.rep.cp_kind == "unknown"

    def emoji(self) -> str:
        return (self.f.o.get("entity_emoji_map") or {}).get(self.rep.entity, "") if self.f.on("entity_emoji") else ""

    # ---- the three lines of a card
    def headline(self) -> str:
        """Line 1: badge, bold USD amount, token, direction."""
        f, a, n = self.f, self.rep, self.n
        usd = "$" + _fmt(self.usd); sym = a.symbol or ""; x = f" ×{n}" if n > 1 else ""
        if a.parts: x = f" (sum of {len(a.parts)})"
        if a.kind == "swap": word = {"buy": "bought", "sell": "sold"}.get(a.side, "swap")
        elif a.kind == "bmove": word = {"internal": "internal move", "inflow": "inflow", "external": "outflow"}[bmove_class(a.entity, a.cp_kind, a.extra)]
        else: word = WORD.get(a.kind, "move")
        if a.kind == "perp": body = f"{usd} Hyperliquid {word}"
        else: body = f"{usd}{NB}{sym or 'BTC'}{x} {word}"
        loud = "🚨" if a.kind == "bmove" and f.on("exchange_whales") and self.usd >= f.o.get("exchange_whale_loud_usd", 1e9) else ""
        return f"{loud}{size_badge(f, self.usd)} <b>{e(body)}</b>"

    def who(self) -> str:
        """Line 2: entity and counterparty."""
        a = self.rep; emo = self.emoji(); me = (emo + " " if emo else "") + e(a.entity)
        if a.kind == "bmove": return e(a.entity)                         # the 'entity' of a Binance wallet move already names both ends
        if a.kind in ("deposit", "out"): return f"{me} → {e(a.cp)}"
        if a.kind in ("withdrawal", "in"): return f"{me} ← {e(a.cp)}"
        if a.kind == "swap": return f"{me} · via {e(a.cp)}"
        if a.kind == "perp": return f"{me} · {e(a.extra or '1h')} change"
        return f"{me} · {e(a.cp)}" if a.cp else me

    def chain_price(self, market: Optional[Dict[str, dict]], shown: set) -> str:
        """Line 3: tag icon, chain, price at alert time."""
        from .formatter import CHAIN_NAME
        a = self.rep; bits = [f"{TAG_ICON.get(a.kind, '🟡')} {e(CHAIN_NAME.get(a.chain, a.chain))}"]
        px = self.price(market, shown)
        if px: bits.append(px)
        return " · ".join(bits)

    def price(self, market: Optional[Dict[str, dict]], shown: set) -> Optional[str]:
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
        ch = "" if pc is None else f"{NB}({'+' if pc >= 0.05 else '−' if pc <= -0.05 else ''}{abs(pc):.1f}%{NB}1h)"
        return f"{e(self.rep.symbol if sym == self.rep.symbol.upper() else sym)}{NB}{fmt_price(p)}{ch}"

    def label_line(self) -> Optional[str]:
        """Optional line 4: the (unconfirmed) direction label + heat bar. Disclaimer is shown once at the bottom, not here."""
        f, a, big = self.f, self.rep, self.big; bits = []
        matched = (a.side or "").startswith("likely_")
        if a.kind == "deposit" and not matched: bits.append("possible sell")
        elif a.kind == "withdrawal" and not matched: bits.append("possible buy")
        elif a.kind == "swap": bits.append("on-chain · definite")
        elif a.kind == "bmove":
            c = bmove_class(a.entity, a.cp_kind, a.extra)
            if c == "internal": bits.append(INTERNAL_TXT)
            elif c == "external" and (not a.extra or a.extra.startswith("possible large withdrawal")): bits.append(EXTERNAL_TXT)
            elif a.extra: bits.append(e(a.extra))
        elif self.unknown: bits.append(("to" if a.kind == "out" else "from") + " unknown wallet · possible client/OTC")
        heat = ""
        if f.on("heat_bar") and big.size_mult > 0:
            m = big.size_mult; heat = f"{heat_bar(m)}{NB}{f'{m:.0f}' if m >= 10 else f'{m:.1f}'}×"
        if self.unknown: return "\n".join(bits + ([heat] if heat else [])) or None       # the long label owns its line; the heat bar gets the next
        if heat: bits.append(heat)
        return " · ".join(bits) or None

    def visible_badges(self) -> List[str]:
        out = []
        for a in self.members:
            for b in a.badges or []:
                if b.split(":", 1)[0] in VISIBLE_BADGES: out.append(e(b.split(":", 1)[1].split(" (", 1)[0]))
        return out

    def hashtag(self) -> str:
        a = self.rep
        return "#" + bmove_exchange(a.entity, a.cp) if a.kind == "bmove" else "#" + "".join(ch for ch in a.entity.title() if ch.isalnum())

    # ---- expandable part
    def links(self) -> str:
        from .formatter import tx_link, sup
        f, a = self.f, self.rep
        if a.parts:
            maxn = int(f.o.get("agg_max_links", 6)); shown = a.parts[-maxn:]
            more = f" +{len(a.parts) - len(shown)}" if len(a.parts) > len(shown) else ""
            return " ".join(f'<a href="{esc_attr(tx_link(p["chain"], p["tx"]))}">tx{sup(i)}</a>' for i, p in enumerate(shown, 1)) + more
        if self.n == 1:
            return f'<a href="{esc_attr(tx_link(a.chain, a.tx))}">{"acct" if a.kind == "perp" else "tx"}</a>'
        maxn = int(f.o.get("max_tx_links", 10)); shown = self.members[:maxn]
        more = f" +{self.n - maxn}" if self.n > maxn else ""
        return " ".join(f'<a href="{esc_attr(tx_link(m.chain, m.tx))}">tx{sup(i)}</a>' for i, m in enumerate(shown, 1)) + more

    def detail(self, num: Optional[int] = None) -> str:
        """Expandable-part lines of this card: native amount + links, dormancy, the long part of badges."""
        from .formatter import fmt_num
        f, a = self.f, self.rep
        if a.kind == "perp": amt = ""
        elif a.parts: amt = f"sum of {len(a.parts)}"
        elif self.n > 1:
            tot = f" · {fmt_num(sum(m.amount for m in self.members))} {e(self.first.symbol)}" if self.same_asset and all(m.amount for m in self.members) else ""
            amt = f"{self.n} txs{tot}"
        else: amt = e(a.amt)
        bits = ([amt] if amt else []) + [self.links()]
        ch = f.chart_url(self.first) if self.same_asset else None
        if ch: bits.append(f'<a href="{esc_attr(ch)}">📈</a>')
        w = wallet_url(a)
        if w: bits.append(f'<a href="{esc_attr(w)}">👛</a>')
        if self.unknown and self.n == 1 and a.cp_addr and a.chain in ADDR_URL:
            bits.append(f'<a href="{esc_attr(ADDR_URL[a.chain].format(a.cp_addr))}">👤</a>')     # the unlabeled counterparty, one tap to inspect it
        s = (f"{num}. " if num else "") + (e(a.entity) + ": " if a.kind != "bmove" else "") + " · ".join(bits)
        lines = [s]
        if a.kind == "perp" and a.amt: lines += ["   " + e(p.strip()) for p in a.amt.split(";")]
        if f.on("dormancy_context") and self.first.dormant_days: lines.append(f"   💤 first move in {int(self.first.dormant_days)}d")
        for m in self.members:
            for b in m.badges or []:
                k, txt = b.split(":", 1)[0], b.split(":", 1)[1]
                if k == "base": continue                                        # historical hit-rate lines are never shown
                if k in VISIBLE_BADGES:
                    if " (" in txt: lines.append("   " + e("(" + txt.split(" (", 1)[1]))      # the long part of a matched/anomaly badge
                else: lines.append("   " + e(txt))
        return "\n".join(lines)

def leaderboard_url(f) -> Optional[str]:
    if not f.on("leaderboard"): return None
    u = (f.o.get("leaderboard_cfg") or {}).get("url") or "https://aidenrichtwitter-glitch.github.io/mm-watcher/"
    return u.rstrip("/") + "/"

def leaderboard_button(f) -> Optional[dict]:
    u = leaderboard_url(f)
    return {"text": "📊 Leaderboard", "url": u} if u else None

def opengrid_button(f) -> dict:
    url = (f.o.get("card") or {}).get("opengrid_url") or "https://opengrid.us"
    return {"text": "⚡ Trade on OpenGrid", "url": url}

def nav_buttons(f) -> List[dict]:
    """Second row, tidy on a phone: Leaderboard + OpenGrid (URL buttons only)."""
    row = []
    b = leaderboard_button(f)
    if b: row.append(b)
    row.append(opengrid_button(f))
    return row

def buttons_for(f, big: Alert) -> Optional[List[List[dict]]]:
    from .formatter import tx_link
    if not f.on("url_buttons"): return None
    row = [{"text": "🔎 Tx", "url": tx_link(big.chain, big.tx)}]
    ch = f.chart_url(big)
    if ch: row.append({"text": "📈 Chart", "url": ch})
    w = wallet_url(big)
    if w: row.append({"text": "👛 Wallet", "url": w})
    return [row, nav_buttons(f)]

def card_message(f, alerts: List[Alert], netflows=None, market: Optional[Dict[str, dict]] = None) -> Message:
    """Build the redesigned message. Falls back to fewer cards until the HTML fits Telegram's 4096 limit."""
    from .formatter import fmt_num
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
    if (f.on("mini_chart") and (top.rep.symbol or "").upper() not in stables and top.usd >= (f.o.get("card") or {}).get("whale_usd", 5_000_000)
            and top.same_asset and top.rep.kind in ("deposit", "withdrawal", "out", "in", "swap")):
        a = top.rep
        msg.chart_req = {"symbol": a.symbol, "ts": top.big.ts, "label": f"{a.entity} {a.kind} {('→' if a.kind in ('deposit', 'out') else '←')} {a.cp} · ${fmt_num(top.usd)}"}
    return msg

def _build(f, alerts, groups: List[Group], netflows, market, top_n) -> str:
    from .formatter import fmt_num, tx_link, sup
    shown, folded = groups[:top_n], groups[top_n:]
    seen_price: set = set(); blocks: List[str] = []
    for g in shown:
        lines = [g.headline(), g.who(), g.chain_price(market, seen_price)]
        ll = g.label_line()
        if ll: lines.append(ll)
        lines += g.visible_badges()
        blocks.append("\n".join(lines))
    head = "" if len(alerts) == 1 else f"<b>{moves_title(alerts)} ({len(alerts)})</b>\n\n"
    det: List[str] = []
    multi = len(shown) > 1
    for i, g in enumerate(shown, 1): det.append(g.detail(i if multi else None))
    if folded:
        fa = [a for g in folded for a in g.members]
        links = " ".join(f'<a href="{esc_attr(tx_link(a.chain, a.tx))}">tx{sup(i)}</a>' for i, a in enumerate(sorted(fa, key=lambda a: -a.usd)[:8], 1))
        det.append(f"➕ <b>+{len(fa)} smaller moves</b> · ${fmt_num(sum(a.usd for a in fa))}\n   {links}")
    if netflows:
        seen = set()
        for a in alerts:
            if a.entity in seen or a.kind == "bmove" or a.entity not in netflows: continue
            seen.add(a.entity); dep, wd = netflows[a.entity]
            ln = short_flow_line(f, a.entity, dep, wd, int(f.o.get("net_flow_window_min", 60)))
            if ln: det.append(ln)
    body = "\n\n".join(blocks)
    out = head + body
    if det:
        inner = "\n".join(det)
        out += ("\n<blockquote expandable>" + inner + "</blockquote>") if f.on("expandable") else "\n\n" + inner
    if any(a.kind in ("deposit", "withdrawal") for a in alerts): out += "\n" + DISCLAIMER
    if f.on("unknown_flows") and any(g.unknown for g in shown): out += "\n" + UNKNOWN_NOTE
    if f.on("hashtags"):
        tags = list(dict.fromkeys(g.hashtag() for g in shown))
        if tags: out += "\n" + " ".join(tags)
    return out
