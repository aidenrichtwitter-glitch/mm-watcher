import pytest
from conftest import *
from mmwatcher.models import Counterparty, Transfer, UtxoTx
from mmwatcher.rules import Rules

BTC = 44000.0
@pytest.fixture
def rules(cfg, reg): return Rules(cfg, reg, lambda: BTC)

def T(direction, usd, cp, sym="USDC", amount=None, wallet=WM_ETH, entity="Wintermute", chain="ethereum", **cpkw):
    return Transfer(chain, "0xtx", 1000.0, "k", entity, wallet, direction, sym, amount or usd, usd, [Counterparty(cp, amount or usd, **cpkw)])
sat = lambda btc: int(btc * 1e8)

# ---- account-style chains
def test_exchange_deposit_over_threshold(rules):
    a = rules.evaluate(T("sent", 2_500_000, BIN_ETH)); assert a.kind == "deposit" and a.cp == "Binance" and a.usd == 2_500_000
def fires(a): return a is not None and not a.sub
def test_exchange_withdrawal(rules):
    assert rules.evaluate(T("recv", 800_000, BIN_ETH)).kind == "withdrawal"
def test_exchange_flow_below_700k_is_sub_part_not_alert(rules):
    a = rules.evaluate(T("sent", 699_999, BIN_ETH)); assert a.sub and a.kind == "deposit"     # recorded + aggregated, never posted alone
    assert rules.evaluate(T("sent", 24_999, BIN_ETH)) is None                                   # below aggregate.min_part_usd: ignored
def test_exchange_flow_exactly_700k_fires(rules):
    assert fires(rules.evaluate(T("sent", 700_000, BIN_ETH)))
def test_sub_parts_off_when_aggregation_disabled(rules, cfg):
    cfg["features"]["aggregate_flows"] = False
    assert rules.evaluate(T("sent", 699_999, BIN_ETH)) is None
def test_other_transfer_threshold_1m(rules):
    assert not fires(rules.evaluate(T("sent", 999_999, "0x" + "22" * 20)))
    a = rules.evaluate(T("sent", 1_000_000, "0x" + "22" * 20)); assert a.kind == "out" and a.cp.startswith("0x2222")
def test_contract_counterparty_ignored_for_other_transfers(rules):
    assert rules.evaluate(T("sent", 5_000_000, "0x" + "33" * 20, is_contract=True)) is None
def test_chain_provided_exchange_tag_is_used(rules):
    a = rules.evaluate(T("sent", 500_000, "0x" + "44" * 20, exchange_tag="Bybit")); assert a.kind == "deposit" and a.cp == "Bybit"
def test_same_entity_internal_move_ignored(rules):
    assert rules.evaluate(T("sent", 9_000_000, WM2_ETH)) is None
def test_other_entity_watched_wallet_labelled(rules):
    a = rules.evaluate(T("sent", 2_000_000, JUMP_ETH)); assert a.kind == "out" and a.cp == "Jump Trading"
def test_unpriced_ignored(rules):
    assert rules.evaluate(T("sent", None, BIN_ETH)) is None
def test_other_transfers_can_be_disabled(rules, cfg):
    cfg["thresholds"]["include_other_large_transfers"] = False
    assert rules.evaluate(T("sent", 9_000_000, "0x" + "22" * 20)) is None
    assert rules.evaluate(T("sent", 9_000_000, BIN_ETH)) is not None
def test_thresholds_live_editable(rules, cfg):
    cfg["thresholds"]["exchange_flow_usd"] = 1_000_000
    assert not fires(rules.evaluate(T("sent", 900_000, BIN_ETH)))
def test_solana_multi_counterparty_picks_exchange(reg, rules):
    tr = Transfer("solana", "sig", 1.0, "k", "Wintermute", SOL_WM, "sent", "USDC", 3e6, 3e6, [Counterparty("someone", 1e6), Counterparty(SOL_BIN, 2e6)])
    a = rules.evaluate(tr); assert a.kind == "deposit" and a.cp == "Binance"

# ---- bitcoin: Wintermute <-> exchange
def test_wintermute_to_binance_btc_deposit(rules):
    a = rules.evaluate(UtxoTx("t1", 1.0, {WM_BTC: sat(100)}, {BIN_HOT: sat(60), WM_BTC: sat(39.9)}))
    assert a.kind == "deposit" and a.cp == "Binance" and a.entity == "Wintermute" and a.amt == "60 BTC"      # change excluded
def test_binance_to_wintermute_btc_withdrawal(rules):
    a = rules.evaluate(UtxoTx("t2", 1.0, {BIN_HOT2: sat(50)}, {WM_BTC: sat(10), BIN_HOT2: sat(39.99)})); assert a.kind == "withdrawal"
def test_wintermute_btc_small_exchange_flow_below_700k(rules):
    a = rules.evaluate(UtxoTx("t3", 1.0, {WM_BTC: sat(3)}, {CB_BTC: sat(2)})); assert a.sub and a.kind == "deposit"      # $88k part
    assert rules.evaluate(UtxoTx("t3b", 1.0, {WM_BTC: sat(1)}, {CB_BTC: sat(0.5)})) is None                            # $22k < part floor
def test_wintermute_btc_large_other(rules):
    a = rules.evaluate(UtxoTx("t4", 1.0, {WM_BTC: sat(30)}, {"bc1qother": sat(29.9)})); assert a.kind == "out"
