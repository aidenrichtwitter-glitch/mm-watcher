"""Normalisation tests for the data providers + Solana swap filter, using fixture payloads (no network)."""
import time
from mmwatcher.chains.evm_providers import BlockscoutProvider, EtherscanProvider, blockscout_exchange_tag
from mmwatcher.chains.solana import analyze_tx
from mmwatcher.pricing import Pricing
from mmwatcher.registry import WatchRow
from conftest import SOL_WM, SOL_BIN

class FakePricing(Pricing):
    def __init__(self): self._c = {}
    def eth(self): return 1400.0
    def evm_token(self, chain, c): return 1.0
    def sol_symbol(self, m): return "USDC" if m == "USDC" else None
    def sol_mint(self, m): return {"USDC": 1.0}.get(m, 1.0) if m != "So11111111111111111111111111111111111111112" else 50.0

def addr(h, **kw): return {"hash": h, "is_contract": False, **kw}
def test_blockscout_token_transfer_normalisation_and_holder_filter():
    p = BlockscoutProvider(None, FakePricing(), "https://x/api/v2", "ethereum", 300)
    item = {"timestamp": "2026-12-05T01:36:23.000000Z", "transaction_hash": "0xaa", "log_index": 8,
            "from": addr("0xF1", metadata={"tags": [{"slug": "exchange", "tagType": "generic"}, {"tagType": "name", "name": "Bybit: Hot Wallet", "meta": {"main_entity": "Bybit"}}]}),
            "to": addr("0xT0"), "token": {"type": "ERC-20", "symbol": "USDT", "decimals": "6", "exchange_rate": "1.0", "holders_count": "5000"}, "total": {"value": "2500000000000", "decimals": "6"}}
    ev = p.normalize("token", [item])[0]
    assert ev.amount == 2_500_000 and ev.usd == 2_500_000 and ev.fr_exchange == "Bybit" and ev.id == "0xaa:8"
    item["token"]["holders_count"] = "10"; assert p.normalize("token", [item])[0].usd is None      # spam-token guard
def test_blockscout_exchange_tag_requires_exchange_slug():
    assert blockscout_exchange_tag({"metadata": {"tags": [{"slug": "wintermute", "tagType": "name", "name": "Wintermute 4"}]}}) is None
def test_blockscout_native_tx_skips_failed_and_zero():
    p = BlockscoutProvider(None, FakePricing(), "https://x", "ethereum")
    base = {"timestamp": "2026-12-05T01:36:23Z", "hash": "0x1", "from": addr("0xa"), "to": addr("0xb"), "exchange_rate": "1400", "status": "ok"}
    assert p.normalize("tx", [{**base, "value": "0"}, {**base, "value": "1000000000000000000", "status": "error"}]) == []
    assert p.normalize("tx", [{**base, "value": "1000000000000000000"}])[0].usd == 1400
def test_etherscan_token_and_native_normalisation():
    p = EtherscanProvider(None, FakePricing(), "ethereum", 1, "KEY")
    tok = {"timeStamp": "1796434782", "hash": "0xh", "from": "0xA", "to": "0xB", "contractAddress": "0xC", "tokenSymbol": "USDC", "tokenDecimal": "6", "value": "3000000000000"}
    ev = p.normalize("token", [tok])[0]; assert ev.amount == 3_000_000 and ev.usd == 3_000_000 and ev.symbol == "USDC"
    nat = {"timeStamp": "1796434782", "hash": "0xh2", "from": "0xA", "to": "0xB", "value": "2000000000000000000", "isError": "0"}
    assert p.normalize("tx", [nat])[0].usd == 2800 and p.normalize("tx", [{**nat, "isError": "1"}]) == []
def test_etherscan_provider_requires_key():
    from mmwatcher.chains.evm_providers import build_provider
    import os, pytest
    os.environ.pop("ETHERSCAN_API_KEY", None)
    with pytest.raises(RuntimeError): build_provider("bsc", {"provider": "etherscan"}, None, FakePricing())

def sol_tx(pre_tok, post_tok, sol=(1_000_000_000, 1_000_000_000)):
    return {"blockTime": int(time.time()), "transaction": {"message": {"accountKeys": [{"pubkey": SOL_WM}, {"pubkey": SOL_BIN}]}},
            "meta": {"err": None, "fee": 5000, "preBalances": [sol[0], 0], "postBalances": [sol[1] - 5000, 0], "preTokenBalances": pre_tok, "postTokenBalances": post_tok}}
def tb(owner, amt, idx=0, mint="USDC"): return {"accountIndex": idx, "mint": mint, "owner": owner, "uiTokenAmount": {"amount": str(int(amt * 1e6)), "decimals": 6}}
W = WatchRow("solana", SOL_WM, "Wintermute", key=SOL_WM)
def test_solana_transfer_to_exchange_detected(cfg):
    tx = sol_tx([tb(SOL_WM, 5_000_000), tb(SOL_BIN, 0, 1)], [tb(SOL_WM, 2_000_000), tb(SOL_BIN, 3_000_000, 1)])
    out = analyze_tx("sig1", tx, W, FakePricing(), cfg)
    assert len(out) == 1 and out[0].direction == "sent" and out[0].amount == 3_000_000 and out[0].counterparties[0].addr == SOL_BIN
def test_solana_swap_is_not_a_transfer(cfg):
    tx = sol_tx([tb(SOL_WM, 5_000_000)], [tb(SOL_WM, 1_000_000), tb(SOL_WM, 2_000_000, 0, "OTHER")])
    tx["meta"]["preTokenBalances"].append(tb(SOL_WM, 0, 0, "OTHER"))
    cfg["features"]["dex_swaps"] = False
    assert analyze_tx("sig2", tx, W, FakePricing(), cfg) == []                   # flag off: swaps are ignored (old behaviour)
    cfg["features"]["dex_swaps"] = True
    (sw,) = analyze_tx("sig2", tx, W, FakePricing(), cfg)                         # flag on: one definite swap, never a transfer
    assert (sw.sold_symbol, sw.sold_amount, sw.bought_token, sw.bought_amount, sw.usd) == ("USDC", 4_000_000, "OTHER", 2_000_000, 4_000_000)
def test_solana_failed_tx_ignored(cfg):
    tx = sol_tx([tb(SOL_WM, 5_000_000)], [tb(SOL_WM, 1_000_000)]); tx["meta"]["err"] = {"x": 1}
    assert analyze_tx("sig3", tx, W, FakePricing(), cfg) == []
