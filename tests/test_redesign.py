"""Message redesign (docs/MESSAGE_FORMAT.md): card layout, buttons, expandable, ordering, scoreboard, mini chart, recap, topics, market data."""
import datetime, json, time
import pytest
from conftest import *
from mmwatcher import config as cfgmod, minichart
from mmwatcher.batcher import Batcher
from mmwatcher.cards import category_of, heat_bar, heat_cells, size_badge, to_plain
from mmwatcher.formatter import Formatter
from mmwatcher.marketdata import MarketData
from mmwatcher.matched import Matcher
from mmwatcher.models import Alert, Delivery, Message
from mmwatcher.recap import Recap, NOTE
from mmwatcher.scoreboard import Scoreboard, flow_bar, cst_stamp
from mmwatcher.state import State

CST = datetime.timezone(datetime.timedelta(hours=-6))
def nb(h): return h.replace("\u00a0", " ")
MKT = {"BTC": {"price": 91240.0, "pct1h": -0.8}, "ETH": {"price": 3120.5, "pct1h": 0.4}}

def A(i=1, kind="deposit", usd=5_560_000, sym="BTC", **kw):
    btc = sym == "BTC"
    d = dict(key=f"k{i}", ts=time.time() - 300, chain="bitcoin" if btc else "ethereum", kind=kind, entity="Wintermute", cp="Binance", usd=usd,
             amt=f"{usd / (91240 if btc else 3120):.1f} {sym}", tx=("ab" if btc else "0xab") * 32, wallet="bc1qwallet" if btc else "0xWALLET", symbol=sym,
             amount=usd / (91240 if btc else 3120), tier="silent")
    d.update(kw); return Alert(**d)

def F(**over):
    cfg = cfgmod.load("/nonexistent.yaml"); o = cfgmod.formatter_opts(cfg); o.update(over); return Formatter(o)

class Rec:
    name = "rec"; required = True
    def __init__(self, pin=True, edit_ok=True): self.msgs, self.edits, self.pins, self.n, self.pin_ok, self.edit_ok = [], [], [], 700, pin, edit_ok; self.last_error = "Bad Request: not enough rights to pin a message"
    def send(self, m): self.n += 1; self.msgs.append(m); return Delivery(True, self.n)
    def edit(self, mid, html, buttons=None, photo=False): self.edits.append((mid, html, buttons, photo)); return self.edit_ok
    def pin(self, mid): self.pins.append(mid); return self.pin_ok

# ------------------------------------------------------------------ 1. card layout
def test_card_headline_badges_tags_and_heat():
    f = F(); m = f.message([A(size_mult=5.2, dormant_days=10)], None, MKT)
    lines = nb(m.html).split("\n")
    assert lines[0] == "🐋 <b>$5.56M BTC deposit</b>"                              # line 1: badge, bold amount, token, direction
    assert lines[1] == "🧊 Wintermute → Binance"                                   # line 2: entity and counterparty
    assert lines[2] == "📥 Bitcoin · BTC $91,240 (−0.8% 1h)"                       # line 3: tag icon, chain, price context
    assert lines[3] == "possible sell · 🟥🟥🟥⬜⬜ 5.2×"                            # label + heat bar
    assert "💤 first move in 10d" in m.html.split("<blockquote expandable>")[1]    # dormancy lives in the expandable part
    assert "(guess)" not in m.html and "🟠" not in m.html and "🟢" not in m.html   # no per-line "(guess)", no colored dots
    assert m.html.count("<i>") == 1 and m.html.rstrip().endswith("#Wintermute")    # one disclaimer, hashtags on the final line

def test_size_badges_and_direction_tags():
    f = F()
    assert [size_badge(f, u) for u in (999_999, 1_000_000, 4_999_999, 5_000_000)] == ["🐟", "🐬", "🐬", "🐋"]
    wd = f.message([A(kind="withdrawal", usd=900_000, sym="ETH")]).html
    wd = nb(wd)
    assert "🐟 <b>$900K ETH withdrawal</b>\n🧊 Wintermute ← Binance\n📤 Ethereum" in wd and "possible buy" in wd
    tr = nb(f.message([A(kind="out", usd=2_000_000, sym="ETH", cp="0x2cCb…bde8")]).html)
    assert "<b>$2M ETH transfer</b>\n🧊 Wintermute → 0x2cCb…bde8\n🔁 Ethereum" in tr and "possible" not in tr.split("<blockquote")[0]
    bm = nb(f.message([A(kind="bmove", entity="Binance internal: cold → hot", cp="", extra="internal reshuffle (not a trade)", wallet="")]).html)
    assert "<b>$5.56M BTC internal move</b>\nBinance internal: cold → hot\n🟡 Bitcoin" in bm and "internal reshuffle (not a trade)" in bm

def test_heat_bar_scale_and_only_with_history():
    assert [heat_cells(m) for m in (0.5, 1, 1.9, 2, 4, 8, 16, 500)] == [0, 1, 1, 2, 3, 4, 5, 5]
    assert heat_bar(2) == "🟥🟥⬜⬜⬜"
    assert "wallet median" not in F().message([A(size_mult=0)]).html                    # no history -> no bar
    assert "wallet median" not in F(heat_bar=False).message([A(size_mult=9)]).html     # flag off

