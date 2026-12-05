"""Weekly summary with a chart image (feature `weekly_report`): first run after weekly.weekday_utc / hour_utc
(default Monday 00:00 UTC = Sunday 6 PM CST). Chart = per-entity daily net exchange flow over 7 days (alerted flows, tracked wallets
only). Sent with sendPhoto (caption <= 1024 chars). Never sent on first start; once per ISO week."""
from __future__ import annotations
import datetime, io, logging, time
from .batcher import deliver

log = logging.getLogger("mmw.weekly")

def chart_png(days, series) -> bytes:
    """days: [date str]; series: {entity: [net usd per day]} -> PNG bytes (matplotlib, Agg backend)."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    ents = list(series)[:8]
    fig, ax = plt.subplots(figsize=(9, 4.5), dpi=110)
    w = 0.8 / max(1, len(ents))
    for i, e in enumerate(ents):
        xs = [d + (i - (len(ents) - 1) / 2) * w for d in range(len(days))]
        ax.bar(xs, [v / 1e6 for v in series[e]], width=w, label=e)
    ax.axhline(0, color="#444", lw=0.8)
    ax.set_xticks(range(len(days))); ax.set_xticklabels([d[5:] for d in days])
    ax.set_ylabel("net exchange flow, $M  (+ = into exchanges)")
    ax.set_title("Market-maker net exchange flow by day (tracked wallets, alerted flows)")
    ax.legend(fontsize=8, ncol=4, loc="upper left"); fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()

class Weekly:
    def __init__(self, cfg, state, registry, formatter, sinks):
        self.cfg, self.state, self.reg, self.fmt, self.sinks = cfg, state, registry, formatter, sinks
    def enabled(self): return bool(self.cfg["features"].get("weekly_report"))

    def build(self, now: float):
        utc = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        end = utc.replace(hour=0, minute=0, second=0, microsecond=0)
        days = [(end - datetime.timedelta(days=7 - i)).date().isoformat() for i in range(7)]
        alerts = [a for a in self.state.alerts_between(end.timestamp() - 7 * 86400, end.timestamp()) if a.kind in ("deposit", "withdrawal")]
        ents = sorted({a.entity for a in alerts}, key=lambda e: -sum(x.usd for x in alerts if x.entity == e))
        series = {e: [0.0] * 7 for e in ents}
        for a in alerts:
            d = datetime.datetime.fromtimestamp(a.ts, datetime.timezone.utc).date().isoformat()
            if d in days: series[a.entity][days.index(d)] += a.usd if a.kind == "deposit" else -a.usd
        hold = self.state.holdings_by_entity(); hist = self.state.holdings_daily_since(days[0])
        rows = []
        for e in sorted(set(ents) | set(hold), key=lambda e: -abs(sum(series.get(e, [0]))))[:8]:
            h0 = next((u for d, en, u in hist if en == e), None)
            hv = hold.get(e, {}).get("total")
            rows.append({"entity": e, "net7": sum(series.get(e, [0])), "hold": hv, "hold_chg": (hv - h0) if hv and h0 and h0 != hv else None})
        swaps = len([a for a in self.state.alerts_between(end.timestamp() - 7 * 86400, end.timestamp()) if a.kind == "swap"])
        largest = sorted(alerts, key=lambda a: -a.usd)[:1]
        label = f"{days[0][5:]} → {days[-1][5:]} (UTC days)"
        note = "Covers tracked wallets only; flows = alerted exchange flows (≥ thresholds). Direction ≠ confirmed trades."
        png = None
        if series:
            try: png = chart_png(days, series)
            except Exception as e: log.warning("chart failed: %s", type(e).__name__)
        return self.fmt.weekly({"label": label, "rows": rows, "largest": largest, "swaps": swaps, "note": note}, png)

    def maybe_send(self, now=None) -> bool:
        if not self.enabled(): return False
        now = now or time.time(); utc = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        wk = self.cfg["weekly"]; iso = "%d-W%02d" % utc.isocalendar()[:2]
        last = self.state.get("weekly:last")
        if last is None: self.state.set("weekly:last", iso); return False          # first start: wait for next week
        due = utc.weekday() > wk["weekday_utc"] or (utc.weekday() == wk["weekday_utc"] and utc.hour >= wk["hour_utc"])
        if not due or last == iso: return False
        msg = self.build(now)
        ok, _ = deliver(self.sinks, msg)
        if ok: self.state.set("weekly:last", iso); self.state.add_post_time("weekly"); log.info("WEEKLY sent")
        return ok
