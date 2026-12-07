"""Exchange whale moves (kind bmove): size-tiered alerts, ranked with everything else in the recap, own section (never in MM net) on the recap /
scoreboard / leaderboard, Binance's new cold wallets, internal-vs-external wording, capped-batch priority, old-row backfill."""
import csv, json, os, time
import pytest
from conftest import *
from mmwatcher import config as cfgmod
from mmwatcher import whales
from mmwatcher.backfill import Backfill
from mmwatcher.batcher import Batcher
from mmwatcher.chains.bitcoin import BitcoinChain
from mmwatcher.classify import bmove_class, bmove_exchange
from mmwatcher.formatter import Formatter
from mmwatcher.leaderboard import Leaderboard
from mmwatcher.models import UtxoTx
from mmwatcher.registry import Registry
from mmwatcher.rules import Rules
from mmwatcher.state import State
from mmwatcher.tiers import batch_silent, tier_of
from test_redesign import A, F, MKT, Rec, nb, visible_lines, sb_env, recap_env, cst

NEW_COLD = "bc1qnpzv8j5q0m05s8axksa8z56mgr8h4crgpqz5mc"
NEW_COLD2 = "bc1qa48crqszqflx93ytzhwwr5lnkkjzaq9qg37mdd"
KR_COLD = "bc1qkrakencoldwallet0000000000000000000000"
BTC = 44000.0
sat = lambda btc: int(btc * 1e8)
REAL_10 = ["bc1qa49ctl3tejed67xq7var6vvfjq6cfr54ady55w", "bc1q3rmpl50ppalxsd7szg6w3wyu00s6e0c0wme6mz", "bc1qa48crqszqflx93ytzhwwr5lnkkjzaq9qg37mdd",
           "bc1qjvwl8s36vpd22m7sxjfg7pencmfatspst4tpe5", "bc1q70wy90qqr4vh5js7mkull8t27uagvdhxvmaejh", "bc1qhauqjz4wae4tr4f52pjze5fwsfvq44lm4ajr8y",
           "bc1qnpzv8j5q0m05s8axksa8z56mgr8h4crgpqz5mc", "bc1qthemhrvrfjprg8jgnph2pxvxl2phkznf3t77ph", "bc1qufj6y9n2l7r738n53gydte9j65qar6ja06m33m",
           "bc1qvymnhqx5r0w26yklqurxwkf2p34sagtlnnpnkr"]