def test_price_line_flag_fallback_and_stables():
    assert "💵" not in F(price_line=False).message([A()], None, MKT).html
    assert "BTC $91,240" not in nb(F(price_line=False).message([A()], None, MKT).html)
    ln = nb(F().message([A(sym="ETH", usd=1_000_000)], None, {"ETH": {"price": 3000.0, "pct1h": 1.234}}).html).split("\n")[2]
    assert ln == "📥 Ethereum · ETH $3,000 (+1.2% 1h)"
    fb = nb(F().message([A(sym="ETH", usd=1_000_000)]).html).split("\n")[2]           # no market data: price implied by the alert itself, no 1h change
    assert fb == "📥 Ethereum · ETH $3,120"
    assert nb(F().message([A(sym="USDC", usd=2_000_000, amount=2_000_000)], None, MKT).html).split("\n")[2] == "📥 Ethereum"     # stablecoins: no price

def test_shortened_links_kept_inside_expandable():
    m = F().message([A()], None, MKT)
    inner = m.html.split("<blockquote expandable>")[1]
    assert '>tx</a>' in inner and "📈" in inner and "👛" in inner

def test_card_layout_off_gives_the_legacy_message():
    m = F(card_layout=False).message([A(sym="ETH", usd=1_000_000)])
    assert m.html.startswith("🟠 🧊 Wintermute → Binance:") and m.buttons is None and "blockquote" not in m.html

def test_base_rate_badge_hidden_by_default():
    a = A(badges=["base:📚 past Wintermute deposits (BTC): price lower 24h later in 71% of 40"])
    for f in (F(), F(card_layout=False), F(show_base_rate_badge=True)):          # the card layout never shows it, even when opted in
        assert "71%" not in f.message([a]).html and "📚" not in f.message([a]).html
    assert "71%" in F(card_layout=False, show_base_rate_badge=True).message([a]).html            # legacy layout: explicit opt-in only
    assert cfgmod.load("/x")["features"]["base_rates"] is False                                   # and the badge is not even computed by default

def test_matched_badge_stays_visible():
    m = F().message([A(side="likely_sold", badges=["matched:🔗 likely sold BTC (matches 5M USDC withdrawal 2.0h later on Binance)"])], None, MKT)
    vis = m.html.split("<blockquote")[0]
    assert "🔗 likely sold BTC" in vis and "possible sell (guess)" not in vis

# ------------------------------------------------------------------ 2. buttons
def test_buttons_tx_chart_wallet_trade():
    m = F().message([A()], None, MKT)
    flat = [b for row in m.buttons for b in row]
    assert [b["text"] for b in flat] == ["🔎 Tx", "📈 Chart", "👛 Wallet", "📊 Leaderboard", "⚡ Trade on OpenGrid"]
    assert m.buttons[0][0]["url"] == "https://mempool.space/tx/" + "ab" * 32 and m.buttons[0][2]["url"] == "https://mempool.space/address/bc1qwallet"
    assert m.buttons[1][0]["url"] == "https://aidenrichtwitter-glitch.github.io/mm-watcher/" and m.buttons[1][1]["url"] == "https://opengrid.us"
    assert len(m.buttons) == 2 and len(m.buttons[0]) == 3 and len(m.buttons[1]) == 2     # tidy on a phone: 3 + 2
    assert all(set(b) == {"text", "url"} for b in flat)                                 # URL buttons only: no callback_data
    assert F(url_buttons=False).message([A()]).buttons is None

def test_buttons_batch_biggest_move_only_and_no_chart_for_stables():
    al = [A(1, usd=1_500_000, sym="ETH"), A(2, usd=9_000_000, tx="0xBIG", sym="ETH"), A(3, usd=2_000_000, sym="ETH")]
    m = F(group_bursts=False).message(al)
    assert m.buttons[0][0]["url"].endswith("0xBIG")
    st = F().message([A(sym="USDC", usd=2_000_000, amount=2e6)])
    assert [b["text"] for b in st.buttons[0]] == ["🔎 Tx", "👛 Wallet"]

# ------------------------------------------------------------------ 3/4. expandable + ordering + fold
def test_expandable_wraps_details_and_footer():
    m = F().message([A()], {"Wintermute": (3e6, 1e6)}, MKT)
    head, rest = m.html.split("<blockquote expandable>"); inner, tail = rest.split("</blockquote>")
    assert "🧊 Wintermute 1h: +$2M net (entering exchanges)" in inner and "net (" not in head and "net (" not in tail       # one short net-flow line, expandable
    assert "<i>Direction labels are guesses" in tail and "<i>" not in inner                                        # the single disclaimer sits below it
    flat = F(expandable=False).message([A()], {"Wintermute": (3e6, 1e6)}, MKT).html
    assert "blockquote" not in flat and "Wintermute 1h:" in flat
    assert "▾ (tap to expand)" in m.plain and "<" not in m.plain

