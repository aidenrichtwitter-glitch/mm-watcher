"""Offline end-to-end smoke test: fake chain -> rules -> batcher -> stdout sink, baseline semantics, and config/env handling."""
import os
from conftest import *
from mmwatcher import config as cfgmod
from mmwatcher.chains.base import Chain
from mmwatcher.engine import Engine
from mmwatcher.models import Counterparty, Transfer

def test_env_overrides(monkeypatch):
    monkeypatch.setenv("MMW_SINKS", "stdout"); monkeypatch.setenv("HELIUS_API_KEY", "abc"); monkeypatch.setenv("MMW_CHAINS", "bitcoin")
    c = cfgmod.load("/nonexistent")
    assert c["sinks"] == [{"type": "stdout"}] and "abc" in c["chains"]["solana"]["rpc_url"] and c["chains"]["bitcoin"]["enabled"] and not c["chains"]["ethereum"]["enabled"]

def test_defaults_match_v1():
    c = cfgmod.load("/nonexistent"); t = c["thresholds"]
    assert (c["poll_interval_sec"], t["exchange_flow_usd"], t["other_transfer_usd"], t["binance_btc_move_usd"]) == (90, 700_000, 1_000_000, 5_000_000)
    assert t["binance_btc_hot_internal_alerts"] is False and c["batching"]["window_sec"] == 120 and c["batching"]["max_messages_per_hour"] == 12

def test_engine_cycle_with_fake_chain(tmp_path, monkeypatch, capsys, reg):
    monkeypatch.setenv("MMW_STATE_DIR", str(tmp_path)); monkeypatch.setenv("MMW_SINKS", "stdout")
    monkeypatch.setenv("MMW_LISTS_DIR", reg.dir)
    eng = Engine(None, 0, ["stdout"], ":memory:")
    for f in ("holdings", "hyperliquid", "weekly_report"): eng.cfg["features"][f] = False
    class Fake(Chain):
        name = "ethereum"
        def poll(self):
            import time
            return [Transfer("ethereum", "0xtx", time.time(), "fk1", "Wintermute", WM_ETH, "sent", "USDC", 2.5e6, 2.5e6, [Counterparty(BIN_ETH, 2.5e6)])]
    eng.chains = [Fake(eng.ctx)]
    eng.cycle(); eng.cycle()                       # same observation twice -> still one alert (dedupe)
    eng.batcher.flush(force=True)
    out = capsys.readouterr().out
    assert out.count("Wintermute → Binance: 2.5M USDC ($2.5M) on Ethereum") == 1
    assert eng.write_health()["cycles"] == 2
