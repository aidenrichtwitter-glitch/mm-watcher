"""`python -m mmwatcher demo`: offline demo. Runs EXAMPLE (made-up) observations through rules -> formatter -> stdout sink."""
from __future__ import annotations
import time
from . import config as cfgmod
from .formatter import Formatter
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