def test_sorted_by_usd_and_fold_beyond_top_five():
    al = [A(i, usd=u, sym="ETH", cp=f"Ex{i}") for i, u in enumerate([800_000, 3_000_000, 1_200_000, 760_000, 2_000_000, 1_000_000, 710_000, 900_000], 1)]
    m = F().message(al)
    vis = m.html.split("<blockquote")[0]
    heads = [l for l in vis.split("\n") if "<b>$" in l]
    assert len(heads) == 5 and nb(heads[0]).startswith("🐬 <b>$3M ETH") and "$2M ETH" in nb(heads[1]) and "$1.2M ETH" in nb(heads[2])
    assert "+3 smaller moves" in m.html.split("<blockquote expandable>")[1] and "+3 smaller moves" not in vis
    assert "Market maker moves (8)" in m.html
    unsorted = F(sort_by_usd=False).message(al).html.split("<blockquote")[0]
    assert unsorted.index("$800K") < unsorted.index("$3M")                              # flag off: arrival order

def test_html_stays_under_telegram_limit():
    al = [A(i, usd=1e6 + i, sym="ETH", cp=f"Exchange{i}", entity=f"Firm{i}") for i in range(1, 9)]
    assert len(F().message(al, {f"Firm{i}": (1e6, 1e6) for i in range(1, 9)}, MKT).html) < 4096

# ------------------------------------------------------------------ 8. topics
def test_category_and_topics_routing(monkeypatch):
    f = F()
    assert category_of(f, A()) == "BTC" and category_of(f, A(sym="ETH")) == "ETH" and category_of(f, A(sym="WETH")) == "ETH"
    assert category_of(f, A(sym="USDC")) == "Stables" and category_of(f, A(kind="perp", chain="hyperliquid")) == "Hyperliquid" and category_of(f, A(sym="PEPE")) == ""
    from mmwatcher.sinks.telegram import TelegramSink
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "T"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-100")
    off = cfgmod.load("/x"); off["telegram"]["topics"]["BTC"] = 77
    from mmwatcher.sinks import build_sinks
    assert build_sinks(off)[0].topics == {}                                              # routing flag is off by default -> topics ignored
    on = cfgmod.load("/x"); on["features"]["topics_routing"] = True; on["telegram"]["topics"].update({"BTC": 77, "Digest": 88})
    s = build_sinks(on)[0]; assert s.topics == {"BTC": 77, "Digest": 88}
    assert s._thread(Message("x", "x", [], category="BTC")) == 77 and s._thread(Message("x", "x", [], category="ETH")) is None
    assert s._thread(Message("x", "x", [], category="Digest")) == 88 and s._thread(Message("x", "x", []) ) is None

# ------------------------------------------------------------------ telegram sink
class _R:
    def __init__(self, ok=True, desc="", res=None): self.status_code = 200 if ok else 400; self._j = {"ok": ok, "result": res or {"message_id": 9}, "description": desc}
    def json(self): return self._j

def test_sink_sends_reply_markup_photo_caption_edit_and_pin(monkeypatch):
    from mmwatcher.sinks.telegram import TelegramSink
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "TOKEN123"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-100")
    calls = []
    def post(url, json=None, data=None, files=None, timeout=0): calls.append((url.rsplit("/", 1)[1], json, data)); return _R()
    monkeypatch.setattr("requests.post", post)
    s = TelegramSink(min_gap_sec=0); btn = [[{"text": "Tx", "url": "https://x"}]]
    s.send(Message("<b>a</b>", "a", [], buttons=btn))
    assert calls[-1][0] == "sendMessage" and calls[-1][1]["reply_markup"] == {"inline_keyboard": btn}
    s.send(Message("cap", "cap", [], photo=b"png", buttons=btn, silent=True))
    assert calls[-1][0] == "sendPhoto" and json.loads(calls[-1][2]["reply_markup"]) == {"inline_keyboard": btn} and calls[-1][2]["caption"] == "cap" and s.last_photo
    s.send(Message("x" * 1025, "x", [], photo=b"png"))                                   # too long for a caption -> plain text, no photo
    assert calls[-1][0] == "sendMessage" and not s.last_photo
    s.edit(5, "new", buttons=btn); assert calls[-1][0] == "editMessageText" and calls[-1][1]["reply_markup"] == {"inline_keyboard": btn}
    s.edit(6, "newcap", buttons=btn, photo=True); assert calls[-1][0] == "editMessageCaption" and calls[-1][1]["caption"] == "newcap"
    assert s.pin(5) and calls[-1][0] == "pinChatMessage" and calls[-1][1]["disable_notification"] is True

def test_sink_pin_failure_reports_error(monkeypatch):
    from mmwatcher.sinks.telegram import TelegramSink
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "TOKEN123"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-100")
    monkeypatch.setattr("requests.post", lambda *a, **k: _R(False, "Bad Request: not enough rights to pin a message"))
    s = TelegramSink(min_gap_sec=0); assert s.pin(5) is False and "not enough rights" in s.last_error

