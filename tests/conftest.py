import csv, os, sys
import pytest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from mmwatcher import config as cfgmod
from mmwatcher.registry import Registry

BIN_ETH = "0x28C6c06298d514Db089934071355E5743bf21d60"
WM_ETH = "0xDBF5E9c5206d0dB70a90108bf936DA60221dC080"
WM2_ETH = "0xf8191D98ae98d2f7aBDFB63A9b0b812b93C873AA"
JUMP_ETH = "0xf584F8728B874a6a5c7A8d4d387C9aae9172D621"
WM_BTC = "bc1q9exg34dkmgxu28yektgn929jpjpzukhhl2r3zr"
BIN_COLD = "34xp4vRoCGJym3xR7yCVPFHoCNxv4Twseo"
BIN_COLD2 = "3M219KR5vEneNb47ewrPfWyb5jQ2DjxRP6"
BIN_HOT = "bc1qm34lsc65zpw79lxes69zkqmk6ee3ewf0j77s3h"
BIN_HOT2 = "1PJiGp2yDLvUgqeBsuZVCBADArNsk6XEiw"
CB_BTC = "1Cb1G5qFK91fShyaPPZWVFwYFBtqRG7h8D"
SOL_WM = "MfDuWeqSHEqTFVYZ7LoexgAK9dxk7cy4DFJWjWMGVWa"
SOL_BIN = "5tzFkiKscXHK5ZXCGbXZxdw7gTjjD1mBwuoFbhUvuAi9"

@pytest.fixture
def cfg(): return cfgmod.load("/nonexistent.yaml")

@pytest.fixture
def reg(tmp_path):
    with open(tmp_path / "watchlist.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["enabled", "entity", "chain", "address", "label", "confidence"])
        w.writerows([[1, "Wintermute", "ethereum", WM_ETH, "", "high"], [1, "Wintermute", "ethereum", WM2_ETH, "", "high"],
                     [1, "Jump Trading", "ethereum", JUMP_ETH, "", "high"], [0, "GSR", "ethereum", "0x" + "11" * 20, "", "medium"],
                     [1, "Wintermute", "bitcoin", WM_BTC, "", "high"], [1, "Wintermute", "solana", SOL_WM, "", "high"]])
    with open(tmp_path / "exchanges.csv", "w", newline="") as f:
        w = csv.writer(f); w.writerow(["chain", "address", "exchange", "kind", "confidence", "por_balance_btc", "source", "source_link"])
        w.writerows([["ethereum", BIN_ETH, "Binance", "label", "high", "", "t", "t"],
                     ["bitcoin", BIN_COLD, "Binance", "cold", "high", "248000", "t", "t"], ["bitcoin", BIN_COLD2, "Binance", "cold", "high", "169000", "t", "t"],
                     ["bitcoin", BIN_HOT, "Binance", "hot", "high", "5", "t", "t"], ["bitcoin", BIN_HOT2, "Binance", "reserve", "high", "40000", "t", "t"],
                     ["bitcoin", CB_BTC, "Coinbase", "label", "high", "", "t", "t"], ["solana", SOL_BIN, "Binance", "por", "high", "", "t", "t"]])
    return Registry(str(tmp_path), "watchlist.csv", ["exchanges.csv"])

@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Tests never touch the network; a test that needs HTTP mocks requests itself (after this fixture runs)."""
    import requests
    def boom(*a, **k): raise requests.ConnectionError("network disabled in tests")
    for name in ("request", "post", "get"): monkeypatch.setattr(f"requests.{name}", boom)