@pytest.fixture
def wreg(tmp_path):
    """Registry with the standard test lists + a NEW Binance cold wallet and a second tracked-able exchange (Kraken cold)."""
    with open(tmp_path / "watchlist.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["enabled", "entity", "chain", "address", "label", "confidence"]); w.writerow([1, "Wintermute", "bitcoin", WM_BTC, "", "high"])
    with open(tmp_path / "exchanges.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["chain", "address", "exchange", "kind", "confidence", "por_balance_btc", "source", "source_link"])
        w.writerows([["bitcoin", BIN_COLD, "Binance", "cold", "high", "248000", "t", "t"], ["bitcoin", BIN_HOT, "Binance", "hot", "high", "5", "t", "t"],
                     ["bitcoin", NEW_COLD, "Binance", "cold", "high", "", "t", "t"], ["bitcoin", NEW_COLD2, "Binance", "cold", "high", "", "t", "t"],
                     ["bitcoin", KR_COLD, "Kraken", "cold", "high", "", "t", "t"], ["bitcoin", CB_BTC, "Coinbase", "label", "high", "", "t", "t"]])
    return Registry(str(tmp_path), "watchlist.csv", ["exchanges.csv"])

def W(i=1, usd=150_000_000, cls="internal", ex="Binance", **kw):
    ent = {"internal": f"{ex} internal: cold → cold", "external": f"{ex} cold wallet → external address(es)", "inflow": f"external address(es) → {ex} wallet"}[cls]
    d = dict(kind="bmove", entity=ent, cp=ex, cp_kind=cls, extra={"internal": "internal reshuffle (not a trade)", "external": "apparent external · not necessarily a sale",
             "inflow": "large inflow, possible sell (guess)"}[cls], wallet="", key=f"w{i}", amt=f"{usd / 91240:,.0f} BTC", amount=usd / 91240)
    d.update(kw); return A(i, usd=usd, **d)

# ------------------------------------------------------------------ registry: Binance's 10 published cold addresses
def test_the_ten_published_binance_cold_addresses_are_listed_as_cold():
    reg = Registry(os.path.join(os.path.dirname(__file__), "..", "lists"), "watchlist.csv", ["exchanges.csv"])
    for a in REAL_10:
        r = reg.exchange_row("bitcoin", a); assert r and r["exchange"] == "Binance" and r["kind"] == "cold", a
    assert len(set(REAL_10)) == 10

# ------------------------------------------------------------------ rules: classification and wording
def test_cold_to_new_cold_is_internal_not_external(cfg, wreg):
    r = Rules(cfg, wreg, lambda: BTC)
    a = r.evaluate(UtxoTx("t1", 1.0, {BIN_COLD: sat(40000)}, {NEW_COLD: sat(39999.9)}))
    assert a.kind == "bmove" and a.entity == "Binance internal: cold → cold" and a.cp_kind == "internal" and a.cp == "Binance" and a.extra == "internal reshuffle (not a trade)"
def test_to_unlisted_address_is_apparent_external(cfg, wreg):
    a = Rules(cfg, wreg, lambda: BTC).evaluate(UtxoTx("t2", 1.0, {BIN_COLD: sat(40000)}, {"bc1qunlisted": sat(39999.9)}))
    assert a.cp_kind == "external" and "cold wallet → external address(es)" in a.entity and a.extra.startswith("apparent external")
def test_part_internal_part_external_is_external(cfg, wreg):
    a = Rules(cfg, wreg, lambda: BTC).evaluate(UtxoTx("t3", 1.0, {BIN_COLD: sat(500)}, {NEW_COLD: sat(300), "bc1qclient": sat(199.9)}))
    assert a.cp_kind == "external" and a.amt == "200 BTC"                   # only the part that left is counted
def test_second_exchange_is_one_config_line_plus_csv_rows(cfg, wreg):
    r = Rules(cfg, wreg, lambda: BTC); tx = UtxoTx("t4", 1.0, {KR_COLD: sat(1000)}, {"bc1qext": sat(999.9)})
    assert r.evaluate(tx) is None                                           # not tracked yet
    cfg["thresholds"]["exchange_whale_exchanges"] = ["Binance", "Kraken"]
    a = r.evaluate(tx); assert a.cp == "Kraken" and a.entity == "Kraken cold wallet → external address(es)" and a.cp_kind == "external"
    b = r.evaluate(UtxoTx("t5", 1.0, {KR_COLD: sat(1000)}, {BIN_COLD: sat(999.9)})); assert b.cp_kind == "external" and "Binance wallet" in b.entity     # cross-exchange is not internal
def test_poll_set_follows_tracked_exchanges(cfg, wreg):
    from types import SimpleNamespace
    ctx = SimpleNamespace(cfg=cfg, registry=wreg); ch = BitcoinChain.__new__(BitcoinChain); ch.ctx = ctx
    ps = set(ch.poll_set()); assert {NEW_COLD, NEW_COLD2, BIN_COLD} <= ps and KR_COLD not in ps and BIN_HOT not in ps       # hot with 5 BTC is below the poll minimum
    cfg["thresholds"]["exchange_whale_exchanges"] = ["Kraken"]; ps = set(ch.poll_set()); assert KR_COLD in ps and NEW_COLD not in ps

def test_class_from_text_for_rows_logged_before_cp_kind():
    assert bmove_class("Binance internal: cold → hot") == "internal" and bmove_class("Binance cold wallet → external address(es)") == "external"
    assert bmove_class("Binance hot wallet → Coinbase wallet") == "external" and bmove_class("external address(es) → Binance wallet", "", "large inflow, possible sell (guess)") == "inflow"
    assert bmove_exchange("Binance internal: cold → hot") == "Binance" and bmove_exchange("Kraken → Binance wallet") == "Binance" and bmove_exchange("x", "OKX") == "OKX"

# ------------------------------------------------------------------ tiers
def test_tier_boundaries_and_flag(cfg):
    t = lambda usd, **k: tier_of(W(usd=usd, **k), cfg)
    assert t(5_000_000) == "silent" and t(99_999_999) == "silent" and t(100_000_000) == "notify" and t(3_030_000_000) == "notify"
    assert t(100_000_000, cls="external") == "notify" and t(50_000_000, cls="internal") == "silent"           # same bar for internal and external
    cfg["features"]["exchange_whales"] = False; assert t(3_000_000_000) == "silent"                              # flag off = the old always-silent rule
    cfg["features"]["exchange_whales"] = True; cfg["tiers"]["exchange_whale_notify_usd"] = 250_000_000; assert t(200_000_000) == "silent" and t(250_000_000) == "notify"
def test_notification_follows_tier_and_quiet_hours(cfg):
    big, small = W(1, usd=2e9), W(2, usd=50e6); big.tier, small.tier = "notify", "silent"
    assert batch_silent([big], cfg, time.time()) is False and batch_silent([small], cfg, time.time()) is True and batch_silent([small, big], cfg, time.time()) is False
    cfg["quiet_hours"] = {"enabled": True, "start": "00:00", "end": "23:59", "utc_offset_hours": -6}; assert batch_silent([big], cfg, time.time()) is True

# ------------------------------------------------------------------ cards
def test_card_wording_internal_external_and_loud_badge():
    f = F(); nbm = lambda a: nb(f.message([a], None, MKT).html)
    i = nbm(W(1, usd=3_030_000_000, cls="internal"))
    assert i.startswith("🚨") and "$3.03B BTC internal move</b>\nBinance internal: cold → cold" in i and "internal reshuffle (not a trade)" in i and "#Binance" in i
    x = nbm(W(2, usd=120_000_000, cls="external")); assert "🚨" not in x and "$120M BTC outflow</b>" in x and "apparent external · not necessarily a sale" in x and "internal" not in x.split("\n")[0]
    legacy = nbm(A(3, kind="bmove", entity="Binance cold wallet → external address(es)", cp="", wallet="", extra="possible large withdrawal/OTC; not necessarily a sale", usd=44e6))
    assert "outflow</b>" in legacy and "apparent external" in legacy and "internal move" not in legacy        # old rows read correctly too
    assert "🚨" not in nb(F(exchange_whales=False).message([W(4, usd=3e9)], None, MKT).html)
    for ln in visible_lines(i) + visible_lines(x) + visible_lines(legacy): assert len(ln) <= 60, ln
def test_batch_heading_names_large_moves():
    m = F().message([W(1), A(2)], None, MKT); assert "<b>Large moves (2)</b>" in m.html
    assert "Market maker moves (2)" in F().message([A(1), A(2)], None, MKT).html

# ------------------------------------------------------------------ recap: Top moves + own section, MM net untouched
def seed_whales(s, now):
    for a in (W(1, usd=3_030_000_000, ts=now - 3600, tier="notify"), W(2, usd=1_740_000_000, ts=now - 7200), W(3, usd=24_000_000, cls="external", ts=now - 600),
              W(4, usd=90_000_000, cls="internal", ts=now - 900), W(5, usd=7e9, ts=now - 90_000), W(6, usd=70_000_000, cls="internal", ex="Kraken", ts=now - 100)):
        s.log_alert(a)
    s.log_alert(A(10, kind="deposit", usd=7_800_000, ts=now - 3000, key="d10")); s.log_alert(A(11, kind="out", usd=4_000_000, cp_kind="unknown", cp="0x2222…2222", ts=now - 100, key="u11"))
def test_recap_ranks_all_large_movements_together_with_type_tags():
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 7, 8, 2); seed_whales(s, now)
    h = nb(rc.build(now).html); top = h.split("<b>Top moves</b>")[1].split("<b>Net exchange flow</b>")[0]
    assert top.index("$3.03B") < top.index("$1.74B") < top.index("$90M") < top.index("$70M") < top.index("$24M")                  # one ranking, by size
    assert "· 🏦 Binance internal" in top and "· 🏦 Binance external" in top and "$7.8M" not in top and "$7e9" not in top and "7B" not in top   # 5 shown; the >24h row is excluded
    cfg["recap"]["top_moves"] = 8; h2 = nb(Recap_for(cfg, s, rc).build(now).html); t2 = h2.split("<b>Top moves</b>")[1].split("<b>Net exchange flow</b>")[0]
    assert "MM · exchange" in t2 and "MM · unlabeled" in t2
def Recap_for(cfg, s, rc):
    from mmwatcher.recap import Recap
    return Recap(cfg, s, rc.reg, rc.fmt, [], None, None)
def test_recap_whale_section_separate_and_not_in_net():
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 7, 8, 2); seed_whales(s, now)
    m = rc.build(now); h = nb(m.html); vis = h.split("<blockquote expandable>")[0]
    sec = vis.split("<b>Exchange whale moves</b>")[1].replace("<b>", "").replace("</b>", "")
    assert "Binance" in sec and "internal reshuffle: $4.86B (3)" in sec and "apparent external: $24M (1)" in sec and "Kraken" in sec and "$70M (1)" in sec
    net = vis.split("<b>Net exchange flow</b>")[1].split("Exchange whale moves")[0]; assert "Wintermute" in net and "B" not in net.replace("Binance", "") and "$3" not in net
    assert "not in net · internal = not a trade" in vis
    for ln in visible_lines(m.html): assert len(ln) <= 60, ln
    assert "Exchange whale moves" not in nb(F(exchange_whales=False).message([A(1)], None, MKT).html)