def test_sink_photo_failure_falls_back_to_text(monkeypatch):
    from mmwatcher.sinks.telegram import TelegramSink
    monkeypatch.setenv("OPENGRID_TG_BOT_TOKEN", "TOKEN123"); monkeypatch.setenv("OPENGRID_TG_CHAT_ID", "-100"); seen = []
    def post(url, **k):
        seen.append(url.rsplit("/", 1)[1]); return _R(False, "Bad Request: can't parse entities") if seen[-1] == "sendPhoto" else _R()
    monkeypatch.setattr("requests.post", post)
    d = TelegramSink(min_gap_sec=0).send(Message("c", "c", [], photo=b"p")); assert d.ok and seen == ["sendPhoto", "sendMessage"]

# ------------------------------------------------------------------ 6. mini chart + batcher
def candles(ts, n=72, base=91000.0): return [(ts - 10800 + 300 * i, base + i) for i in range(n)]

class FakeMarket:
    def __init__(self, rows=None, ctx=None): self.rows, self.ctx, self.calls = rows, ctx or MKT, 0
    def candles(self, symbol, ts): self.calls += 1; return self.rows if self.rows is not None else candles(ts)
    def context(self, pairs): return {k.upper(): self.ctx[k.upper()] for k, _ in pairs if k.upper() in self.ctx}

def test_minichart_renders_png():
    png = minichart.render(candles(time.time()), "BTC", time.time() - 600, "Wintermute deposit → Binance · $5.56M")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    assert minichart.make(FakeMarket(rows=[]), {"symbol": "BTC", "ts": time.time(), "label": "x"}) is None          # no data -> no chart

def mk_batcher(cfg, market, f=None):
    s = State(":memory:"); rec = Rec(); return s, rec, Batcher(cfg, s, f or Formatter(cfgmod.formatter_opts(cfg)), [rec], market=market)

def test_whale_card_gets_chart_caption_and_stored_meta():
    cfg = cfgmod.load("/x"); s, rec, b = mk_batcher(cfg, FakeMarket()); a = A(1, size_mult=5.2); a.queued_at = 0; s.pending_add(a)
    assert b.flush(force=True) == 1
    m = rec.msgs[0]; assert m.photo and m.photo[:4] == b"\x89PNG" and len(m.html) <= 1024 and m.buttons
    meta = s.message_meta("rec", 701); assert meta["photo"] is True and meta["buttons"] == m.buttons
    assert "📥 Bitcoin · BTC $91,240 (−0.8% 1h)" in nb(m.html)

def test_no_chart_for_dolphins_flag_off_or_missing_data():
    cfg = cfgmod.load("/x")
    for alert, market, over in ((A(1, usd=2_000_000), FakeMarket(), {}), (A(2), FakeMarket(), {"mini_chart": False}), (A(3), FakeMarket(rows=[]), {}), (A(4), None, {})):
        cfg = cfgmod.load("/x"); cfg["features"].update(over); s, rec, b = mk_batcher(cfg, market); alert.queued_at = 0; s.pending_add(alert); b.flush(force=True)
        assert rec.msgs[0].photo is None, alert.key
    cfg = cfgmod.load("/x"); s, rec, b = mk_batcher(cfg, FakeMarket()); a = A(5, sym="USDC", usd=9_000_000, amount=9e6); a.queued_at = 0; s.pending_add(a); b.flush(force=True)
    assert rec.msgs[0].photo is None                                                     # stablecoin whale: nothing to chart

def test_long_whale_caption_falls_back_to_text():
    cfg = cfgmod.load("/x"); s, rec, b = mk_batcher(cfg, FakeMarket())
    a = A(1, badges=["matched:🔗 " + "very long explanation " * 40]); a.queued_at = 0; s.pending_add(a); b.flush(force=True)
    assert rec.msgs[0].photo is None and len(rec.msgs[0].html) > 1024

def test_matched_edit_keeps_buttons_and_uses_caption_for_photo():
    cfg = cfgmod.load("/x"); s, rec, b = mk_batcher(cfg, FakeMarket()); a = A(1); a.queued_at = 0; s.log_alert(a); s.pending_add(a); b.flush(force=True)
    later = A(2, kind="withdrawal", usd=5_000_000, sym="ETH"); later.ts = time.time()
    m = Matcher(cfg, s, [rec]); m.todo = [(a, later, "likely sold BTC")]; assert m.apply_edits() == 1
    mid, html, buttons, photo = rec.edits[0]; assert buttons and photo is True and "Update:" in html

# ------------------------------------------------------------------ market data
class Resp:
    status_code = 200
    def __init__(self, data): self.d = data
    def json(self): return self.d

def test_marketdata_binance_then_coinbase_fallback_and_price_ctx(monkeypatch):
    from mmwatcher.http import Http
    ts = 1_800_000_000.0; hosts = []
    def req(method, url, params=None, **k):
        hosts.append(url.split("/")[2])
        if "binance" in url: return type("R", (), {"status_code": 451, "json": lambda s: {}})()
        return Resp([[ts - 10800 + 300 * i, 0, 0, 0, 100.0 + i, 1] for i in reversed(range(72))])     # coinbase: newest first, close = col 4
    monkeypatch.setattr("requests.request", req); monkeypatch.setattr("time.time", lambda: ts + 20000)
    md = MarketData(Http(), cfgmod.load("/x")); ctx = md.price_ctx("BTC", ts)
    assert hosts[:2] == ["data-api.binance.vision", "api.binance.com"] and "api.exchange.coinbase.com" in hosts
    assert ctx["price"] == pytest.approx(136.0) and ctx["pct1h"] == pytest.approx((136 / 124 - 1) * 100)
    assert md.candles("BTC", ts) is md.candles("BTC", ts)                                 # cached: the chart reuses the price line's fetch
    assert md.candles("USDC", ts) == [] and not md.supported("USDT")

