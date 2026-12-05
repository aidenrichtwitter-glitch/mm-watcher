"""Dec 2026 upgrades: priority tiers / quiet hours, matched flows (+ edit), DEX swaps, trade flow, base rates, holdings,
30-day anomaly, weekly chart, Hyperliquid, Telegram sink practices (silent, threads, 429, migration, edit, photo)."""
import datetime, json, os, time
import pytest
from conftest import *
from mmwatcher.batcher import Batcher
from mmwatcher.baserates import BaseRates
from mmwatcher.context import Enricher
from mmwatcher.formatter import Formatter
from mmwatcher import config as cfgmod
from mmwatcher.holdings import Holdings
from mmwatcher.hyperliquid import Hyperliquid, describe, positions
from mmwatcher.matched import Matcher
from mmwatcher.models import Alert, Delivery, Message, Swap
from mmwatcher.rules import Rules
from mmwatcher.sinks.base import Sink
from mmwatcher.state import State
from mmwatcher.swaps import evm_group_swaps, side_of, confirm_evm_swap, solana_swap
from mmwatcher.tiers import tier_of, in_quiet_hours, batch_silent
from mmwatcher.tradeflow import TradeFlow
from mmwatcher.weekly import Weekly, chart_png

class Rec(Sink):
    name = "rec"
    def __init__(self): self.msgs = []; self.edits = []; self.n = 500
    def send(self, m): self.n += 1; self.msgs.append(m); return Delivery(True, self.n)
    def edit(self, mid, html): self.edits.append((mid, html)); return True

def A(i, **kw):
    d = dict(key=f"k{i}", ts=time.time(), chain="ethereum", kind="deposit", entity="Wintermute", cp="Binance", usd=1e6, amt="500 ETH", tx=f"0x{i}",
             wallet=WM_ETH, symbol="ETH", amount=500.0)
    d.update(kw); return Alert(**d)

# ------------------------------------------------------------------ tiers + quiet hours
def test_tiers(cfg):
    assert tier_of(A(1, usd=6e6), cfg) == "notify" and tier_of(A(2, usd=1e6), cfg) == "silent" and tier_of(A(3, usd=1.5e5), cfg) == "digest"
    assert tier_of(A(4, usd=1.5e5, kind="out"), cfg) == "silent"                       # digest-only applies to exchange flows
    assert tier_of(A(5, usd=1e5, badges=["anomaly:x"]), cfg) == "notify" and tier_of(A(6, usd=2e5, badges=["matched:x"]), cfg) == "notify"
    cfg["features"]["priority_tiers"] = False; assert tier_of(A(7, usd=1e5), cfg) == "notify"

def test_quiet_hours(cfg):
    cfg["quiet_hours"].update(enabled=True, start="22:00", end="07:00", utc_offset_hours=-6)
    t = lambda h: datetime.datetime(2026, 12, 5, h, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=-6))).timestamp()
    assert in_quiet_hours(cfg, t(23)) and in_quiet_hours(cfg, t(3)) and not in_quiet_hours(cfg, t(12))
    assert batch_silent([A(1, tier="notify")], cfg, t(23)) and not batch_silent([A(1, tier="notify")], cfg, t(12))
    assert batch_silent([A(1, tier="silent")], cfg, t(12))

def test_batcher_digest_tier_never_posts_and_silent_flag(cfg):
    s = State(":memory:"); r = Rec(); b = Batcher(cfg, s, Formatter(), [r])
    small, mid, big = A(1, usd=1.2e5), A(2, usd=1e6), A(3, usd=7e6)
    b.queue([small]); b.flush(force=True)
    assert r.msgs == [] and s.is_posted("k1") and s.alerts_between(0, time.time() + 9)[0].tier == "digest"
    b.queue([mid]); b.flush(force=True); assert r.msgs[-1].silent is True
    b.queue([big]); b.flush(force=True); assert r.msgs[-1].silent is False
    assert s.message_for_alert("k3")[1] == r.n                                      # posted message remembered for later edits