def test_recap_flag_off_matches_old_behaviour():
    cfg, s, rec, rc = recap_env(); now = cst(2026, 12, 7, 8, 2); seed_whales(s, now); rc.fmt.o["exchange_whales"] = False
    h = nb(rc.build(now).html); assert "Exchange whale" not in h and "$3.03B" not in h and "🏦" not in h

# ------------------------------------------------------------------ scoreboard + leaderboard
def test_scoreboard_has_whale_section_outside_the_net():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed_whales(s, now)
    m, _ = sb.build(now); vis, det = nb(m.html).split("<blockquote expandable>")
    assert "🏦 Exchange whales: internal $4.93B" in vis and "external $24M" in vis and "(own section, not in net)" in vis
    assert "<b>Exchange whale moves</b> · 24h (not in net)" in det and "apparent external: $24M (1)" in det.replace("<b>", "").replace("</b>", "")
    assert "All: net +$7.8M" in det                                                                          # MM net is only the MM deposit
def test_leaderboard_whale_section_is_separate_and_windows_totals_untouched():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed_whales(s, now)
    lb = Leaderboard(cfg, s, sb.reg, sb.fmt); d = lb.build(now)
    assert d["totals"]["24h"] == {"dep": 7_800_000, "wd": 0, "net": 7_800_000}
    ew = d["exchange_whales"]; w = ew["windows"]["24h"]
    assert w["exchanges"]["Binance"]["internal"] == {"usd": 4_860_000_000, "n": 3} and w["exchanges"]["Binance"]["external"] == {"usd": 24_000_000, "n": 1}
    assert w["exchanges"]["Kraken"]["internal"]["n"] == 1 and w["totals"]["all"]["n"] == 5 and w["totals"]["internal"]["usd"] == 4_930_000_000
    assert w["largest"][0]["usd"] == 3_030_000_000 and w["largest"][0]["class"] == "internal" and w["largest"][0]["url"].startswith("https://mempool.space/tx/")
    assert ew["windows"]["7d"]["totals"]["all"]["n"] == 6 and ew["windows"]["1h"]["totals"]["all"]["n"] == 4 and "not a trade" in ew["note"]
    json.dumps(d); cfg["features"]["exchange_whales"] = False; assert "exchange_whales" not in lb.build(now)
