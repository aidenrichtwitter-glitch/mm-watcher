"""`python -m mmwatcher demo`: offline demo. Runs EXAMPLE (made-up) observations through rules -> formatter -> stdout sink."""
from __future__ import annotations
import time
from . import config as cfgmod
from .formatter import Formatter, fmt_num
from .models import Counterparty, Transfer, UtxoTx
from .registry import Registry
from .rules import Rules

def run_demo():
    cfg = cfgmod.load(); L = cfg["lists"]
    reg = Registry(L["dir"], L["watchlist"], L["exchanges"])
    rules = Rules(cfg, reg, lambda: 44000.0); fmt = Formatter(cfgmod.formatter_opts(cfg)); now = time.time()
    binance = next(a for a, r in reg.exchanges["ethereum"].items() if r["exchange"] == "Binance")
    wm = next(w for w in reg.watched("ethereum") if w.entity == "Wintermute")
    wb = next(w for w in reg.watched("bitcoin") if w.entity == "Wintermute")
    cold = next(a for a, r in reg.exchanges["bitcoin"].items() if r["kind"] == "cold"); hot = next(a for a, r in reg.exchanges["bitcoin"].items() if r["kind"] == "hot" and r["exchange"] == "Binance")
    ex = [
        Transfer("ethereum", "0x" + "ab" * 32, now, "demo1", wm.entity, wm.address, "sent", "USDC", 2_500_000, 2_500_000, [Counterparty(binance, 2_500_000)]),
        Transfer("ethereum", "0x" + "cd" * 32, now, "demo2", wm.entity, wm.address, "recv", "ETH", 1790, 2_430_000, [Counterparty("0x2cCb000000000000000000000000000000bde8")]),
        UtxoTx("ef" * 32, now, {wb.address: 300_000_000_00}, {hot: 250_000_000_00, wb.address: 49_000_000_00}),
        UtxoTx("12" * 32, now, {cold: 1_000_000_000_00}, {hot: 1_000_000_000_00}),           # cold -> hot, ~$440M
        UtxoTx("34" * 32, now, {hot: 500_000_000_00}, {hot: 499_000_000_00}),                # hot->hot (suppressed)
    ]
    print("EXAMPLE DATA (made up) -> what the Telegram message would look like:\n")
    alerts = [a for a in (rules.evaluate(o) for o in ex) if a]
    print(fmt.message(alerts).plain); print(f"\n{len(ex)} example observations -> {len(alerts)} alerts (hot->hot churn suppressed).")


def run_samples(png_dir=None):
    """`python -m mmwatcher demo --samples`: every redesigned message type with EXAMPLE (made-up) data, through the stdout sink (no network)."""
    import time
    from .models import Alert
    from .recap import Recap
    from .scoreboard import Scoreboard
    from .sinks import StdoutSink
    from .state import State
    from . import minichart
    cfg = cfgmod.load(); L = cfg["lists"]; reg = Registry(L["dir"], L["watchlist"], L["exchanges"])
    fmt = Formatter(cfgmod.formatter_opts(cfg)); now = time.time(); out = StdoutSink()
    def A(i, kind, entity, cp, usd, sym, chain="ethereum", **kw):
        px = {"BTC": 91240.0, "ETH": 3120.5}.get(sym, 1.0); amount = kw.pop("amount", usd / px)
        d = dict(key=f"s{i}", ts=now - 600, chain=chain, kind=kind, entity=entity, cp=cp, usd=usd, amt=f"{fmt_num(amount)} {sym}", tx=("0x" + "ab" * 32) if chain != "bitcoin" else "ab" * 32,
                 wallet="0xDBF5E9c5206d0dB70a90108bf936DA60221dC080" if chain != "bitcoin" else "bc1q9exg34dkmgxu28yektgn929jpjpzukhhl2r3zr", symbol=sym, amount=amount, tier="notify")
        d.update(kw); return Alert(**d)
    market = {"BTC": {"price": 91240.0, "pct1h": -0.8}, "ETH": {"price": 3120.5, "pct1h": 0.4}}
    print("=" * 60 + "\nEXAMPLE DATA (made up) - redesigned messages\n" + "=" * 60 + "\n")
    print("### 1. Whale card (single alert, with chart photo in the real run)")
    btc = A(1, "deposit", "Wintermute", "Binance", 5_560_000, "BTC", "bitcoin", size_mult=5.2, dormant_days=10)
    m = fmt.message([btc], {"Wintermute": (7_800_000, 1_200_000)}, market); m.silent = False; out.send(m)
    print("### 2. Batch (sorted by USD, top 5 + '+N smaller moves', buttons for the biggest)")
    al = [A(2, "withdrawal", "Jump Trading", "Coinbase", 2_100_000, "ETH", size_mult=3.1), A(3, "deposit", "Wintermute", "Binance", 1_000_000, "USDC"),
          btc, A(4, "out", "GSR", "0x2cCb…bde8", 1_400_000, "ETH"), A(5, "deposit", "Cumberland", "Kraken", 760_000, "ETH"),
          A(6, "deposit", "DWF Labs", "Bybit", 910_000, "ETH"), A(7, "withdrawal", "Wintermute", "OKX", 720_000, "ETH"), A(8, "deposit", "B2C2", "Binance", 705_000, "ETH")]
    out.send(fmt.message(al, {"Wintermute": (7_800_000, 1_200_000), "Jump Trading": (0, 2_100_000)}, market))
    st = State(":memory:")
    for i, (ent, kind, usd) in enumerate([("Wintermute", "deposit", 7_800_000), ("Wintermute", "withdrawal", 1_200_000), ("Jump Trading", "withdrawal", 2_100_000),
                                          ("GSR", "deposit", 900_000), ("Cumberland", "withdrawal", 800_000)]):
        a = A(100 + i, kind, ent, "Binance", usd, "BTC", "bitcoin", ts=now - 3600 * (i + 1)); st.log_alert(a)
    print("### 3. Scoreboard (pinned, edited in place)")
    class S:  # a sink that records ids
        name = "stdout"; required = True
        def __init__(s): s.o = out
        def send(s, msg): return out.send(msg)
        def edit(s, *a, **k): return out.edit(*a, **k)
        def pin(s, mid): return out.pin(mid)
    Scoreboard(cfg, st, reg, fmt, [S()]).maybe_update(now)
    print("### 4. Daily recap (8 AM CST)")
    class P:
        def unit_price_now(s, chain, sym, tok): return 90500.0 if sym == "BTC" else 3100.0
    rc = Recap(cfg, st, reg, fmt, [S()], P(), None)
    for i, (ent, kind, usd, sym) in enumerate([("Wintermute", "deposit", 5_560_000, "BTC"), ("Jump Trading", "withdrawal", 2_100_000, "BTC")]):
        a = A(200 + i, kind, ent, "Binance", usd, sym, "bitcoin", ts=now - 7200 * (i + 1)); st.log_alert(a)
    rc.build(now); out.send(rc.build(now))
    if png_dir:
        import math, os
        rows = [(now - 10800 + 300 * i, 91000 + 120 * math.sin(i / 5) * 3 - i * 4) for i in range(72)]
        os.makedirs(png_dir, exist_ok=True); p = os.path.join(png_dir, "sample-chart.png")
        open(p, "wb").write(minichart.render(rows, "BTC", now - 600, "Wintermute deposit → Binance · $5.56M")); print(f"mini chart sample written to {p}")