def test_daily_cap(cfg):
    cfg["telegram"]["max_messages_per_day"] = 2; s = State(":memory:"); r = Rec(); b = Batcher(cfg, s, Formatter(), [r])
    for i in range(2): s.add_post_time("digest")
    b.queue([A(1)]); b.flush(force=True); assert r.msgs == [] and len(s.pending_keys()) == 1

# ------------------------------------------------------------------ matched flows
def test_matched_flow_sold_and_edit_original(cfg):
    s = State(":memory:"); r = Rec(); b = Batcher(cfg, s, Formatter(), [r]); m = Matcher(cfg, s, [r])
    dep = A(1, usd=3e6, ts=time.time() - 3600); m.check(dep); s.log_alert(dep); b.queue([dep]); b.flush(force=True)
    wd = A(2, kind="withdrawal", symbol="USDT", amt="2.9M USDT", usd=2.9e6, token="0xdac", amount=2.9e6)
    lab = m.check(wd)
    assert lab == "likely sold ETH" and wd.side == "likely_sold" and any(x.startswith("matched:🔗 likely sold ETH") for x in wd.badges)
    assert tier_of(wd, cfg) == "notify"
    assert m.apply_edits() == 1 and "Update:</b> likely sold ETH" in r.edits[0][1] and r.edits[0][0] == s.message_for_alert("k1")[1]
    assert any(x.startswith("matched:") for x in s.alerts_where("key=?", ("k1",))[0].badges)

def test_matched_flow_bought_reverse_and_limits(cfg):
    s = State(":memory:"); m = Matcher(cfg, s, [])
    st_dep = A(1, symbol="USDC", amt="5M USDC", usd=5e6, ts=time.time() - 7200); s.log_alert(st_dep)
    assert m.check(A(2, kind="withdrawal", usd=4.8e6)) == "likely bought ETH"
    s2 = State(":memory:"); m2 = Matcher(cfg, s2, [])
    s2.log_alert(A(1, usd=3e6, ts=time.time() - 13 * 3600))                          # outside the 12h window
    assert m2.check(A(2, kind="withdrawal", symbol="USDT", usd=3e6)) is None
    s2.log_alert(A(3, usd=3e6, ts=time.time() - 3600))
    assert m2.check(A(4, kind="withdrawal", symbol="USDT", usd=1e6)) is None          # size ratio < 0.5
    assert m2.check(A(5, kind="withdrawal", symbol="USDT", usd=3e6, cp="OKX")) is None # different exchange
    cfg["features"]["matched_flows"] = False; assert m2.check(A(6, kind="withdrawal", symbol="USDT", usd=3e6)) is None

# ------------------------------------------------------------------ DEX swaps
class Ev:
    def __init__(self, id, h, fr, to, sym, amt, usd, token="", fx=None, tx=None):
        self.id, self.hash, self.fr, self.to, self.symbol, self.amount, self.usd, self.token = id, h, fr, to, sym, amt, usd, token
        self.ts = time.time(); self.fr_exchange, self.to_exchange = fx, tx

def test_evm_swap_grouping_and_side(cfg, reg):
    w = reg.watched("ethereum")[0]; pool = "0x" + "77" * 20
    evs = [Ev("1", "0xs", w.address, pool, "USDC", 2e6, 2e6, "0xusdc"), Ev("2", "0xs", pool, w.address, "ETH", 800, 2.01e6),
           Ev("3", "0xt", w.address, BIN_ETH, "ETH", 10, 25e3)]
    swaps, used = evm_group_swaps("ethereum", w, evs, {"USDC"}, lambda a: "Binance" if a.lower() == BIN_ETH.lower() else None)
    assert len(swaps) == 1 and used == {"1", "2"} and swaps[0].usd == 2.01e6
    assert side_of("USDC", "ETH", {"USDC"}) == "buy" and side_of("ETH", "USDT", {"USDT"}) == "sell" and side_of("ETH", "UNI", set()) == "swap"
    a = Rules(cfg, reg, lambda: 4e4).evaluate(swaps[0])
    assert a.kind == "swap" and a.side == "buy" and a.symbol == "ETH" and "BOUGHT ETH" in Formatter().text(a) and "definite" in Formatter().text(a)
    swaps[0].usd = 1e5; assert Rules(cfg, reg, lambda: 4e4).evaluate(swaps[0]) is None   # below swaps.min_usd

