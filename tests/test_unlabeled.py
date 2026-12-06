"""Transfers to / from UNLABELED wallets as their own category + broader exchange-tag matching (labels.py, backfill.py)."""
import csv, json, os, tempfile, time
from types import SimpleNamespace
import pytest
from conftest import *
from mmwatcher import config as cfgmod
from mmwatcher.backfill import Backfill
from mmwatcher.batcher import Batcher
from mmwatcher.chains.evm import EvmChain
from mmwatcher.formatter import Formatter
from mmwatcher.http import Backoff
from mmwatcher.labels import AddressLabels, canon_exchange, exchange_from_tags, is_forwarder_name
from mmwatcher.leaderboard import Leaderboard
from mmwatcher.models import Alert, Counterparty, Transfer
from mmwatcher.registry import Registry
from mmwatcher.rules import Rules
from mmwatcher.state import State
from test_redesign import A, F, MKT, Rec, nb, visible_lines, sb_env, recap_env, cst

UNK = "0x" + "22" * 20
def T(direction, usd, cp, sym="USDC", wallet=WM_ETH, entity="Wintermute", chain="ethereum", **cpkw):
    return Transfer(chain, "0xtx", 1000.0, "k", entity, wallet, direction, sym, usd, usd, [Counterparty(cp, usd, **cpkw)])

# ------------------------------------------------------------------ tag matching
def tag(slug, typ="generic", name=None, meta=None): return {"slug": slug, "tagType": typ, "name": name or slug, "meta": meta if meta is not None else {}}
def test_deposit_address_and_hot_wallet_tags_count_as_exchange():
    okx = {"tags": [tag("okx-deposit", "name", "OKX Deposit", json.dumps({"cexDeposit": True})), tag("deposit-address"), tag("okx", "protocol", "OKX Dep")]}      # metadata service: meta is a JSON string
    assert exchange_from_tags(okx) == "OKX"
    kr = {"tags": [tag("hot-wallet"), tag("kraken", "protocol", "Kraken"), tag("kraken-hot-wallet-5", "name", "Kraken: Hot Wallet 5")]}
    assert exchange_from_tags(kr) == "Kraken"
    real = {"tags": [tag("kraken-hot-wallet-5", "name", "Kraken: Hot Wallet 5", json.dumps({"tooltipUrl": "https://www.kraken.com/"})), tag("kraken", "protocol", "Kraken")]}   # as served: no generic slug
    assert exchange_from_tags(real) == "Kraken"
    assert exchange_from_tags({"metadata": {"tags": [tag("hot-wallet"), tag("x", "name", "Crypto.com Exchange: Hot Wallet")]}}) == "Crypto.com"   # embedded shape
    assert exchange_from_tags({"tags": [tag("hot-wallet"), tag("bitvavo", "protocol", "Bitvavo 15")]}) == "Bitvavo"
def test_unrelated_or_unflagged_tags_do_not_count():
    assert exchange_from_tags({"tags": [tag("hot-wallet"), tag("w", "name", "Wintermute 4")]}) is None                 # not an exchange name
    assert exchange_from_tags({"tags": [tag("bitget-wallet", "name", "Bitget Wallet Token")]}) is None               # no exchange flag
    assert exchange_from_tags({"tags": [tag("deposit-address"), tag("b", "name", "Beacon Deposit Contract")]}) is None
    assert exchange_from_tags({"tags": [tag("kraken", "protocol", "Kraken"), tag("k", "name", "Kraken Staking")]}) is None            # venue name, but not a venue wallet
    assert exchange_from_tags({"tags": []}) is None and exchange_from_tags(None) is None
    assert canon_exchange("Coinbase Commerce") is None and canon_exchange("Coinbase10") == "Coinbase" and canon_exchange("OKX Deposit") == "OKX"
def test_generic_exchange_tag_keeps_unlisted_venue_name():
    assert exchange_from_tags({"tags": [tag("exchange"), tag("x", "name", "SmallEx: Hot Wallet 3", {"main_entity": "SmallEx"})]}) == "SmallEx"
def test_forwarder_names():
    assert is_forwarder_name("Forwarder") and is_forwarder_name("DepositForwarder")
    assert not is_forwarder_name("Uniswap V3 Router") and not is_forwarder_name("Beacon Deposit Contract") and not is_forwarder_name(None) and not is_forwarder_name("")