def test_leaderboard_page_renders_whale_section():
    html = open(os.path.join(os.path.dirname(__file__), "..", "pages", "index.html")).read()
    for needle in ("exchange_whales", "Exchange whale moves", "renderWhales", "Largest moves", 'id="whales"'): assert needle in html

# ------------------------------------------------------------------ capped batches
def test_notify_tier_whale_beats_older_silent_flows_in_a_capped_batch():
    cfg = cfgmod.load("/x"); cfg["batching"]["max_lines_per_message"] = 1
    s = State(":memory:"); rec = Rec(); b = Batcher(cfg, s, Formatter(cfgmod.formatter_opts(cfg)), [rec])
    old, whale = A(1, usd=800_000, sym="ETH", ts=time.time() - 900, tier="silent"), W(2, usd=2e9, ts=time.time() - 60, tier="notify")
    for a in (old, whale): a.queued_at = 0; s.pending_add(a)
    cfg["batching"]["max_messages_per_hour"] = 1; b.flush(force=True)
    assert "internal move" in rec.msgs[0].html and rec.msgs[0].silent is False
def test_silent_whales_do_not_crowd_out_core_flows_but_do_not_starve():
    cfg = cfgmod.load("/x"); cfg["batching"]["max_lines_per_message"] = 1; cfg["batching"]["max_messages_per_hour"] = 1
    s = State(":memory:"); rec = Rec(); b = Batcher(cfg, s, Formatter(cfgmod.formatter_opts(cfg)), [rec])
    now = time.time(); whale, flow = W(1, usd=30e6, ts=now - 900, tier="silent"), A(2, usd=800_000, sym="ETH", ts=now - 60, tier="silent")
    for a in (whale, flow): a.queued_at = 0; s.pending_add(a)
    b.flush(force=True); assert "Wintermute" in rec.msgs[0].html and "internal" not in rec.msgs[0].html           # younger core flow goes first
    s2 = State(":memory:"); rec2 = Rec(); b2 = Batcher(cfg, s2, Formatter(cfgmod.formatter_opts(cfg)), [rec2])
    whale2, flow2 = W(3, usd=30e6, ts=now - 3600, tier="silent"), A(4, usd=800_000, sym="ETH", ts=now - 1800, tier="silent")      # whale waited > promote_after_min
    for a in (whale2, flow2): a.queued_at = 0; s2.pending_add(a)
    b2.flush(force=True); assert "internal" in rec2.msgs[0].html                                                  # oldest-first once promoted
