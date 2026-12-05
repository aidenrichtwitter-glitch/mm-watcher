"""Tests for the message features: bursts, chart links, net-flow line, size/dormancy context, follow-ups, daily digest."""
import datetime, time
import pytest
from conftest import *
from mmwatcher import config as cfgmod
from mmwatcher.batcher import Batcher
from mmwatcher.context import Enricher
from mmwatcher.digest import Digest
from mmwatcher.followups import FollowUps
from mmwatcher.formatter import Formatter
from mmwatcher.models import Alert, Delivery, Transfer, Counterparty, UtxoTx
from mmwatcher.state import State

ALL = {"group_bursts": True, "chart_links": True, "size_context": True, "dormancy_context": True, "net_flow_line": True,
       "entity_emoji": True, "hashtags": True, "entity_emoji_map": {"Wintermute": "🧊"}}
def A(i=1, kind="withdrawal", usd=150_000, ts=None, **kw):
    d = dict(key=f"k{i}", ts=ts or time.time(), chain="solana", kind=kind, entity="Wintermute", cp="Bybit", usd=usd, amt="1K XYZ", tx=f"sig{i}",
             wallet="W1", symbol="XYZ", token="MINT1", amount=1000)
    d.update(kw); return Alert(**d)

class Rec:
    name = "rec"; required = True
    def __init__(self, ids=True): self.msgs = []; self.n = 500; self.ids = ids
    def send(self, m):
        self.msgs.append(m); self.n += 1; return Delivery(True, self.n if self.ids else None)

# ------------------------------------------------------------------ (1) burst grouping
def test_burst_grouped_into_one_line_with_numbered_links():
    f = Formatter(ALL); m = f.message([A(i, usd=100_000 + i * 10_000) for i in range(1, 6)])
    lines = m.plain.split("\n")
    assert len(lines) == 2                                     # header + ONE grouped line
    assert "5 transfers" in lines[1] and "$650K total" in lines[1] and "(largest $150K)" in lines[1]
    for n in "¹²³⁴⁵": assert f"tx{n}" in lines[1]
    assert m.html.count("<a href=") == 6                       # 5 numbered tx links + 1 chart link
    assert 'tx¹</a>' in m.html and 'tx⁵</a>' in m.html
def test_grouping_keeps_different_directions_and_exchanges_apart():
    f = Formatter(ALL); m = f.message([A(1), A(2, kind="deposit"), A(3, cp="Kraken"), A(4)])
    assert len(m.plain.split("\n")) == 1 + 3                   # header + 3 groups
def test_grouping_off_gives_one_line_per_alert():
    f = Formatter({**ALL, "group_bursts": False}); assert len(f.message([A(1), A(2)]).plain.split("\n")) == 3
def test_tx_links_capped_with_more_marker():
    f = Formatter({**ALL, "max_tx_links": 3}); out = f.group_line([A(i) for i in range(1, 8)], html=False)
    assert "tx³" in out and "tx⁴" not in out and "+4 more" in out
def test_single_alert_line_keeps_short_tx_link():
    assert Formatter(ALL).line(A(1)).endswith('<a href="https://solscan.io/tx/sig1">tx</a>')

# ------------------------------------------------------------------ (2) chart links
def test_chart_links_token_major_and_stable():
    f = Formatter(ALL)
    assert f.chart_url(A()) == "https://dexscreener.com/solana/MINT1"
    assert f.chart_url(A(chain="bitcoin", symbol="BTC", token="")) == "https://www.tradingview.com/symbols/BTCUSD/"
    assert f.chart_url(A(chain="ethereum", symbol="ETH", token="")) == "https://www.tradingview.com/symbols/ETHUSD/"
    assert f.chart_url(A(chain="ethereum", symbol="USDC", token="0xa0b8")) is None            # stablecoins: no chart
    assert f.chart_url(A(symbol="")) is None
    assert Formatter({**ALL, "chart_links": False}).chart_url(A()) is None
def test_chart_link_is_short_labelled_in_html_and_plain():
    f = Formatter(ALL); assert '<a href="https://dexscreener.com/solana/MINT1">📈</a>' in f.line(A()) and "📈 https://dexscreener" in f.line(A(), False)