def test_marketdata_failure_returns_nothing(monkeypatch):
    from mmwatcher.http import Http
    md = MarketData(Http(), cfgmod.load("/x")); assert md.candles("BTC", time.time()) == [] and md.context([("BTC", time.time())]) == {}

# ------------------------------------------------------------------ 5. scoreboard
def sb_env(**over):
    cfg = cfgmod.load("/x"); cfg["scoreboard"].update(over)
    import csv, tempfile, os
    from mmwatcher.registry import Registry
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "w.csv"), "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["enabled", "entity", "chain", "address", "label", "confidence"])
        w.writerows([[1, "Wintermute", "ethereum", WM_ETH, "", "high"], [1, "Jump Trading", "ethereum", JUMP_ETH, "", "high"], [1, "GSR", "ethereum", "0x" + "11" * 20, "", "high"]])
    with open(os.path.join(d, "e.csv"), "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["chain", "address", "exchange", "kind", "confidence", "por_balance_btc", "source", "source_link"])
    reg = Registry(d, "w.csv", ["e.csv"]); s = State(":memory:"); rec = Rec()
    return cfg, s, rec, Scoreboard(cfg, s, reg, Formatter(cfgmod.formatter_opts(cfg)), [rec])

def seed(s, now):
    s.log_alert(A(1, kind="deposit", usd=7_800_000, ts=now - 3600)); s.log_alert(A(2, kind="withdrawal", usd=1_200_000, ts=now - 7200, key="k2"))
    s.log_alert(A(3, kind="withdrawal", usd=2_100_000, entity="Jump Trading", ts=now - 100, key="k3")); s.log_alert(A(4, usd=9e6, ts=now - 90_000, key="old"))   # >24h old: excluded

def test_flow_bar():
    assert flow_bar(5e6, 6e6, 5e6) == "🟥🟥🟥🟥🟥" and flow_bar(-2e6, 2e6, 5e6) == "🟩🟩⬜⬜⬜" and flow_bar(10, 1000, 5e6) == "⬜" * 5 and flow_bar(0, 0, 0) == "⬜" * 5

def test_scoreboard_content_cst_and_expandable():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    m, h = sb.build(now); v = m.html.split("<blockquote")[0]
    assert "📌 <b>MM scoreboard · 24h net exchange flow</b>" in v
    assert "🧊 Wintermute  🟥🟥🟥🟥🟥  <b>+$6.6M</b>" in v and "🦘 Jump Trading  🟩🟩⬜⬜⬜  <b>−$2.1M</b>" in v and "Quiet: GSR" in v
    assert "dep $7.8M · wd $1.2M" in m.html.split("<blockquote expandable>")[1] and "$9M" not in m.html
    assert m.html.rstrip().endswith("CST") and cst_stamp(1_800_000_000.0) == "Jan 15, 2:00 AM CST"
    assert "%" not in m.html                                                              # no hit-rate style percentages

def test_scoreboard_create_pin_edit_pacing_and_edit_cap_separation():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    assert sb.maybe_update(now) == "created" and rec.msgs[0].silent and rec.pins == [701]
    st = s.get("scoreboard"); assert st["message_id"] == 701 and st["pin"]["ok"]
    assert sb.maybe_update(now + 600) == "skipped"                                        # < 20 min since the last write
    s.log_alert(A(9, usd=3e6, ts=now + 1000, key="k9"))
    assert sb.maybe_update(now + 1300) == "edited" and rec.edits[0][0] == 701 and "+$9.6M" in rec.edits[0][1]
    assert len(s.post_times(3600, "scoreboard_edit")) == 1 and len(s.post_times(3600, "edit")) == 0     # separate from the matched-edit cap
    assert sb.maybe_update(now + 1400) == "skipped"
    assert sb.maybe_update(now + 1300 + 1201) == "skipped"                                # unchanged numbers: not edited again...
    assert sb.maybe_update(now + 1300 + 3601) == "edited"                                 # ...until the hourly refresh keeps 'updated' honest
    assert s.post_count(86400) == 1                                                       # only the creation counts toward the 120/day cap

def test_scoreboard_pin_failure_keeps_editing_and_retries_later():
    cfg, s, rec, sb = sb_env(); rec.pin_ok = False; now = time.time(); seed(s, now)
    assert sb.maybe_update(now) == "created"
    p = s.get("scoreboard")["pin"]; assert p["ok"] is False and "not enough rights" in p["err"]
    s.log_alert(A(9, usd=3e6, ts=now + 100, key="k9")); assert sb.maybe_update(now + 1300) == "edited" and len(rec.pins) == 1     # still edits, no pin spam
    rec.pin_ok = True; assert sb.maybe_update(now + 7 * 3600) == "edited" and len(rec.pins) == 2 and s.get("scoreboard")["pin"]["ok"]

def test_scoreboard_recreated_after_three_failed_edits():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now); sb.maybe_update(now); rec.edit_ok = False; t = now
    res = []
    for i in range(3):
        t += 1300; s.log_alert(A(20 + i, usd=1e6, ts=t - 10, key=f"x{i}")); res.append(sb.maybe_update(t))
    assert res == ["failed", "failed", "created"] and s.get("scoreboard")["message_id"] == 702