def test_whale_rows_are_logged_even_when_the_cap_holds_them_back():
    cfg = cfgmod.load("/x"); s = State(":memory:"); b = Batcher(cfg, s, Formatter(cfgmod.formatter_opts(cfg)), [Rec()])
    a = W(1, usd=2e9, tier="", ts=time.time()); b.queue([a]); assert s.alerts_where("kind='bmove'")[0].usd == 2e9 and a.tier == "notify"

# ------------------------------------------------------------------ backfill: old 'external' rows that were really internal
def test_backfill_reclassifies_old_external_cold_rows_once(cfg, wreg):
    s = State(":memory:"); now = time.time()
    old = A(1, kind="bmove", entity="Binance cold wallet → external address(es)", cp="", wallet="", extra="possible large withdrawal/OTC; not necessarily a sale",
            usd=1_760_000_000, amount=40000.0, tx="aa" * 32, key="btc:" + "aa" * 32, ts=now - 100)
    hot = A(2, kind="bmove", entity="Binance hot wallet → external address(es)", cp="", wallet="", usd=20e6, amount=450.0, tx="bb" * 32, key="btc:" + "bb" * 32, ts=now - 100)
    for a in (old, hot): s.log_alert(a)
    calls = []
    def fetch(txid):
        calls.append(txid)
        return {"txid": txid, "status": {"block_time": 1}, "vin": [{"prevout": {"scriptpubkey_address": BIN_COLD, "value": sat(40000)}}],
                "vout": [{"scriptpubkey_address": NEW_COLD, "value": sat(39999.9)}]}
    cfg2 = cfgmod.load("/x"); bf = Backfill(s, wreg, cfg2)
    assert bf.run_bmoves(fetch) == 1 and calls == ["aa" * 32]                                                     # hot-wallet withdrawals are never re-checked
    row = s.alerts_where("key=?", (old.key,))[0]; assert row.entity == "Binance internal: cold → cold" and row.cp_kind == "internal" and row.usd == 1_760_000_000
    assert bf.run_bmoves(fetch) == 0 and calls == ["aa" * 32]                                                     # signature set: no refetch
    assert whales.summary(whales.rows(s, 0, now + 1))["internal"][1] == 1
def test_backfill_retries_after_a_failed_fetch(cfg, wreg):
    s = State(":memory:"); a = A(1, kind="bmove", entity="Binance cold wallet → external address(es)", cp="", wallet="", usd=1e9, amount=22000.0, tx="cc" * 32, key="btc:" + "cc" * 32)
    s.log_alert(a); bf = Backfill(s, wreg, cfgmod.load("/x")); n = []
    assert bf.run_bmoves(lambda t: (n.append(t), None)[1]) == 0 and s.get("backfill:bmove_sig") is None
    assert bf.run_bmoves(lambda t: (n.append(t), None)[1]) == 0 and len(n) == 2                                    # retried