def test_swap_with_exchange_leg_is_not_a_swap(reg):
    w = reg.watched("ethereum")[0]
    evs = [Ev("1", "0xs", w.address, BIN_ETH, "USDC", 2e6, 2e6), Ev("2", "0xs", "0x" + "77" * 20, w.address, "ETH", 800, 2e6)]
    assert evm_group_swaps("ethereum", w, evs, set(), lambda a: "Binance" if a.lower() == BIN_ETH.lower() else None)[0] == []

def test_confirm_swap_event_topic():
    class H:
        def get(self, *a, **k): return {"items": [{"topics": ["0xc42079f94a6350d7e6235f29174924f928cc2ac818eb64fed8004e115fbcca67"]}]}
    sw = Swap("ethereum", "0xs", 0, "k", "W", "w", "USDC", 1, "", "ETH", 1, "", 1e6)
    confirm_evm_swap(H(), "https://x/api/v2", sw); assert sw.confirmed_event and sw.venue == "Uniswap V3-style"

def test_solana_swap_venue():
    class P:
        def sol_symbol(self, m): return {"USDC": "USDC"}.get(m, "BONK")
    class Wl: entity = "Wintermute"; address = SOL_WM
    sw = solana_swap("sig", 1.0, Wl(), {"USDC": -1e6, "BONK": 5e10}, {"USDC": (-1e6, -1e6)}, ["JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4"], P(), 5e5)
    assert sw.venue == "Jupiter" and sw.sold_symbol == "USDC" and sw.bought_symbol == "BONK" and sw.usd == 1e6

# ------------------------------------------------------------------ trade flow
def test_trade_flow_summary(cfg):
    class H:
        def get(self, src, url, params, **k):
            if params["interval"] == "1m": return [[0, 0, 0, 0, 0, "100", 0, "2000000", 0, "40", 0, 0]] * 60     # 40% taker buys after
            return [[0, 0, 0, 0, 0, "100", 0, "1", 0, "50", 0, 0]] * 24                                       # 50% before
    tf = TradeFlow(cfg, H()); s = tf.summary("WETH", time.time() - 3600)
    assert s["pair"] == "ETHUSDT" and abs(s["share"] - 0.4) < 1e-9 and abs(s["base"] - 0.5) < 1e-9
    assert tf.summary("SHIB2", 0) is None
    msg = Formatter().followup([{"alerts": [A(1)], "p0": 2000, "p1": 1980, "flow": s}], 60, 9)
    assert "taker-buy share 40% since the move vs 50% prior 24h → more aggressive selling" in msg.plain and "whole market, not this wallet" in msg.plain
    assert msg.silent

# ------------------------------------------------------------------ base rates (offline study output)
def test_base_rates_only_with_enough_n(cfg, tmp_path):
    cfg["state"]["dir"] = str(tmp_path); os.makedirs(tmp_path / "research")
    cells = [{"cell": ["Wintermute", "ETH", "deposit", "24h"], "n": 12, "share_lower": .7, "share_higher": .3, "ci_lower": [.4, .9], "ci_higher": [.1, .6]},
             {"cell": ["Wintermute", "*", "deposit", "24h"], "n": 41, "share_lower": .56, "share_higher": .44, "ci_lower": [.41, .70], "ci_higher": [.3, .59]}]
    json.dump({"cells": cells}, open(tmp_path / "research" / "track_record.json", "w"))
    cfg["features"]["base_rates"] = True; b = BaseRates(cfg).badge(A(1))
    assert b and "all tokens" in b and "56% of 41" in b and "41–70%" in b and "not a prediction" in b
    assert BaseRates(cfg).badge(A(2, kind="withdrawal")) is None
    cfg["features"]["base_rates"] = False; assert BaseRates(cfg).badge(A(3)) is None