# ------------------------------------------------------------------ (3) net-flow line
def test_net_flow_line_text_and_direction():
    f = Formatter(ALL)
    s = f.net_flow_line("Wintermute", 10.4e6, 19.6e6, html=False)
    assert s == "🧊 Wintermute · 1h net exchange flow: −$9.2M (deposits $10.4M · withdrawals $19.6M) · coins leaving exchanges (guess: accumulating)"
    assert "coins entering exchanges" in f.net_flow_line("X", 5e6, 1e6, False) and "roughly balanced" in f.net_flow_line("X", 5e6, 5.1e6, False)
    assert f.net_flow_line("X", 0, 0) is None and Formatter({**ALL, "net_flow_line": False}).net_flow_line("X", 1, 1) is None
def test_net_flow_appended_once_per_entity_and_uses_sqlite_history(cfg):
    s = State(":memory:"); rec = Rec()
    b = Batcher(cfg, s, Formatter(cfgmod.formatter_opts(cfg)), [rec])
    now = time.time()
    b.queue([A(1, kind="deposit", usd=4e6, ts=now - 600), A(2, kind="withdrawal", usd=1e6, ts=now - 300), A(3, kind="out", usd=2e6, ts=now - 100)])
    assert s.flow_sums("Wintermute", now - 3600, now + 60) == (4e6, 1e6)
    b.flush(force=True); plain = rec.msgs[0].plain
    assert plain.count("Wintermute 1h:") == 1 and "+$3M net (entering exchanges)" in plain
def test_net_flow_ignores_events_older_than_window(cfg):
    s = State(":memory:"); now = time.time()
    s.log_alert(A(1, kind="deposit", usd=9e6, ts=now - 2 * 3600)); assert s.flow_sums("Wintermute", now - 3600, now) == (0.0, 0.0)

# ------------------------------------------------------------------ (4)+(5) size vs median, dormancy
def seed(s, n, usd=100_000, wallet="W1", now=None, spacing=3600):
    now = now or time.time()
    for i in range(n): s.history_add(wallet, f"h{i}", now - (i + 1) * spacing, "solana", "Wintermute", usd)
def mkenr(cfg, s): return Enricher(cfg, s, None, lambda: 44000.0)
def test_size_multiple_needs_ten_prior_transfers(cfg):
    s = State(":memory:"); seed(s, 9); a = A(usd=1_400_000); mkenr(cfg, s).enrich(a); assert a.size_mult == 0
    seed(s, 11); b = A(usd=1_400_000); mkenr(cfg, s).enrich(b); assert b.size_mult == 14.0
def test_size_uses_only_last_7_days_and_excludes_itself(cfg):
    s = State(":memory:"); now = time.time(); seed(s, 12, spacing=86400 * 1.0, now=now)          # only 7 of 12 inside 7d
    a = A(usd=500_000, ts=now); mkenr(cfg, s).enrich(a); assert a.size_mult == 0                # 7 < 10 samples
    s.history_add("W1", a.key, now, "solana", "Wintermute", 500_000); seed(s, 12, wallet="W2")
    c = A(usd=500_000, key="kk", wallet="W2"); mkenr(cfg, s).enrich(c); assert c.size_mult == 5.0
def test_size_context_text_and_fire_marker():
    f = Formatter(ALL)
    assert "· 🔥 14× median (7d)" in f.text(A(size_mult=14.2)) and "· 3.5× median (7d)" in f.text(A(size_mult=3.5)) and "median" not in f.text(A())
    assert "median" not in Formatter({**ALL, "size_context": False}).text(A(size_mult=14))
def test_dormancy_detected_from_history(cfg):
    s = State(":memory:"); now = time.time(); s.history_add("W1", "old", now - 10 * 86400 - 100, "solana", "Wintermute", 50_000)
    a = A(ts=now); mkenr(cfg, s).enrich(a); assert a.dormant_days == 10
    s.history_add("W1", "recent", now - 3600, "solana", "Wintermute", 50_000); b = A(2, ts=now); mkenr(cfg, s).enrich(b); assert b.dormant_days == 0
