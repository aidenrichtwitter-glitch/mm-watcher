"""Aggregate threshold. Transfers below the single-transfer minimum (thresholds.exchange_flow_usd for exchange deposits/withdrawals,
thresholds.other_transfer_usd for other large transfers) but >= aggregate.min_part_usd are summed per
(entity, counterparty, token, direction, chain) over a rolling window of aggregate.window_min minutes (event time). When the total
reaches the minimum, ONE alert is produced listing the count, the total and links; that group's buffer is then cleared.
Single transfers >= the minimum still alert immediately (rules.py) and are not added to the buffer.
The buffer lives in the state DB (kv "aggregate:buffer") so it survives between GitHub Actions oneshot runs."""
from __future__ import annotations
import hashlib, logging
from typing import Optional
from .formatter import fmt_num
from .models import Alert

log = logging.getLogger("mmw.aggregate")
KEY = "aggregate:buffer"

class Aggregator:
    def __init__(self, cfg, state):
        self.cfg, self.state = cfg, state

    def minimum(self, kind: str) -> float:
        th = self.cfg["thresholds"]
        return th["exchange_flow_usd"] if kind in ("deposit", "withdrawal") else th["other_transfer_usd"]

    @staticmethod
    def group(a: Alert) -> str:
        return "|".join([a.entity, a.cp, (a.token or a.symbol or "").lower(), a.kind, a.chain])

    def add(self, a: Alert) -> Optional[Alert]:
        """Record a sub-minimum part; return an aggregate Alert when its group's rolling total reaches the minimum."""
        if not self.cfg["features"].get("aggregate_flows") or not a.sub: return None
        win = self.cfg["aggregate"]["window_min"] * 60
        buf = self.state.get(KEY) or {}
        g = self.group(a); parts = buf.get(g, [])
        if any(p["key"] == a.key for p in parts): return None
        parts.append({"key": a.key, "ts": a.ts, "tx": a.tx, "chain": a.chain, "usd": a.usd, "amount": a.amount, "wallet": a.wallet})
        newest = max(p["ts"] for p in parts)
        parts = sorted([p for p in parts if p["ts"] >= newest - win], key=lambda p: p["ts"])
        total = sum(p["usd"] for p in parts)
        # drop groups whose newest part is older than the window (keeps the kv small)
        buf = {k: v for k, v in buf.items() if v and max(p["ts"] for p in v) >= newest - 2 * win}
        if total >= self.minimum(a.kind) and len(parts) >= 2:
            buf.pop(g, None); self.state.set(KEY, buf)
            agg = self._make(a, parts, total)
            log.info("AGGREGATE %s: %d transfers, $%s within %d min", g, len(parts), fmt_num(total), self.cfg["aggregate"]["window_min"])
            return agg
        buf[g] = parts; self.state.set(KEY, buf)
        return None

    def _make(self, a: Alert, parts, total) -> Alert:
        amount = sum(p["amount"] or 0 for p in parts)
        h = hashlib.sha1("|".join(p["key"] for p in parts).encode()).hexdigest()[:16]
        span = max(1, round((parts[-1]["ts"] - parts[0]["ts"]) / 60))
        sym = a.symbol or ""
        amt = f"{len(parts)} transfers" + (f", {fmt_num(amount)} {sym}" if sym and amount else "") + f" within {span} min"
        return Alert(f"agg:{h}", parts[-1]["ts"], a.chain, a.kind, a.entity, a.cp, total, amt, parts[-1]["tx"],
                     "aggregated", wallet=a.wallet, symbol=a.symbol, token=a.token, amount=amount, parts=parts, cp_kind=a.cp_kind, cp_addr=a.cp_addr)