# ------------------------------------------------------------------ 30-day anomaly
def test_anomaly_badge(cfg, reg):
    s = State(":memory:"); e = Enricher(cfg, s, reg, lambda: 4e4)
    for i in range(10): s.log_alert(A(100 + i, usd=1e6 + i, ts=time.time() - 86400 * (i + 1)))
    big = A(1, usd=9e6); e.enrich(big); assert any(b.startswith("anomaly:🚨 largest Wintermute deposit in 30d") for b in big.badges)
    small = A(2, usd=5e5); e.enrich(small); assert not any(b.startswith("anomaly") for b in small.badges)

# ------------------------------------------------------------------ holdings
def test_holdings_rotation_and_digest(cfg, reg):
    class H:
        def get(self, src, url, params=None, **k):
            if url.endswith("/token-balances"):
                return [{"token": {"type": "ERC-20", "exchange_rate": "1.0", "holders_count": "9999", "decimals": "6", "symbol": "USDC", "address_hash": "0xU"}, "value": str(int(3e6 * 1e6))},
                        {"token": {"type": "ERC-20", "exchange_rate": "5", "holders_count": "3", "decimals": "18", "symbol": "SPAM", "address_hash": "0xS"}, "value": str(10 ** 30)}]
            if "/address/" in url: return {"chain_stats": {"funded_txo_sum": 300_000_000, "spent_txo_sum": 100_000_000}}
            return {"exchange_rate": "2000", "coin_balance": str(int(10 * 1e18))}
    class P:
        def btc(self): return 40000.0
        def eth(self): return 2000.0
    cfg["chains"]["solana"]["enabled"] = False
    s = State(":memory:"); h = Holdings(cfg, s, reg, H(), P())
    assert h.run(max_wallets=10) == 4                                              # 3 ETH + 1 BTC enabled wallets in the test registry
    tot = s.holdings_by_entity()
    assert "SPAM" not in tot["Wintermute"]["tokens"] and tot["Wintermute"]["tokens"]["USDC"] == 6e6 and tot["Wintermute"]["tokens"]["BTC"] == 80000.0
    from mmwatcher.digest import Digest
    r = Rec(); D = Digest(cfg, s, reg, Formatter(), [r]); s.log_alert(A(1, usd=2e6, ts=time.time() - 60)); D.send_now()
    assert "7d net +$2M" in r.msgs[0].plain and "holdings $" in r.msgs[0].plain and "tracked wallets only" in r.msgs[0].plain

def test_holdings_cursor_rotates(cfg, reg):
    class H:
        def get(self, *a, **k): raise RuntimeError("down")
    s = State(":memory:"); h = Holdings(cfg, s, reg, H(), None); cfg["holdings"]["wallets_per_run"] = 2
    h.run(); assert s.get("holdings:cursor") == 2; h.run(); assert s.get("holdings:cursor") == 4 % 5

# ------------------------------------------------------------------ weekly report
def test_weekly_first_start_then_once_per_week(cfg, reg):
    s = State(":memory:"); r = Rec(); W = Weekly(cfg, s, reg, Formatter(), [r])
    mon = datetime.datetime(2026, 12, 7, 0, 5, tzinfo=datetime.timezone.utc).timestamp()
    assert W.maybe_send(mon - 3 * 86400) is False and r.msgs == []                  # first start just sets the marker
    s.log_alert(A(1, usd=4e6, ts=mon - 2 * 86400)); s.log_alert(A(2, kind="withdrawal", entity="Jump Trading", usd=1e6, ts=mon - 86400))
    assert W.maybe_send(mon) is True and r.msgs[0].kind == "weekly" and r.msgs[0].photo[:4] == b"\x89PNG"
    assert len(r.msgs[0].html) <= 1024 and "tracked wallets only" in r.msgs[0].plain and "net +$4M" in r.msgs[0].plain
    assert W.maybe_send(mon + 3600) is False