def test_dormancy_omitted_without_history_and_when_flag_off(cfg):
    s = State(":memory:"); a = A(); mkenr(cfg, s).enrich(a); assert a.dormant_days == 0
    cfg["features"]["dormancy_context"] = False; s.history_add("W1", "old", time.time() - 30 * 86400, "solana", "W", 50_000)
    b = A(2); mkenr(cfg, s).enrich(b); assert b.dormant_days == 0
def test_dormancy_text():
    assert "· 💤 first move in 10d" in Formatter(ALL).text(A(dormant_days=10))
def test_history_records_only_at_or_above_min_usd(cfg, reg):
    s = State(":memory:"); e = Enricher(cfg, s, reg, lambda: 44000.0)
    mk = lambda k, usd: Transfer("ethereum", "0x1", time.time(), k, "Wintermute", WM_ETH, "sent", "USDC", usd, usd, [Counterparty(BIN_ETH, usd)])
    e.record(mk("a", 5_000)); e.record(mk("b", 20_000)); assert s.history_values(WM_ETH, 0, time.time() + 1) == [20_000]
def test_btc_history_from_utxo_uses_non_change_outputs(cfg, reg):
    s = State(":memory:"); e = Enricher(cfg, s, reg, lambda: 44000.0)
    e.record(UtxoTx("t1", time.time(), {WM_BTC: 100 * 10 ** 8}, {BIN_HOT: 60 * 10 ** 8, WM_BTC: 39 * 10 ** 8}))
    assert s.history_values(WM_BTC, 0, time.time() + 1) == [pytest.approx(60 * 44000)]
def test_enrichment_skipped_for_binance_moves(cfg):
    s = State(":memory:"); seed(s, 20); a = A(kind="bmove", wallet=""); mkenr(cfg, s).enrich(a); assert a.size_mult == 0

# ------------------------------------------------------------------ (6) price follow-up
class FP:
    def __init__(self, p): self.p = p
    def unit_price_now(self, chain, sym, tok): return self.p
def fu(cfg, price=43_610.0, rec=None):
    s = State(":memory:"); rec = rec or Rec(); f = Formatter(cfgmod.formatter_opts(cfg))
    return s, rec, FollowUps(cfg, s, FP(price), f, [rec])
def BTCA(i=1, **kw):
    d = dict(kind="deposit", usd=5_544_000, chain="bitcoin", symbol="BTC", token="", amount=126, cp="Binance", amt="126 BTC", tx=f"t{i}"); d.update(kw); return A(i, **d)
def test_followup_scheduled_only_for_eligible_alerts(cfg):
    s, rec, F = fu(cfg)
    F.schedule([BTCA(1), A(2, usd=2_000_000, kind="out"), BTCA(3, usd=500_000), BTCA(4, symbol="USDC", token="0xa"), BTCA(5, kind="bmove")], "rec", 77)
    assert [a.key for a, _, _ in s.followups_due(time.time() + 7200)] == ["k1"]
def test_followup_not_due_before_delay_and_reply_goes_to_original_message(cfg):
    s, rec, F = fu(cfg)
    F.schedule([BTCA(1)], "rec", 77)
    assert F.run() == 0 and rec.msgs == []
    assert F.run(force=True) == 1
    m = rec.msgs[0]; assert m.kind == "followup" and m.reply_to == 77
def test_followup_text_percent_change(cfg):
    s, rec, F = fu(cfg); F.schedule([BTCA(1)], "rec", 5); F.run(force=True)
    p = rec.msgs[0].plain
    assert p.startswith("↩️ 1h later · BTC $44,000 → $43,610 (▼0.9%) since 🧊 Wintermute's 126 BTC deposit to Binance https://mempool.space/tx/t1")
    assert "Price move ≠ proof" in p
    assert "$43,610" in p and "Price move ≠ proof" in p
def test_followup_up_flat_and_withdrawal_wording(cfg):
    for price, want in ((60.0, "▲"), (55.56, "flat")):          # alert price = $2M / 36,000 SOL = $55.56
        s, rec, F = fu(cfg, price); F.schedule([A(1, kind="withdrawal", usd=2_000_000, symbol="SOL", token="", amount=36000, amt="36K SOL")], "rec", 9); F.run(force=True)
        assert want in rec.msgs[0].plain and "withdrawal from Bybit" in rec.msgs[0].plain
