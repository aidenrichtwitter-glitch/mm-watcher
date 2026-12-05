from conftest import *
from mmwatcher import config as cfgmod
from mmwatcher.aggregate import Aggregator
from mmwatcher.formatter import Formatter
from mmwatcher.models import Alert
from mmwatcher.state import State

def part(i, usd, ts, kind="deposit", cp="Binance", sym="USDT", entity="Wintermute"):
    return Alert(f"k{i}", ts, "ethereum", kind, entity, cp, usd, f"{usd/1e3:.0f}K {sym}", f"0xtx{i}", wallet="w", symbol=sym, token="0xusdt", amount=usd, sub=True)

def test_aggregate_fires_once_total_reaches_700k(tmp_path):
    cfg = cfgmod.load("/nonexistent"); st = State(str(tmp_path / "s.db")); ag = Aggregator(cfg, st)
    assert ag.add(part(1, 300_000, 1000)) is None
    assert ag.add(part(2, 300_000, 1600)) is None
    a = ag.add(part(3, 150_000, 2000))
    assert a and a.key.startswith("agg:") and a.usd == 750_000 and len(a.parts) == 3 and not a.sub and a.kind == "deposit"
    assert "3 transfers" in a.amt
    assert ag.add(part(4, 100_000, 2100)) is None                    # buffer cleared after firing

def test_aggregate_rolling_window_drops_old_parts(tmp_path):
    cfg = cfgmod.load("/nonexistent"); st = State(str(tmp_path / "s.db")); ag = Aggregator(cfg, st)
    ag.add(part(1, 400_000, 0))
    assert ag.add(part(2, 400_000, 31 * 60)) is None                 # 31 min later: the first part fell out of the 30-min window
    assert ag.add(part(3, 300_000, 40 * 60)).usd == 700_000

def test_aggregate_groups_are_separate(tmp_path):
    cfg = cfgmod.load("/nonexistent"); st = State(str(tmp_path / "s.db")); ag = Aggregator(cfg, st)
    ag.add(part(1, 400_000, 0)); assert ag.add(part(2, 400_000, 60, kind="withdrawal")) is None
    assert ag.add(part(3, 400_000, 60, cp="Coinbase")) is None
    ag2 = Aggregator(cfg, State(str(tmp_path / "t.db")))
    ag2.add(part(5, 400_000, 0, kind="out", cp="0xabc")); assert ag2.add(part(6, 500_000, 60, kind="out", cp="0xabc")) is None   # other: $1M min
    assert ag2.add(part(7, 200_000, 90, kind="out", cp="0xabc")).usd == 1_100_000

def test_aggregate_persists_between_runs_and_flag_off(tmp_path):
    cfg = cfgmod.load("/nonexistent"); p = str(tmp_path / "s.db")
    Aggregator(cfg, State(p)).add(part(1, 500_000, 0))
    assert Aggregator(cfg, State(p)).add(part(2, 250_000, 600)).usd == 750_000       # new oneshot run, same state DB
    cfg["features"]["aggregate_flows"] = False
    assert Aggregator(cfg, State(p)).add(part(3, 900_000, 700)) is None

def test_aggregate_line_lists_count_total_links(tmp_path):
    cfg = cfgmod.load("/nonexistent"); ag = Aggregator(cfg, State(str(tmp_path / "s.db")))
    ag.add(part(1, 400_000, 0)); a = ag.add(part(2, 350_000, 600))
    F = Formatter(cfgmod.formatter_opts(cfg)); h = F.line(a); t = F.line(a, html=False)
    assert "2 transfers" in t and "$750K" in t and "sum of smaller transfers" in t and "0xtx1" in t and "0xtx2" in t
    assert h.count("<a href=") >= 2

def test_sub_parts_count_in_net_flow_not_double(tmp_path):
    cfg = cfgmod.load("/nonexistent"); st = State(str(tmp_path / "s.db")); ag = Aggregator(cfg, st)
    for i, (u, t) in enumerate([(400_000, 0), (350_000, 60)]):
        p = part(i, u, t); p.tier = "sub"; st.log_alert(p); agg = ag.add(p)
    st.log_alert(agg)
    assert st.flow_sums("Wintermute", -1, 1e9)[0] == 750_000