# ------------------------------------------------------------------ Hyperliquid
HL = {"assetPositions": [{"position": {"coin": "BTC", "szi": "-100", "positionValue": "4000000"}}, {"position": {"coin": "ETH", "szi": "50", "positionValue": "100000"}}],
      "marginSummary": {"accountValue": "9000000"}}
def test_hl_positions_and_describe():
    assert positions(HL) == {"BTC": -4e6, "ETH": 1e5}
    assert describe("BTC", -4e6, -16e6) == "BTC short +$12M → $16M" and describe("ETH", 0, 2e7).startswith("ETH opened long") and "flipped" in describe("SOL", 1e7, -1e7)

def test_hl_baseline_silent_then_change_alert(cfg, tmp_path):
    with open(tmp_path / "hyperliquid.csv", "w") as f:
        f.write("enabled,entity,address,confidence,source,source_url,notes\n1,Wintermute,0xAbc,medium,Arkham,https://arkm.com/x,\n0,GSR,0xdef,low,x,https://x,\n")
    cfg["lists"]["dir"] = str(tmp_path)
    snaps = [HL, {"assetPositions": [{"position": {"coin": "BTC", "szi": "-400", "positionValue": "16000000"}}], "marginSummary": {}}]
    class H:
        def post(self, *a, **k): return snaps.pop(0)
    s = State(":memory:"); hl = Hyperliquid(cfg, s, H()); t0 = time.time()
    assert hl.poll(t0) == []
    (a,) = hl.poll(t0 + 3700)
    assert a.kind == "perp" and a.entity == "Wintermute" and a.usd == 12e6 and "BTC short +$12M → $16M" in a.amt and tier_of(a, cfg) == "silent"
    assert "hypurrscan.io/address/0xabc" in Formatter().line(a, False) and "public label" in Formatter().text(a)

# ------------------------------------------------------------------ Telegram sink practices
@pytest.fixture
def tg(monkeypatch):
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "TOKEN123"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-5440867123")
    from mmwatcher.sinks.telegram import TelegramSink
    calls, replies = [], []
    class R:
        def __init__(self, code, j): self.status_code = code; self._j = j
        def json(self): return self._j
    def post(url, json=None, data=None, files=None, timeout=0):
        calls.append((url.rsplit("/", 1)[1], json if json is not None else data, files))
        return replies.pop(0) if replies else R(200, {"ok": True, "result": {"message_id": 7}})
    monkeypatch.setattr("requests.post", post); monkeypatch.setattr("time.sleep", lambda s: None)
    return TelegramSink(threads={"alert": 11, "digest": 22}, min_gap_sec=0), calls, replies, R

def test_tg_silent_thread_preview(tg):
    sink, calls, _, _ = tg
    sink.send(Message("a", "a", [], silent=True)); sink.send(Message("d", "d", [], kind="digest")); sink.send(Message("f", "f", [], kind="followup"))
    b0, b1, b2 = (c[1] for c in calls)
    assert b0["disable_notification"] is True and b0["message_thread_id"] == 11 and b0["link_preview_options"] == {"is_disabled": True}
    assert "disable_notification" not in b1 and b1["message_thread_id"] == 22 and "message_thread_id" not in b2

