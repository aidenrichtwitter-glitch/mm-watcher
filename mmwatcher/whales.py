"""Exchange whale moves (feature `exchange_whales`): standalone moves of an exchange's own BTC wallets (kind `bmove`), summarised per exchange.

A separate category from the market-maker data: never part of the MM net exchange flow or the MM leaderboard `windows` / `totals`.
internal = between the same exchange's listed wallets (a reshuffle, not a trade); external = to an address that is not that exchange's
("apparent external": client withdrawal / OTC / another exchange, not necessarily a sale); inflow = from outside into its wallets (muted by default).
Classes are read from the alert (cp_kind) or, for rows logged earlier, from their text (classify.bmove_class)."""
from __future__ import annotations
import textwrap
from typing import Dict, List
from .classify import BMOVE_CLASSES, bmove_class, bmove_exchange
from .models import Alert

CLASS_LABEL = {"internal": "internal reshuffle", "external": "apparent external", "inflow": "inflow"}
NOTE = ("Exchange wallets only (cold/reserve/hot). Internal = between the exchange's own listed wallets, not a trade. "
        "External = to other addresses (client withdrawal, OTC or another exchange), not necessarily a sale. Not part of the MM net.")
NOTE_CHAT = "\n".join(textwrap.wrap(NOTE, 46))          # hard-wrapped for the chat cards (lines stay short on a phone)
NOTE_SHORT = "Not in the MM net. Internal = not a trade.\nExternal = not necessarily a sale."

def rows(state, since: float, until: float) -> List[Alert]:
    return state.alerts_where("kind='bmove' AND ts>=? AND ts<=? ORDER BY ts", (since, until))

def cls(a: Alert) -> str: return bmove_class(a.entity, a.cp_kind, a.extra)
def exchange(a: Alert) -> str: return bmove_exchange(a.entity, a.cp)

def by_exchange(alerts: List[Alert]) -> Dict[str, Dict[str, List[float]]]:
    """{exchange: {class: [usd, count]}} (only classes that occur)."""
    out: Dict[str, Dict[str, List[float]]] = {}
    for a in alerts:
        d = out.setdefault(exchange(a), {}); c = d.setdefault(cls(a), [0.0, 0])
        c[0] += a.usd; c[1] += 1
    return out

def summary(alerts: List[Alert]) -> Dict[str, List[float]]:
    """{class: [usd, count]} over all exchanges, plus 'all'."""
    t = {c: [0.0, 0] for c in BMOVE_CLASSES}; t["all"] = [0.0, 0]
    for a in alerts:
        for k in (cls(a), "all"): t[k][0] += a.usd; t[k][1] += 1
    return t

def type_tag(a: Alert) -> str:
    """Short tag shown after a Top-moves headline so different kinds of large movement can be ranked together."""
    if a.kind == "bmove": return f"🏦 {exchange(a)} {cls(a)}"
    if a.kind in ("deposit", "withdrawal"): return "MM · exchange"
    if a.kind == "swap": return "MM · swap"
    if a.cp_kind == "unknown": return "MM · unlabeled"
    if a.cp_kind == "firm": return "MM · firm"
    return "MM · transfer"