# ------------------------------------------------------------------ cached batch lookup
class FakeHttp:
    def __init__(self, tags=None, fail=False): self.calls, self.tags, self.fail = [], tags or {}, fail
    def get(self, src, url, params=None, **kw):
        self.calls.append((src, params))
        if self.fail: raise Backoff("down")
        return {"addresses": {a: {"tags": self.tags[a]} for a in params["addresses"].split(",") if a in self.tags}}
OKX_TAGS = [tag("okx-deposit", "name", "OKX Deposit", json.dumps({"cexDeposit": True}))]
def labels(http, **over):
    cfg = cfgmod.load("/x"); cfg["labels"].update(over); return AddressLabels(cfg, State(":memory:"), http)
def test_lookup_batches_caches_hits_and_misses():
    a, b = "0x" + "aa" * 20, "0x" + "bb" * 20
    h = FakeHttp({a: OKX_TAGS}); lab = labels(h)
    assert lab.resolve("ethereum", [a, b.upper().replace("0X", "0x")]) == {a: "OKX", b: None}
    assert len(h.calls) == 1 and h.calls[0][1]["chainId"] == 1 and set(h.calls[0][1]["addresses"].split(",")) == {a, b}      # one batched call, lowercase
    assert lab.resolve("ethereum", [a, b]) == {a: "OKX", b: None} and len(h.calls) == 1                               # served from the cache
def test_lookup_failure_is_not_cached_and_budget_is_respected():
    a, b, c = ("0x" + x * 20 for x in ("aa", "bb", "cc"))
    lab = labels(FakeHttp(fail=True)); assert lab.resolve("ethereum", [a]) == {}                                      # unknown this run, retried next run
    assert lab.state.label_get("ethereum", [a]) == {}
    h = FakeHttp({a: OKX_TAGS}); lab = labels(h, max_lookups_per_run=2, batch=1)
    assert lab.resolve("ethereum", [a, b, c]) == {a: "OKX", b: None} and len(h.calls) == 2                            # c stays unchecked (not cached as 'no')
    assert lab.resolve("ethereum", [c]) == {}                                                                         # budget used up for this run
    lab.begin_run(); assert lab.resolve("ethereum", [c]) == {c: None}
def test_lookup_disabled_and_unknown_chain():
    h = FakeHttp({}); assert labels(h, enabled=False).resolve("ethereum", ["0x1"]) == {} and labels(h).resolve("solana", ["x"]) == {} and h.calls == []

def test_evm_chain_attaches_exchange_tag_to_untagged_counterparties(reg):
    dep, other, small = "0x" + "aa" * 20, "0x" + "bb" * 20, "0x" + "cc" * 20
    h = FakeHttp({dep: OKX_TAGS}); lab = labels(h)
    ch = EvmChain.__new__(EvmChain); ch.name = "ethereum"; ch.ctx = SimpleNamespace(cfg=lab.cfg, registry=reg, labels=lab)
    mk = lambda cp, usd, **kw: (None, T("sent", usd, cp, **kw))
    fresh = [mk(dep, 2_000_000), mk(other, 3_000_000), mk(small, 1_000), mk(BIN_ETH, 4_000_000), (None, None)]
    ch._label_counterparties(fresh)
    assert [t.counterparties[0].exchange_tag for _, t in fresh[:4]] == ["OKX", None, None, None]
    asked = set(h.calls[0][1]["addresses"].split(","))
    assert asked == {dep, other}                                                                                      # not the sub-floor one, not the already-known Binance
    a = Rules(lab.cfg, reg, lambda: 1.0).evaluate(fresh[0][1]); assert a.kind == "deposit" and a.cp == "OKX" and a.cp_kind == "exchange"

# ------------------------------------------------------------------ rules: classes
@pytest.fixture
def rules(cfg, reg): return Rules(cfg, reg, lambda: 44000.0)
def test_unlabeled_outflow_and_inflow_are_own_category(rules):
    a = rules.evaluate(T("sent", 2_000_000, UNK)); assert a.kind == "out" and a.cp_kind == "unknown" and a.cp_addr == UNK and a.cp.startswith("0x2222")
    b = rules.evaluate(T("recv", 1_500_000, UNK)); assert b.kind == "in" and b.cp_kind == "unknown"
def test_unlabeled_transfers_keep_the_existing_thresholds(rules):
    assert rules.evaluate(T("sent", 999_999, UNK)).sub                       # $25k-$1M: recorded + aggregated, never posted alone
    assert rules.evaluate(T("sent", 24_999, UNK)) is None
    assert rules.evaluate(T("sent", 9_000_000, UNK)).tier == ""              # tiering happens in the engine (tiers.py), unchanged
