"""Counterparty classes for the flow tables (leaderboard, scoreboard, recap).

exchange flows : kinds deposit / withdrawal   (counterparty is a known exchange wallet or deposit address)
unknown wallet : kinds out / in whose counterparty is neither an exchange nor a tracked firm  ("possible client/OTC", unconfirmed)
firm transfer  : kinds out / in to/from a tracked wallet of ANOTHER firm (not counted in either table)
Hops between one firm's own tracked wallets are suppressed (rules.py) and never logged.

exchange whale moves : kind bmove (an exchange's own BTC wallets moving, no tracked firm involved), a separate category, never in the MM net
  internal : every destination is one of the same exchange's listed wallets  ("Binance internal: cold → cold"; a reshuffle, not a trade)
  external : at least part goes to an address that is not that exchange's ("apparent external": client withdrawal / OTC / another exchange)
  inflow   : from outside into the exchange's wallets (muted by default)"""
from __future__ import annotations
from typing import Iterable

UNKNOWN, FIRM = "unknown", "firm"

def out_in_class(kind: str, cp: str, cp_kind: str, firms: Iterable[str]) -> str:
    """'unknown' | 'firm' for an out/in alert. Rows logged before `cp_kind` existed fall back to: counterparty label == a tracked firm's name."""
    if cp_kind in (UNKNOWN, FIRM): return cp_kind
    return FIRM if cp in set(firms) else UNKNOWN

BMOVE_CLASSES = ("internal", "external", "inflow")
BMOVE_CLASS_WORD = {"internal": "internal", "external": "external", "inflow": "inflow"}

def bmove_class(entity: str, cp_kind: str = "", extra: str = "") -> str:
    """'internal' | 'external' | 'inflow' for a bmove alert. New rows carry it in cp_kind; rows logged before that existed are read from their text."""
    if cp_kind in BMOVE_CLASSES: return cp_kind
    entity, extra = entity or "", extra or ""
    if " internal:" in entity: return "internal"
    if entity.endswith("→ Binance wallet") or extra.startswith("large inflow"): return "inflow"
    return "external"

def bmove_exchange(entity: str, cp: str = "") -> str:
    """The exchange a bmove belongs to (cp on new rows; else parsed from the entity text, which always starts with / ends at the exchange name)."""
    if cp: return cp
    entity = entity or ""
    if entity.endswith(" wallet") and "→" in entity and " internal:" not in entity and entity.split("→")[0].strip() and "wallet →" not in entity:
        return entity.rsplit("→", 1)[1].strip().rsplit(" wallet", 1)[0]       # "<src> → Binance wallet"
    return entity.split(" ", 1)[0] or "Binance"

def moves_title(alerts) -> str:
    """Batch heading: 'Market maker moves', or 'Large moves' once exchange whale moves ride along."""
    return "Large moves" if any(a.kind == "bmove" for a in alerts) else "Market maker moves"