def test_followup_merges_same_asset_in_one_reply(cfg):
    s, rec, F = fu(cfg); F.schedule([BTCA(1), BTCA(2), BTCA(3)], "rec", 5); F.run(force=True)
    assert len(rec.msgs) == 1 and rec.msgs[0].plain.count("↩️") == 1 and "(+2 more)" in rec.msgs[0].plain
def test_followup_one_reply_per_original_message(cfg):
    s, rec, F = fu(cfg); F.schedule([BTCA(1)], "rec", 5); F.schedule([BTCA(2)], "rec", 6); F.run(force=True)
    assert sorted(m.reply_to for m in rec.msgs) == [5, 6]
def test_followups_have_their_own_hourly_cap(cfg):
    cfg["followups"]["max_per_hour"] = 2; s, rec, F = fu(cfg)
    for i in range(1, 5): F.schedule([BTCA(i)], "rec", i)
    assert F.run(force=True) == 2 and len(s.followups_due(time.time() + 10 ** 9)) == 2
    assert len(s.post_times(3600, "alert")) == 0                      # alert cap untouched
def test_followup_retries_then_gives_up_when_price_unavailable(cfg):
    s, rec, F = fu(cfg, price=None); F.schedule([BTCA(1)], "rec", 5)
    for _ in range(3): F.run(force=True)
    assert rec.msgs == [] and s.followups_due(time.time() + 10 ** 9) == []
def test_followup_disabled_by_flag(cfg):
    cfg["features"]["followups"] = False; s, rec, F = fu(cfg); F.schedule([BTCA(1)], "rec", 5); assert F.run(force=True) == 0 and s.followups_due(time.time() + 10 ** 9) == []
def test_batcher_stores_message_id_and_schedules_followup(cfg):
    s = State(":memory:"); rec = Rec(); f = Formatter(cfgmod.formatter_opts(cfg)); F = FollowUps(cfg, s, FP(1.0), f, [rec])
    b = Batcher(cfg, s, f, [rec], on_posted=F.schedule); b.queue([BTCA(1)]); b.flush(force=True)
    due = s.followups_due(time.time() + 10 ** 9); assert len(due) == 1 and due[0][1] == 501 and due[0][2] == "rec"
def test_no_followup_when_sink_returns_no_message_id(cfg):
    s = State(":memory:"); rec = Rec(ids=False); f = Formatter(cfgmod.formatter_opts(cfg)); F = FollowUps(cfg, s, FP(1.0), f, [rec])
    b = Batcher(cfg, s, f, [rec], on_posted=F.schedule); b.queue([BTCA(1)]); b.flush(force=True); assert s.followups_due(time.time() + 10 ** 9) == []

# ------------------------------------------------------------------ (7) daily digest
def mkdig(cfg, reg):
    s = State(":memory:"); rec = Rec(); return s, rec, Digest(cfg, s, reg, Formatter(cfgmod.formatter_opts(cfg)), [rec])
def utc(h, m=0, d=5): return datetime.datetime(2026, 12, d, h, m, tzinfo=datetime.timezone.utc).timestamp()
def test_digest_contents(cfg, reg):
    s, rec, D = mkdig(cfg, reg); now = utc(0, 0, 5)
    s.log_alert(A(1, kind="deposit", usd=10.4e6, ts=now - 3600)); s.log_alert(A(2, kind="withdrawal", usd=19.6e6, ts=now - 7200, cp="Binance"))
    s.log_alert(A(3, kind="out", usd=2e6, ts=now - 600)); s.log_alert(A(4, kind="bmove", entity="Binance cold → hot", usd=44e6, ts=now - 60))
    s.log_alert(A(5, kind="deposit", usd=1e6, ts=now - 3 * 86400))                                   # older than 24h: excluded
    D.send_now(now); p = rec.msgs[0].plain
    assert rec.msgs[0].kind == "digest" and p.startswith("📊 MM digest · 24h to 6 PM CST · Dec 4")
    assert "🧊 Wintermute: deposits $10.4M · withdrawals $19.6M · net −$9.2M (3 moves)" in p
    assert "Binance BTC wallet moves: 1 (largest $44M)" in p and "Largest:" in p
    assert "Quiet (no alerts): Jump Trading" in p