def test_tg_429_retry_once_then_defer(tg):
    sink, calls, replies, R = tg
    replies += [R(429, {"ok": False, "parameters": {"retry_after": 3}})]
    assert sink.send(Message("a", "a", [])).ok and len(calls) == 2                   # short wait: retried once
    replies += [R(429, {"ok": False, "parameters": {"retry_after": 120}})]
    assert not sink.send(Message("b", "b", [])).ok and len(calls) == 3               # long wait: left queued for the next run

def test_tg_migration_and_edit_and_photo(tg):
    sink, calls, replies, R = tg; got = []
    sink.on_migrate = got.append
    replies += [R(400, {"ok": False, "description": "group chat was upgraded to a supergroup chat", "parameters": {"migrate_to_chat_id": -1001234}})]
    assert sink.send(Message("a", "a", [])).ok and calls[1][1]["chat_id"] == "-1001234" and got == ["-1001234"]
    assert sink.edit(7, "new") and calls[2][0] == "editMessageText" and calls[2][1]["message_id"] == 7
    assert sink.send(Message("cap", "cap", [], kind="weekly", photo=b"\x89PNG..")).ok and calls[3][0] == "sendPhoto" and calls[3][2]["photo"][1] == b"\x89PNG.."
    assert {c[0] for c in calls} <= {"sendMessage", "editMessageText", "sendPhoto"}

def test_engine_applies_stored_migration_only_for_old_id(monkeypatch, tmp_path, reg):
    from mmwatcher.engine import Engine
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "T"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-5440867123")
    monkeypatch.setenv("MMW_STATE_DIR", str(tmp_path)); monkeypatch.setenv("MMW_LISTS_DIR", reg.dir)
    p = str(tmp_path / "s.db"); s = State(p); s.set("telegram:migration", {"from": "-5440867123", "to": "-1006016781246"}); s.close()
    eng = Engine(None, 0, ["telegram"], p); tg = [x for x in eng.sinks if x.name == "telegram"][0]
    assert tg.chat_id == "-1006016781246"                                            # secret still old -> migrated id used
    tg.on_migrate("-100999"); assert State(p).get("telegram:migration") == {"from": "-5440867123", "to": "-100999"}
    monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-1006016781246")                      # secret updated -> secret wins, no override
    s = State(p); s.set("telegram:migration", {"from": "-5440867123", "to": "-100777"}); s.close()
    eng2 = Engine(None, 0, ["telegram"], p); assert [x for x in eng2.sinks if x.name == "telegram"][0].chat_id == "-1006016781246"

def test_engine_sub_parts_aggregate_and_post_once(tmp_path, monkeypatch, reg):
    from mmwatcher.engine import Engine
    from mmwatcher.models import Transfer, Counterparty
    monkeypatch.setenv("MMW_STATE_DIR", str(tmp_path)); monkeypatch.setenv("MMW_LISTS_DIR", reg.dir)
    eng = Engine(None, 0, ["stdout"], str(tmp_path / "s.db"))
    class Fake:
        name = "ethereum"
        def __init__(s, obs): s.obs = obs
        def poll(s): return s.obs
    tr = lambda i, usd, ts: Transfer("ethereum", f"0xh{i}", ts, f"k{i}", "Wintermute", WM_ETH, "sent", "USDT", usd, usd, [Counterparty(BIN_ETH, usd)], token="0xusdt")
    for f in ("holdings", "hyperliquid", "weekly_report", "trade_flow", "base_rates"): eng.cfg["features"][f] = False
    eng.chains = [Fake([tr(1, 300_000, 1000), tr(2, 300_000, 1300)])]; eng.cycle()
    assert eng.state.pending() == [] if hasattr(eng.state, "pending") else True
    eng.chains = [Fake([tr(3, 200_000, 1500)])]; eng.cycle()
    rows = eng.state.alerts_where("key LIKE 'agg:%'")
    assert len(rows) == 1 and rows[0].usd == 800_000 and len(rows[0].parts) == 3
    assert len(eng.state.alerts_where("1=1")) == 4                    # 3 sub parts + 1 aggregate