def test_exchange_firm_and_internal_classes(rules):
    assert rules.evaluate(T("sent", 2_000_000, BIN_ETH)).cp_kind == "exchange"
    f = rules.evaluate(T("sent", 2_000_000, JUMP_ETH)); assert f.kind == "out" and f.cp_kind == "firm" and f.cp == "Jump Trading"
    assert rules.evaluate(T("sent", 9_000_000, WM2_ETH)) is None             # hop between one firm's own tracked wallets: suppressed
def test_named_deposit_forwarder_contract_is_tracked_but_dex_router_is_not(rules, cfg):
    a = rules.evaluate(T("sent", 2_000_000, "0x" + "55" * 20, is_contract=True, label="Forwarder")); assert a.kind == "out" and a.cp == "Forwarder" and a.cp_kind == "unknown"
    assert rules.evaluate(T("sent", 5_000_000, "0x" + "56" * 20, is_contract=True, label="Uniswap V3 Router")) is None
    assert rules.evaluate(T("sent", 5_000_000, "0x" + "57" * 20, is_contract=True)) is None                      # unnamed contract
    cfg["features"]["unknown_flows"] = False
    assert rules.evaluate(T("sent", 2_000_000, "0x" + "55" * 20, is_contract=True, label="Forwarder")) is None
def test_bitcoin_unlabeled_classes(rules):
    from mmwatcher.models import UtxoTx
    sat = lambda b: int(b * 1e8); other = "bc1qunlabeledunlabeledunlabeledunlabeledxx"
    a = rules.evaluate(UtxoTx("u1", 1.0, {WM_BTC: sat(100)}, {other: sat(60), WM_BTC: sat(39.9)}))
    assert a.kind == "out" and a.cp_kind == "unknown" and a.cp_addr == other
    b = rules.evaluate(UtxoTx("u2", 1.0, {other: sat(60)}, {WM_BTC: sat(59.9)})); assert b.kind == "in" and b.cp_kind == "unknown"
def test_aggregate_keeps_counterparty_class():
    from mmwatcher.aggregate import Aggregator
    cfg = cfgmod.load("/x"); ag = Aggregator(cfg, State(":memory:")); r = None
    for i in range(2): r = ag.add(A(i, kind="out", usd=600_000, sym="ETH", cp="0x2222…2222", cp_kind="unknown", cp_addr=UNK, key=f"p{i}", sub=True)) or r
    assert r and r.parts and r.cp_kind == "unknown" and r.cp_addr == UNK

# ------------------------------------------------------------------ cards
def U(i=1, kind="out", **kw):
    d = dict(usd=2_400_000, sym="USDC", cp="0x2222…2222", cp_kind="unknown", cp_addr=UNK, amount=2.4e6); d.update(kw); return A(i, kind=kind, **d)
def test_unlabeled_card_label_note_and_width():
    m = F().message([U(1, size_mult=3.1)], None, MKT); h = nb(m.html)
    assert "to unknown wallet · possible client/OTC\n🟥🟥⬜⬜⬜ 3.1×" in h and "Wintermute → 0x2222…2222" in h
    assert "possible sell" not in h and "possible buy" not in h and "not matched to an\nexchange or a tracked firm" in h
    assert f'<a href="https://etherscan.io/address/{UNK}">👤</a>' in m.html
    assert "from unknown wallet · possible client/OTC" in nb(F().message([U(2, "in")], None, MKT).html)
    for ln in visible_lines(m.html): assert len(ln) <= 60, ln
    assert "unknown" not in nb(F().message([A(3, kind="out", cp="0x2222…2222")], None, MKT).html)        # legacy row without a class: unchanged card
    assert "unknown wallet" not in F(unknown_flows=False).message([U(4)], None, MKT).html                   # flag off
def test_exchange_cards_unchanged_and_plain_line_wording():
    m = F().message([A(1)], None, MKT); assert "unknown" not in m.html and "Unlabeled" not in m.html
    assert "to unknown wallet, possible client/OTC" in F().text(U(5)) and "from unknown wallet, possible client/OTC" in F().text(U(6, "in"))
    assert "possible buy" not in F().text(U(5)) and "possible sell" not in F().text(U(5))
def test_unlabeled_alerts_do_not_crowd_out_exchange_flows_in_a_capped_batch():
    cfg = cfgmod.load("/x"); cfg["batching"]["max_lines_per_message"] = 1
    s = State(":memory:"); rec = Rec(); b = Batcher(cfg, s, Formatter(cfgmod.formatter_opts(cfg)), [rec])
    old, new = U(1, ts=time.time() - 900, tier="silent"), A(2, usd=800_000, sym="ETH", ts=time.time() - 60, tier="silent")      # unlabeled is OLDER
    for a in (old, new): a.queued_at = 0; s.pending_add(a)
    cfg["batching"]["max_messages_per_hour"] = 1; b.flush(force=True)
    assert "Binance" in rec.msgs[0].html and "unknown wallet" not in rec.msgs[0].html

