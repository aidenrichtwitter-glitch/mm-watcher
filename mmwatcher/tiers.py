"""Priority tiers + quiet hours (Telegram alert-group best practice, see docs/BOT_PRACTICES.md).

notify  -> normal message with a notification (rare: big moves, anomalies, matched flows)
silent  -> message sent with disable_notification=True (most alerts)
digest  -> not posted to the chat at all; still logged, counted in net flows and listed in the daily digest
"""
from __future__ import annotations
import datetime
from typing import List
from .models import Alert

def tier_of(a: Alert, cfg) -> str:
    if not cfg["features"].get("priority_tiers"): return "notify"
    t = cfg["tiers"]
    if any(b.split(":")[0] in t["notify_kinds"] for b in a.badges): return "notify"
    if a.kind == "perp": return "notify" if a.usd >= t["perp_notify_usd"] else "silent"
    if a.kind == "bmove":                     # exchange whale move: notify only at large sizes (hot-wallet flows are ~40/day); below the bar silent, still logged
        bar = t.get("exchange_whale_notify_usd", 100_000_000)
        return "notify" if (cfg["features"].get("exchange_whales") and bar and a.usd >= bar) else "silent"
    if a.usd >= t["notify_usd"]: return "notify"
    if a.kind in ("deposit", "withdrawal") and t["digest_only_below_usd"] and a.usd < t["digest_only_below_usd"]: return "digest"
    return "silent"

def in_quiet_hours(cfg, now_ts: float) -> bool:
    q = cfg.get("quiet_hours") or {}
    if not q.get("enabled"): return False
    loc = datetime.datetime.fromtimestamp(now_ts, datetime.timezone(datetime.timedelta(hours=q.get("utc_offset_hours", -6))))
    m = loc.hour * 60 + loc.minute
    def mins(s): h, mm = s.split(":"); return int(h) * 60 + int(mm)
    a, b = mins(q["start"]), mins(q["end"])
    return (a <= m < b) if a < b else (m >= a or m < b)

def batch_silent(alerts: List[Alert], cfg, now_ts: float) -> bool:
    """A message notifies only if it contains a notify-tier alert and we are outside quiet hours."""
    if in_quiet_hours(cfg, now_ts): return True
    return not any((a.tier or "notify") == "notify" for a in alerts)
