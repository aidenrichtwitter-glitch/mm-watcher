"""Mini chart for whale (>= card.whale_usd) cards (feature `mini_chart`): ~6h of 5-minute closes around the move, the transfer marked.
matplotlib (Agg). The PNG is the photo of a sendPhoto message whose caption is the card; see docs/MESSAGE_FORMAT.md."""
from __future__ import annotations
import datetime, io, logging
from typing import List, Optional, Tuple

log = logging.getLogger("mmw.minichart")
CST = datetime.timezone(datetime.timedelta(hours=-6))

def render(rows: List[Tuple[float, float]], symbol: str, ts: float, label: str) -> bytes:
    """rows: [(unix ts, close USD)]; ts: the transfer time. Returns PNG bytes."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    import matplotlib.dates as mdates
    xs = [datetime.datetime.fromtimestamp(t, CST) for t, _ in rows]; ys = [p for _, p in rows]
    fig, ax = plt.subplots(figsize=(8, 3.6), dpi=100)
    fig.patch.set_facecolor("#0f1420"); ax.set_facecolor("#0f1420")
    ax.plot(xs, ys, color="#5ac8fa", lw=1.8)
    ax.fill_between(xs, ys, min(ys), color="#5ac8fa", alpha=0.10)
    x0 = datetime.datetime.fromtimestamp(ts, CST)
    ax.axvline(x0, color="#ff9f0a", lw=1.6, ls="--")
    # marker on the price at the transfer
    yi = min(zip(xs, ys), key=lambda p: abs((p[0] - x0).total_seconds()))[1]
    ax.scatter([x0], [yi], color="#ff9f0a", s=60, zorder=5)
    late = (x0 - xs[0]).total_seconds() > 0.6 * max(1.0, (xs[-1] - xs[0]).total_seconds())      # marker near the right edge: put the label on its left
    ax.annotate(label, (x0, yi), xytext=(-10 if late else 10, 14), textcoords="offset points", ha="right" if late else "left",
                color="#ffd9a0", fontsize=9, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.3", fc="#2a2113", ec="#ff9f0a", lw=0.8))
    ax.set_title(f"{symbol} · ~6h around the move (5-min closes, USD)", color="#e8ecf3", fontsize=10, loc="left")
    ax.tick_params(colors="#9aa4b5", labelsize=8); ax.grid(color="#222a3a", lw=0.6)
    for sp in ax.spines.values(): sp.set_color("#222a3a")
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M", tz=CST)); ax.set_xlabel("CST", color="#9aa4b5", fontsize=8)
    fig.tight_layout(); buf = io.BytesIO(); fig.savefig(buf, format="png", facecolor=fig.get_facecolor()); plt.close(fig)
    return buf.getvalue()

def make(market, req: dict) -> Optional[bytes]:
    """Fetch candles for req {symbol, ts, label} and render; None if there is no data or rendering fails (the card then goes out as text)."""
    try:
        rows = market.candles(req["symbol"], req["ts"])
        if len(rows) < 12: return None                       # < 1h of data: not a useful chart
        return render(rows, req["symbol"].upper(), req["ts"], req["label"])
    except Exception as e:
        log.warning("mini chart failed: %s", type(e).__name__); return None