def test_digest_empty_day_message(cfg, reg):
    s, rec, D = mkdig(cfg, reg); D.send_now(utc(0)); assert "No market-maker moves" in rec.msgs[0].plain
def test_digest_sent_once_at_boundary_not_on_first_start(cfg, reg):
    s, rec, D = mkdig(cfg, reg)
    assert D.maybe_send(utc(1, 0, 5)) is False and rec.msgs == []        # first start after the boundary: no stale digest
    assert D.maybe_send(utc(23, 0, 5)) is False                           # before next boundary
    assert D.maybe_send(utc(0, 1, 6)) is True and len(rec.msgs) == 1       # next 00:00 UTC (6 PM CST)
    assert D.maybe_send(utc(5, 0, 6)) is False and len(rec.msgs) == 1      # not twice the same day
def test_digest_first_start_before_boundary_sends_at_boundary(cfg, reg):
    cfg["digest"]["hour_utc"] = 12; s, rec, D = mkdig(cfg, reg)
    assert D.maybe_send(utc(8)) is False and D.maybe_send(utc(12, 5)) is True
def test_digest_failed_send_retries(cfg, reg):
    s, rec, D = mkdig(cfg, reg); D.maybe_send(utc(1, 0, 5)); rec.send = lambda m: Delivery(False)
    assert D.maybe_send(utc(0, 1, 6)) is False and s.get("digest:last") == "2026-12-05"
def test_digest_counts_separately_from_alert_cap(cfg, reg):
    s, rec, D = mkdig(cfg, reg); D.send_now(utc(0)); assert len(s.post_times(3600, "alert")) == 0
def test_digest_disabled_by_flag(cfg, reg):
    cfg["features"]["daily_digest"] = False; s, rec, D = mkdig(cfg, reg); assert D.maybe_send(utc(0, 1, 6)) is False
def test_digest_top_entities_limit(cfg, reg):
    cfg["digest"]["top_entities"] = 1; s, rec, D = mkdig(cfg, reg); now = utc(0)
    s.log_alert(A(1, kind="deposit", usd=5e6, ts=now - 10)); s.log_alert(A(2, kind="deposit", entity="Jump Trading", usd=1e6, ts=now - 10))
    D.send_now(now); assert "+1 more entities" in rec.msgs[0].plain

# ------------------------------------------------------------------ telegram: sendMessage only, reply_parameters, message_id
def test_telegram_sink_only_sendmessage_with_reply_parameters(monkeypatch):
    import os, re, pathlib
    from mmwatcher.sinks.telegram import TelegramSink
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "TOKEN123"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-100")
    calls = []
    class R:
        status_code = 200
        def json(self): return {"ok": True, "result": {"message_id": 4242}}
    monkeypatch.setattr("requests.post", lambda url, json=None, timeout=0, **kw: (calls.append((url, json)), R())[1])
    sink = TelegramSink(min_gap_sec=0)
    from mmwatcher.models import Message
    d = sink.send(Message("<b>x</b>", "x", [], reply_to=99)); d2 = sink.send(Message("y", "y", []))
    assert d.ok and d.message_id == 4242
    assert all(u.endswith("/sendMessage") for u, _ in calls)
    assert calls[0][1]["reply_parameters"] == {"message_id": 99, "allow_sending_without_reply": True} and "reply_parameters" not in calls[1][1]
    src = "".join(p.read_text() for p in pathlib.Path(__file__).parent.parent.joinpath("mmwatcher").rglob("*.py"))
    from mmwatcher.sinks.telegram import ALLOWED_METHODS
    assert set(ALLOWED_METHODS) == {"sendMessage", "editMessageText", "editMessageCaption", "sendPhoto", "pinChatMessage"}
    for bad in ("getUpdates", "setWebhook", "deleteWebhook", "getChat", "callback_data", "answerCallbackQuery"): assert bad not in src.replace("Never getUpdates / setWebhook / deleteWebhook", "")