# ------------------------------------------------------------------ flow tables
def seed_flows(s, now):
    rows = [A(1, kind="deposit", usd=7_800_000, ts=now - 3600), A(2, kind="withdrawal", usd=1_200_000, ts=now - 7200, key="k2"),
            U(3, ts=now - 600, key="u3"), U(4, "in", usd=500_000, ts=now - 900, key="u4"),
            A(5, kind="out", usd=3_000_000, cp="Jump Trading", cp_kind="firm", ts=now - 100, key="f5"),               # another tracked firm: in neither table
            A(6, kind="out", usd=4_000_000, cp="Jump Trading", ts=now - 100, key="f6"),                                 # legacy row (no class) whose label is a tracked firm
            A(7, kind="out", usd=1_100_000, cp="0x9999…9999", ts=now - 100, key="l7", sym="ETH"),                       # legacy unlabeled row
            A(8, kind="out", usd=9_000_000, cp_kind="unknown", ts=now - 100, key="agg:x", cp="0x2222…2222"),           # aggregate row: parts are logged individually
            A(9, kind="out", usd=6_000_000, cp_kind="unknown", ts=now - 90_000, key="old", cp="0x2222…2222")]          # outside 24h
    for a in rows: s.log_alert(a)
def test_leaderboard_has_separate_unlabeled_columns_and_exchange_net_is_untouched():
    cfg, s, rec, sb = sb_env(); now = time.time(); seed_flows(s, now)
    d = Leaderboard(cfg, s, sb.reg, sb.fmt).build(now); wm = next(f for f in d["firms"] if f["entity"] == "Wintermute")
    assert wm["windows"]["24h"] == {"dep": 7_800_000, "wd": 1_200_000, "net": 6_600_000}                              # exchange net: no unlabeled money in it
    assert wm["unlabeled"]["24h"] == {"out": 3_500_000, "in": 500_000, "net": 3_000_000}
    assert wm["unlabeled"]["1h"]["out"] == 3_500_000 and wm["unlabeled"]["30d"]["out"] == 3_500_000 + 6_000_000
    brk = {(b["chain"], b["symbol"]): b for b in wm["unlabeled_breakdown"]["24h"]}
    assert brk[("ethereum", "USDC")]["out"] == 2_400_000 and brk[("ethereum", "USDC")]["in"] == 500_000 and brk[("ethereum", "ETH")]["out"] == 1_100_000
    assert d["totals"]["24h"] == {"dep": 7_800_000, "wd": 1_200_000, "net": 6_600_000}
    assert d["totals_unlabeled"]["24h"]["out"] == 3_500_000 and "client/OTC" in d["note_unlabeled"] and "%" not in json.dumps(d["note_unlabeled"])
    jump = next(f for f in d["firms"] if f["entity"] == "Jump Trading"); assert jump["unlabeled"]["24h"] == {"out": 0, "in": 0, "net": 0}
    cfg["features"]["unknown_flows"] = False
    off = Leaderboard(cfg, s, sb.reg, sb.fmt).build(now); assert "unlabeled" not in off["firms"][0] and "totals_unlabeled" not in off
def test_leaderboard_page_has_unlabeled_columns():
    html = open(os.path.join(os.path.dirname(__file__), "..", "pages", "index.html")).read()
    for needle in ("unlabeled_breakdown", "totals_unlabeled", "to unlabeled wallets", "data-sort=\"uout\"", "Unlabeled wallets"): assert needle in html
def test_scoreboard_and_recap_list_unlabeled_separately():
    cfg, s, rec, sb = sb_env(); now = cst(2026, 12, 6, 8, 2); seed_flows(s, now)
    m, _ = sb.build(now); vis, det = m.html.split("<blockquote expandable>")
    assert "+$6.6M" in vis and "Unlabeled" not in vis and "<b>Unlabeled wallets</b> (not in net)" in det and "Wintermute: to $3.5M · from $500K" in nb(det)
    for ln in visible_lines(m.html): assert len(ln) <= 60, ln
    cfg, s, rec, rc = recap_env(); seed_flows(s, now); h = nb(rc.build(now).html)
    assert "<b>Unlabeled wallets</b>\nsent to · received from (not in net)" in h and "Wintermute: <b>$3.5M</b> · $500K" in h
    for ln in visible_lines(rc.build(now).html): assert len(ln) <= 60, ln
    rc.fmt.o["unknown_flows"] = False; assert "Unlabeled wallets" not in rc.build(now).html