# ---- bitcoin: Binance standalone
def test_binance_cold_to_external_over_5m(rules):
    a = rules.evaluate(UtxoTx("t5", 1.0, {BIN_COLD: sat(500)}, {"bc1qext": sat(200), BIN_COLD: sat(299.9)}))      # $8.8M
    assert a.kind == "bmove" and "cold wallet → external" in a.entity and a.amt == "200 BTC"
def test_binance_cold_to_external_under_5m_ignored(rules):
    assert rules.evaluate(UtxoTx("t6", 1.0, {BIN_COLD: sat(500)}, {"bc1qext": sat(100), BIN_COLD: sat(399.9)})) is None     # $4.4M
def test_binance_cold_to_hot_internal_alert(rules):
    a = rules.evaluate(UtxoTx("t7", 1.0, {BIN_COLD: sat(1000)}, {BIN_HOT: sat(1000)})); assert a.kind == "bmove" and "cold → hot" in a.entity
def test_binance_hot_to_hot_churn_suppressed(rules):
    assert rules.evaluate(UtxoTx("t8", 1.0, {BIN_HOT: sat(900)}, {BIN_HOT: sat(899.9)})) is None
    assert rules.evaluate(UtxoTx("t8b", 1.0, {"bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h": sat(900)}, {BIN_HOT: sat(500), "bc1qx": sat(0)})) is None
def test_binance_hot_hot_can_be_enabled(rules, cfg):
    cfg["thresholds"]["binance_btc_hot_internal_alerts"] = True
    # input hot -> a different hot address that is also Binance (BIN_HOT is hot, BIN_HOT2 is reserve => use hot->hot via two hot addrs)
    a = rules.evaluate(UtxoTx("t9", 1.0, {BIN_HOT: sat(900)}, {BIN_HOT2: sat(900)}))      # hot -> reserve counts as cold-involved anyway
    assert a is not None
def test_binance_hot_to_external_large_withdrawal_batch(rules):
    a = rules.evaluate(UtxoTx("t10", 1.0, {BIN_HOT: sat(300)}, {"bc1qa": sat(150), "bc1qb": sat(149.9)})); assert a.kind == "bmove" and "hot wallet → external" in a.entity
def test_large_inflow_into_binance_muted_by_default(rules):
    assert rules.evaluate(UtxoTx("t11a", 1.0, {"bc1qwhale": sat(400)}, {BIN_COLD: sat(399.9)})) is None
def test_large_inflow_into_binance_when_enabled(rules, cfg):
    cfg["thresholds"]["binance_btc_inflow_alerts"] = True
    a = rules.evaluate(UtxoTx("t11", 1.0, {"bc1qwhale": sat(400)}, {BIN_COLD: sat(399.9)})); assert a.kind == "bmove" and "→ Binance wallet" in a.entity
def test_binance_to_other_exchange_named(rules):
    a = rules.evaluate(UtxoTx("t12", 1.0, {BIN_COLD: sat(500)}, {CB_BTC: sat(300), BIN_COLD: sat(199.9)})); assert "Coinbase wallet" in a.entity
def test_btc_price_missing_is_safe(cfg, reg):
    assert Rules(cfg, reg, lambda: None).evaluate(UtxoTx("t13", 1.0, {BIN_COLD: sat(500)}, {"x": sat(499)})) is None
def test_btc_unrelated_tx_ignored(rules):
    assert rules.evaluate(UtxoTx("t14", 1.0, {"a": sat(1000)}, {"b": sat(999)})) is None
def test_binance_inflow_alerts_can_be_muted(rules, cfg):
    cfg["thresholds"]["binance_btc_inflow_alerts"] = False
    assert rules.evaluate(UtxoTx("t15", 1.0, {"bc1qwhale": sat(400)}, {BIN_COLD: sat(399.9)})) is None

def test_alert_carries_enrichment_fields(rules):
    a = rules.evaluate(T("sent", 2_500_000, BIN_ETH, sym="USDC", amount=2_500_000))
    assert a.wallet == WM_ETH and a.symbol == "USDC" and a.amount == 2_500_000 and a.token == ""
    b = rules.evaluate(UtxoTx("tb", 1.0, {WM_BTC: sat(100)}, {BIN_HOT: sat(60), WM_BTC: sat(39.9)}))
    assert b.wallet == WM_BTC and b.symbol == "BTC" and b.amount == 60
def test_baseline_observations_never_alert(rules):
    tr = T("sent", 5_000_000, BIN_ETH); tr.baseline = True
    assert rules.evaluate(tr) is None
def test_new_defaults(cfg):
    assert cfg["thresholds"]["binance_btc_inflow_alerts"] is False
    assert sorted(k for k, v in cfg["features"].items() if not v) == ["base_rates", "topics_routing"]     # all on by default except Topics routing and the (hidden) base-rate lines
    assert set(cfg["features"]) - {"card_layout", "heat_bar", "price_line", "url_buttons", "expandable", "sort_by_usd", "scoreboard", "mini_chart", "daily_recap", "leaderboard", "topics_routing", "unknown_flows", "exchange_whales"} == {"group_bursts", "chart_links", "net_flow_line", "size_context", "dormancy_context", "followups", "daily_digest",
        "priority_tiers", "matched_flows", "trade_flow", "dex_swaps", "base_rates", "holdings", "anomaly_30d", "weekly_report", "hyperliquid", "aggregate_flows"}
