"""HTTP helper with pacing, retries and per-source exponential backoff. Never puts URLs (which may hold API keys) in errors."""
from __future__ import annotations
import logging, random, time
import requests

log = logging.getLogger("mmw.http")
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) OpenGridWatcher/2.0", "Accept": "application/json"}

class Backoff(Exception):
    """Raised when a source is failing / in backoff; callers skip that item this cycle."""

class Http:
    def __init__(self):
        self._bo = {}        # source -> (next_allowed_ts, fails)
        self._last = {}      # source -> last call ts
        self.stats = {"ok": 0, "fail": 0}

    def in_backoff(self, src): return time.time() < self._bo.get(src, (0, 0))[0]
    def _fail(self, src, base):
        fails = self._bo.get(src, (0, 0))[1] + 1
        wait = min(300, base * 2 ** (fails - 1)) + random.uniform(0, 5)
        self._bo[src] = (time.time() + wait, fails); self.stats["fail"] += 1
        log.warning("backoff %s for %.0fs (fail #%d)", src, wait, fails)
    def _ok(self, src): self._bo[src] = (0, 0); self.stats["ok"] += 1
    def _pace(self, src, gap):
        d = gap - (time.time() - self._last.get(src, 0))
        if d > 0: time.sleep(d)
        self._last[src] = time.time()

    def request(self, src, method, url, *, params=None, body=None, headers=None, gap=0.3, timeout=25, retries=2, bo_base=30):
        if self.in_backoff(src): raise Backoff(src)
        last = None
        hdr = dict(UA); hdr.update(headers or {})
        for i in range(retries + 1):
            self._pace(src, gap)
            try:
                r = requests.request(method, url, params=params, json=body, headers=hdr, timeout=timeout)
                if r.status_code == 429 or r.status_code >= 500:
                    last = f"HTTP {r.status_code}"
                    if i < retries: time.sleep(min(20, 2 ** (i + 1) + random.random()))
                    continue
                if r.status_code != 200: raise Backoff(f"{src} HTTP {r.status_code}")
                d = r.json()
                if isinstance(d, dict) and "error" in d and method == "POST":      # JSON-RPC error
                    code = d["error"].get("code") if isinstance(d["error"], dict) else None
                    if code in (-32005, 429):
                        last = "rpc rate limit"
                        if i < retries: time.sleep(3 * 2 ** i)
                        continue
                    raise Backoff(f"{src} rpc error {str(d['error'])[:120]}")
                self._ok(src); return d
            except requests.RequestException as e:
                last = type(e).__name__
                if i < retries: time.sleep(2 + i * 2)
            except ValueError:
                last = "bad json"
                if i < retries: time.sleep(2)
        self._fail(src, bo_base)
        raise Backoff(f"{src}: {last}")

    def get(self, src, url, params=None, **kw): return self.request(src, "GET", url, params=params, **kw)
    def post(self, src, url, body, **kw): return self.request(src, "POST", url, body=body, **kw)