def test_scoreboard_flag_off():
    cfg, s, rec, sb = sb_env(); cfg["features"]["scoreboard"] = False; assert sb.maybe_update() == "off" and not rec.msgs

# ------------------------------------------------------------------ 7. recap
class Px:
    def __init__(self, p=90_000.0): self.p = p
    def unit_price_now(self, chain, sym, tok): return self.p

def recap_env():
    cfg, s, rec, sb = sb_env(); return cfg, s, rec, Recap(cfg, s, sb.reg, sb.fmt, [rec], Px(), None)
def cst(y, mo, d, h, mi=0): return datetime.datetime(y, mo, d, h, mi, tzinfo=CST).timestamp()

def test_recap_content_neutral_wording_no_hit_rates():
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 6, 8, 2); seed(s, now)
    s.log_alert(A(5, kind="deposit", usd=5_560_000, ts=now - 7200, key="k5"))
    m = rc.build(now); h = m.html
    h = nb(h)
    assert "🌅 <b>MM daily recap</b>\n24h to Dec 6, 8:02 AM CST" in h and "<b>Top moves</b>" in h and "<b>Net exchange flow</b>" in h
    assert h.index("$7.8M BTC deposit") < h.index("$5.56M BTC deposit")              # sorted by USD
    assert "deposit = possible sell" in h and "withdrawal = possible buy" in h and "$91,240 → $90,000 ▼1.4%" in h and "not proof" in h
    assert "%" not in h.replace("▼1.4%", "").replace("▲", "") and "(guess)" not in h and "hit rate" not in h.lower() and "of the time" not in h
    assert m.silent and m.category == "Digest"

def test_recap_fires_once_per_day_first_run_after_8_cst():
    cfg, s, rec, rc = recap_env(); seed(s, time.time())
    assert rc.maybe_send(cst(2026, 12, 5, 12)) is False and s.get("recap:last") == "2026-12-05"          # first start: flag only, no stale recap
    assert rc.maybe_send(cst(2026, 12, 6, 7, 57)) is False and not rec.msgs                              # before 08:00 CST
    assert rc.maybe_send(cst(2026, 12, 6, 8, 2)) is True and len(rec.msgs) == 1 and rec.msgs[0].kind == "recap"   # first 5-minute run at/after 08:00
    assert rc.maybe_send(cst(2026, 12, 6, 8, 7)) is False and rc.maybe_send(cst(2026, 12, 6, 20)) is False and len(rec.msgs) == 1   # once per day
    assert rc.maybe_send(cst(2026, 12, 7, 8, 2)) is True and len(rec.msgs) == 2
    assert s.post_times(86400, "recap")

def test_recap_late_run_still_posts_that_day_and_failed_send_retries():
    cfg, s, rec, rc = recap_env(); rc.maybe_send(cst(2026, 12, 5, 12))
    assert rc.maybe_send(cst(2026, 12, 6, 15)) is True                                                   # cron dropped all morning
    cfg, s, rec, rc = recap_env(); rc.maybe_send(cst(2026, 12, 5, 12)); rec.send = lambda m: Delivery(False)
    assert rc.maybe_send(cst(2026, 12, 6, 8, 2)) is False and s.get("recap:last") == "2026-12-05"      # not marked sent -> retried next run

def test_recap_flag_off_and_empty_day():
    cfg, s, rec, rc = recap_env(); cfg["features"]["daily_recap"] = False; assert rc.maybe_send(cst(2026, 12, 6, 9)) is False and s.get("recap:last") is None
    cfg, s, rec, rc = recap_env(); h = rc.build(cst(2026, 12, 6, 8)).html
    assert "No moves above the thresholds" in h and "No priced non-stablecoin" in h

def test_recap_price_unavailable_is_labelled():
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 6, 8); s.log_alert(A(1, ts=now - 3600)); rc.pricing = Px(0)
    assert "price n/a" in rc.build(now).html

# ------------------------------------------------------------------ engine wiring
def test_engine_housekeeping_runs_scoreboard_and_recap_but_not_on_first_run(tmp_path, monkeypatch, capsys, reg):
    from mmwatcher.engine import Engine
    monkeypatch.setenv("MMW_STATE_DIR", str(tmp_path)); monkeypatch.setenv("MMW_SINKS", "stdout"); monkeypatch.setenv("MMW_LISTS_DIR", reg.dir)
    eng = Engine(None, 0, ["stdout"], str(tmp_path / "state.db"))
    for f in ("holdings", "hyperliquid", "weekly_report"): eng.cfg["features"][f] = False
    eng.chains = []
    eng.housekeeping(first_ever=True); assert "scoreboard" not in capsys.readouterr().out
    eng.housekeeping(); out = capsys.readouterr().out
    assert "MM scoreboard" in out and "[pin #" in out

