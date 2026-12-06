"""Counterparty classes for the flow tables (leaderboard, scoreboard, recap).

exchange flows : kinds deposit / withdrawal   (counterparty is a known exchange wallet or deposit address)
unknown wallet : kinds out / in whose counterparty is neither an exchange nor a tracked firm  ("possible client/OTC", unconfirmed)
firm transfer  : kinds out / in to/from a tracked wallet of ANOTHER firm (not counted in either table)
Hops between one firm's own tracked wallets are suppressed (rules.py) and never logged."""
from __future__ import annotations
from typing import Iterable

UNKNOWN, FIRM = "unknown", "firm"

def out_in_class(kind: str, cp: str, cp_kind: str, firms: Iterable[str]) -> str:
    """'unknown' | 'firm' for an out/in alert. Rows logged before `cp_kind` existed fall back to: counterparty label == a tracked firm's name."""
    if cp_kind in (UNKNOWN, FIRM): return cp_kind
    return FIRM if cp in set(firms) else UNKNOWN
