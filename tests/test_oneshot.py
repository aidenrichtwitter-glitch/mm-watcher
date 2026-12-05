"""One-shot mode (GitHub Actions): every cross-run behaviour must come from the persisted state file."""
import time, datetime
from conftest import *
from mmwatcher.chains.base import Chain
from mmwatcher.engine import Engine
from mmwatcher.models import Counterparty, Transfer
from mmwatcher.state import State

def make(tmp_path, monkeypatch, reg, txs, window=120):
    monkeypatch.setenv("MMW_STATE_DIR", str(tmp_path)); monkeypatch.setenv("MMW_SINKS", "stdout"); monkeypatch.setenv("MMW_LISTS_DIR", reg.dir)
    eng = Engine(None, 0, ["stdout"], str(tmp_path / "state.db"))
    eng.cfg["batching"]["window_sec"] = window
    for f in ("holdings", "hyperliquid", "weekly_report", "scoreboard", "daily_recap", "price_line", "mini_chart"): eng.cfg["features"][f] = False      # their own tests: test_redesign.py
    class Fake(Chain):
        name = "ethereum"
        def poll(self):
            return [Transfer("ethereum", "0x" + t, time.time(), "fk" + t, "Wintermute", WM_ETH, "sent", "USDC", 2.5e6, 2.5e6, [Counterparty(BIN_ETH, 2.5e6)]) for t in txs]
    eng.chains = [Fake(eng.ctx)]
    return eng

def test_first_ever_run_is_silent_then_normal_runs_post_once(tmp_path, monkeypatch, capsys, reg):
    r1 = make(tmp_path, monkeypatch, reg, ["aa"]).run_once(60, settle=False)
    assert r1["first_ever"] and r1["sent"]["alerts"] == 0 and "Wintermute" not in capsys.readouterr().out
    r2 = make(tmp_path, monkeypatch, reg, ["bb"], window=0).run_once(60, settle=False)  # run #2 is a normal run: a new tx IS posted
    assert not r2["first_ever"] and r2["run"] == 2 and r2["sent"]["alerts"] == 1 and "$2.5M USDC → Binance" in capsys.readouterr().out

def test_dedupe_and_batch_window_across_runs(tmp_path, monkeypatch, capsys, reg):
    make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False)                       # baseline run (run #1)
    capsys.readouterr()
    r = make(tmp_path, monkeypatch, reg, ["cc"]).run_once(60, settle=False)               # queued, window not elapsed -> not posted yet
    assert r["sent"]["alerts"] == 0 and r["pending"] == 1 and "Wintermute" not in capsys.readouterr().out
    st = State(str(tmp_path / "state.db")); [(setattr(a, "queued_at", a.queued_at - 300), st.pending_add(a)) for a in st.pending_all()]; st.close()   # time passes
    r = make(tmp_path, monkeypatch, reg, ["cc"]).run_once(60, settle=False)               # next run flushes carry-over first; same tx not re-queued
    out = capsys.readouterr().out
    assert r["sent"]["alerts"] == 1 and out.count("$2.5M USDC → Binance") == 1 and r["pending"] == 0
    r = make(tmp_path, monkeypatch, reg, ["cc"]).run_once(60, settle=False)               # nothing new
    assert r["sent"]["alerts"] == 0 and "Wintermute" not in capsys.readouterr().out

def test_settle_posts_in_the_same_run_without_waiting(tmp_path, monkeypatch, capsys, reg):
    make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False); capsys.readouterr()
    t0 = time.time(); r = make(tmp_path, monkeypatch, reg, ["dd"], window=60).run_once(60, settle=True)
    assert r["sent"]["alerts"] == 1 and time.time() - t0 < 10 and "$2.5M USDC → Binance" in capsys.readouterr().out

def test_hourly_cap_persists_across_runs(tmp_path, monkeypatch, capsys, reg):
    make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False)
    st = State(str(tmp_path / "state.db"))
    for _ in range(12): st.add_post_time("alert")
    st.close(); capsys.readouterr()
    r = make(tmp_path, monkeypatch, reg, ["ee"], window=0).run_once(60, settle=False)
    assert r["sent"]["alerts"] == 0 and r["pending"] == 1                                 # held by the cap, kept for a later run

def test_digest_sent_once_per_day_across_runs(tmp_path, monkeypatch, capsys, reg):
    make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False)
    yday = (datetime.datetime.now(datetime.timezone.utc).date() - datetime.timedelta(days=1)).isoformat()
    st = State(str(tmp_path / "state.db")); st.set("digest:last", yday); st.close(); capsys.readouterr()
    r = make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False)
    assert r["sent"]["digest"] and "MM digest" in capsys.readouterr().out
    r = make(tmp_path, monkeypatch, reg, []).run_once(60, settle=False)
    assert not r["sent"]["digest"]

def test_time_budget_stops_polling(tmp_path, monkeypatch, reg):
    eng = make(tmp_path, monkeypatch, reg, [])
    r = eng.run_once(31, settle=False)           # timer = max(1, 31-30) -> fires almost immediately; run still finishes and persists state
    assert r["run"] == 1 and State(str(tmp_path / "state.db")).get("run:count") == 1