# ------------------------------------------------------------------ backfill
def backfill_env():
    d = tempfile.mkdtemp(); EX, MINE, OTHER = "0x" + "ab" * 20, "0x" + "cd" * 20, "0x" + "ef" * 20
    with open(os.path.join(d, "w.csv"), "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["enabled", "entity", "chain", "address", "label", "confidence"])
        w.writerows([[1, "B2C2", "ethereum", WM_ETH, "", "high"], [1, "B2C2", "ethereum", MINE, "", "high"], [1, "Jump Trading", "ethereum", OTHER, "", "high"]])
    with open(os.path.join(d, "e.csv"), "w", newline="") as fh:
        w = csv.writer(fh); w.writerow(["chain", "address", "exchange", "kind", "confidence", "por_balance_btc", "source", "source_link"]); w.writerow(["ethereum", EX, "OKX", "deposit", "high", "", "t", "t"])
    reg = Registry(d, "w.csv", ["e.csv"]); s = State(":memory:"); cfg = cfgmod.load("/x")
    sh = lambda a: a[:6] + "…" + a[-4:]
    rows = [Alert(key="x1", ts=time.time() - 100, chain="ethereum", kind="out", entity="B2C2", cp=sh(EX.upper().replace("0X", "0x")), usd=2e6, amt="2M USDC", tx="0x1", symbol="USDC"),
            Alert(key="x2", ts=time.time() - 100, chain="ethereum", kind="in", entity="B2C2", cp=sh(EX), usd=3e6, amt="3M USDC", tx="0x2", symbol="USDC"),
            Alert(key="x3", ts=time.time() - 100, chain="ethereum", kind="out", entity="B2C2", cp=sh(MINE), usd=4e6, amt="4M USDC", tx="0x3", symbol="USDC"),
            Alert(key="x4", ts=time.time() - 100, chain="ethereum", kind="out", entity="B2C2", cp=sh(OTHER), usd=5e6, amt="5M USDC", tx="0x4", symbol="USDC"),
            Alert(key="x5", ts=time.time() - 100, chain="ethereum", kind="out", entity="B2C2", cp="0x7777…7777", usd=6e6, amt="6M USDC", tx="0x5", symbol="USDC")]
    for a in rows: s.log_alert(a)
    return cfg, s, reg
def test_backfill_reclassifies_old_rows_once():
    cfg, s, reg = backfill_env(); assert Backfill(s, reg, cfg).run() == 5
    g = lambda k: s.alerts_where("key=?", (k,))[0]
    assert (g("x1").kind, g("x1").cp, g("x1").cp_kind) == ("deposit", "OKX", "exchange") and (g("x2").kind, g("x2").cp) == ("withdrawal", "OKX")
    assert g("x3").kind == "internal" and g("x4").cp_kind == "firm" and g("x5").cp_kind == "unknown"
    assert s.flow_sums("B2C2", 0, time.time() + 9) == (2e6, 3e6)                                  # exchange flows now include the old rows
    rows = s.unknown_rows("B2C2", 0, time.time() + 9, {"B2C2", "Jump Trading"}); assert [(r[1], r[2]) for r in rows] == [("out", 6e6)]      # only the truly unlabeled wallet
    assert Backfill(s, reg, cfg).run() == 0                                                         # idempotent: unchanged lists -> no-op
    cfg["features"]["unknown_flows"] = False; s2 = backfill_env()[1]; assert Backfill(s2, reg, cfg).run() == 0
def test_reclassified_rows_never_trigger_matched_flow_edits():
    from mmwatcher.matched import Matcher
    cfg, s, reg = backfill_env(); Backfill(s, reg, cfg).run()
    now = time.time(); stable = A(10, kind="withdrawal", usd=2e6, sym="USDC", cp="OKX", entity="B2C2", ts=now); stable.queued_at = 0
    tok = A(11, kind="deposit", usd=2e6, sym="ETH", cp="OKX", entity="B2C2", ts=now - 60, key="t1"); s.log_alert(tok)
    assert Matcher(cfg, s, []).check(stable) is not None                                           # control: a normal earlier alert matches
    s.db.execute("DELETE FROM alerts_log WHERE key='t1'"); s.log_alert(Alert(**{**tok.to_dict(), "extra": "reclassified"}))
    assert Matcher(cfg, s, []).check(stable) is None