def test_state_migrates_old_messages_table(tmp_path):
    import sqlite3
    p = str(tmp_path / "old.db"); c = sqlite3.connect(p)
    c.execute("CREATE TABLE messages(message_id INTEGER, sink TEXT, kind TEXT, ts REAL, html TEXT, keys TEXT, edits INTEGER DEFAULT 0, PRIMARY KEY(sink, message_id))")
    c.execute("INSERT INTO messages(message_id,sink,kind,ts,html,keys) VALUES(1,'telegram','alert',0,'x','[]')"); c.commit(); c.close()
    s = State(p); assert s.message_meta("telegram", 1) == {}
    s.message_add("telegram", 2, "alert", "y", ["k"], meta={"buttons": [[{"text": "t", "url": "u"}]], "photo": False}); assert s.message_meta("telegram", 2)["buttons"][0][0]["url"] == "u"


# ------------------------------------------------------------------ mobile layout (Aiden's phone screenshot)
def visible_lines(html):
    """Rendered text lines: tags dropped, links reduced to their label (hrefs do not count)."""
    import re, html as h
    t = h.unescape(re.sub(r"<[^>]+>", "", html)).replace("\u00a0", " ")
    return t.split("\n")

def sample_alerts():
    return [A(1, usd=5_560_000, size_mult=5.2, dormant_days=10, badges=["matched:🔗 likely sold BTC (matches 5M USDC withdrawal 2.0h later on Binance)"]),
            A(2, kind="withdrawal", usd=2_100_000, sym="ETH", cp="Coinbase", entity="Jump Trading", size_mult=3.1),
            A(3, kind="out", usd=1_400_000, sym="ETH", cp="0x2cCb…bde8", entity="GSR"),
            A(4, usd=1_000_000, sym="USDC", amount=1e6, cp="Binance Smart Chain"),
            A(5, usd=910_000, sym="ETH", cp="Bybit", entity="DWF Labs"), A(6, usd=760_000, sym="ETH", cp="Kraken", entity="Cumberland"),
            A(7, usd=720_000, sym="ETH", cp="OKX", entity="B2C2"), A(8, usd=705_000, sym="ETH", cp="Binance", entity="Amber Group")]

def test_no_rendered_line_exceeds_60_chars_and_cards_are_short_blocks():
    flows = {e_: (6e6, 1e6) for e_ in ("Wintermute", "Jump Trading", "GSR", "DWF Labs", "Cumberland", "B2C2", "Amber Group")}
    for al in (sample_alerts(), sample_alerts()[:1], sample_alerts()[3:4], [A(9, kind="bmove", entity="Binance cold wallet → Wintermute", cp="", wallet="")]):
        m = F().message(al, flows, MKT)
        for ln in visible_lines(m.html): assert len(ln) <= 60, ln
    m = F().message(sample_alerts(), flows, MKT); vis = nb(m.html.split("<blockquote")[0]).split("\n\n")
    assert vis[0] == "<b>Market maker moves (8)</b>"
    for block in vis[1:6]:                                              # every card: 3 core lines (+ label line, + short badge lines), blank line between cards
        assert 3 <= len(block.strip().split("\n")) <= 6 and block.startswith(("🐋", "🐬", "🐟"))
    assert all(len(l) <= 36 for l in visible_lines(m.html.split("<blockquote")[0]))        # ~35 chars/line on a phone: no card line wraps to 3 lines

def test_only_telegram_html_subset_and_no_base_rate_text():
    import re
    al = sample_alerts(); al[0].badges.append("base:📚 past Wintermute deposits (BTC): price lower 24h later in 71% of 40 (95% CI 55–84%)")
    m = F().message(al, {"Wintermute": (6e6, 1e6)}, MKT)
    assert set(re.findall(r"</?([a-z]+)", m.html)) <= {"b", "i", "a", "code", "blockquote"}
    assert "📚" not in m.html and "95% CI" not in m.html and "71%" not in m.html and "base rate" not in m.html.lower()
    assert m.html.count("<blockquote expandable>") == 1 and m.html.count("</blockquote>") == 1 and m.html.count("<i>") == m.html.count("</i>") == 1
    assert nb(m.html).rstrip().split("\n")[-1].startswith("#") and "net (" not in m.html.split("<blockquote")[0]

def test_amounts_and_prices_do_not_split():
    h = F().message([A(size_mult=2, )], None, {"BTC": {"price": 91240.0, "pct1h": -0.8}}).html
    assert "$5.56M\u00a0BTC" in h and "BTC\u00a0$91,240\u00a0(−0.8%\u00a01h)" in h

def test_scoreboard_and_recap_lines_are_short_too():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    for ln in visible_lines(sb.build(now)[0].html): assert len(ln) <= 60, ln
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 6, 8, 2); seed(s, now); s.log_alert(A(5, kind="deposit", usd=5_560_000, ts=now - 7200, key="k5"))
    for ln in visible_lines(rc.build(now).html): assert len(ln) <= 60, ln

