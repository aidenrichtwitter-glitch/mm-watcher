"""Shared helpers for the OFFLINE research jobs (not part of the 5-minute cron run)."""
from __future__ import annotations
import logging, math, os, sys, time
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from mmwatcher import config as cfgmod
from mmwatcher.chains.evm_providers import BlockscoutProvider
from mmwatcher.http import Backoff, Http
from mmwatcher.pricing import Pricing
from mmwatcher.registry import Registry

def setup(argv_cfg=None):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    cfg = cfgmod.load(argv_cfg); L = cfg["lists"]
    reg = Registry(L["dir"], L["watchlist"], L["exchanges"])
    http = Http(); pricing = Pricing(http, cfg)
    bs = BlockscoutProvider(http, pricing, cfg["chains"]["ethereum"]["blockscout_url"], "ethereum", cfg["chains"]["ethereum"].get("token_min_holders", 300))
    return cfg, reg, http, pricing, bs

def out_dir(cfg):
    d = os.path.join(cfg["state"]["dir"], "research"); os.makedirs(d, exist_ok=True); return d

def wilson(k, n, z=1.959964):
    if n == 0: return (0.0, 0.0)
    p = k / n; den = 1 + z * z / n; c = (p + z * z / (2 * n)) / den; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return (max(0.0, c - h), min(1.0, c + h))

def binom_two_sided(k, n, p=0.5):
    """Exact two-sided binomial test (sum of probabilities <= P(k))."""
    if n == 0: return 1.0
    pk = math.comb(n, k) * p ** k * (1 - p) ** (n - k)
    return min(1.0, sum(math.comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(n + 1) if math.comb(n, i) * p ** i * (1 - p) ** (n - i) <= pk * (1 + 1e-9)))

class Deadline:
    def __init__(self, seconds): self.t = time.time() + seconds
    def left(self): return self.t - time.time()
    def over(self): return time.time() >= self.t