# ------------------------------------------------------------------ leaderboard (Pages JSON + buttons)
from mmwatcher.leaderboard import Leaderboard, NOTE as LB_NOTE
from mmwatcher.cards import leaderboard_button, nav_buttons

def test_leaderboard_json_windows_breakdown_and_partial_history():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    lb = Leaderboard(cfg, s, sb.reg, sb.fmt)
    d = lb.build(now)
    assert d["note"] == LB_NOTE and "updated" in d and d["updated"].endswith("CST")
    assert "%" not in d["note"] and "hit rate" not in json.dumps(d).lower()
    assert list(d["windows"]) == ["1h", "24h", "7d", "30d"]
    assert d["windows"]["1h"]["complete"] is True and d["windows"]["7d"]["complete"] is False and d["windows"]["30d"]["complete"] is False
    assert d["windows"]["7d"]["collecting_since"] and "CST" in d["windows"]["7d"]["collecting_since"]
    wm = next(f for f in d["firms"] if f["entity"] == "Wintermute")
    assert wm["windows"]["24h"]["dep"] == 7_800_000 and wm["windows"]["24h"]["wd"] == 1_200_000 and wm["windows"]["24h"]["net"] == 6_600_000
    assert wm["windows"]["1h"]["wd"] == 0                 # the withdrawal is 2h old
    assert wm["windows"]["30d"]["dep"] == 16_800_000      # includes the 25h-old $9M deposit
    btc = [b for b in wm["breakdown"]["24h"] if b["symbol"] == "BTC" and b["chain"] == "bitcoin"][0]
    assert btc["dep"] == 7_800_000 and btc["wd"] == 1_200_000
    jump = next(f for f in d["firms"] if f["entity"] == "Jump Trading")
    assert jump["windows"]["24h"]["net"] == -2_100_000
    gsr = next(f for f in d["firms"] if f["entity"] == "GSR")
    assert gsr["windows"]["24h"] == {"dep": 0, "wd": 0, "net": 0}     # quiet firm still listed
    assert d["totals"]["24h"]["net"] == 4_500_000
    path = str(__import__("tempfile").mkdtemp() + "/leaderboard.json")
    assert lb.write(path, now)["firms"] and json.load(open(path))["updated_ts"] == now

def test_leaderboard_flag_off_and_empty_start():
    cfg, s, rec, sb = sb_env(); cfg["features"]["leaderboard"] = False
    assert Leaderboard(cfg, s, sb.reg, sb.fmt).write("/tmp/no-lb.json") is None
    cfg["features"]["leaderboard"] = True
    d = Leaderboard(cfg, s, sb.reg, sb.fmt).build(time.time())
    assert d["collecting_since_ts"] and all(f["windows"]["24h"]["net"] == 0 for f in d["firms"])
    assert d["windows"]["1h"]["complete"] is False          # no alerts yet: every window is still collecting

def test_leaderboard_button_on_cards_scoreboard_and_recap():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    m, _ = sb.build(now)
    assert m.buttons == [[{"text": "📊 Leaderboard", "url": "https://aidenrichtwitter-glitch.github.io/mm-watcher/"},
                          {"text": "⚡ Trade on OpenGrid", "url": "https://opengrid.us"}]]
    rc = Recap(cfg, s, sb.reg, sb.fmt, [rec], Px(), None)
    assert rc.build(now).buttons == m.buttons
    f = F(); assert leaderboard_button(f)["url"].endswith("/mm-watcher/")
    cfg["features"]["leaderboard"] = False; f2 = Formatter(cfgmod.formatter_opts(cfg))
    assert leaderboard_button(f2) is None and nav_buttons(f2) == [{"text": "⚡ Trade on OpenGrid", "url": "https://opengrid.us"}]
    assert "📊 Leaderboard" not in [b["text"] for row in (f2.message([A()]).buttons or []) for b in row]

def test_scoreboard_edit_attaches_new_buttons_even_inside_the_interval():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed(s, now)
    cfg["features"]["leaderboard"] = False; sb.fmt.o["leaderboard"] = False
    assert sb.maybe_update(now) == "created"
    assert rec.msgs[0].buttons == [[{"text": "⚡ Trade on OpenGrid", "url": "https://opengrid.us"}]]
    cfg["features"]["leaderboard"] = True; sb.fmt.o["leaderboard"] = True
    assert sb.maybe_update(now + 60) == "edited"            # < 20 min, but the button set changed
    assert rec.edits[0][2][0][0]["text"] == "📊 Leaderboard"
    assert sb.maybe_update(now + 120) == "skipped"          # same buttons + same numbers: still paced

def test_leaderboard_page_is_self_contained():
    html = __import__("pathlib").Path(__file__).parent.parent.joinpath("pages/index.html").read_text()
    assert "OpenGrid" in html and "https://opengrid.us" in html and "leaderboard.json" in html
    assert "Tracked wallets, alerted flows only" in html and "guess" in html
    assert "<script src" not in html and "googleapis" not in html and "cdn." not in html
    assert "google-analytics" not in html.lower() and "googletagmanager" not in html
