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
        self.should_stop = None   # oneshot: callable -> True once the run's soft time budget is used up (no new retries then)
        self.hard_stop_at = 0.0   # oneshot: wall-clock ts after which no request/retry/backoff sleep may continue (0 = off)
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
        if d > 0: self._sleep(d)
        self._last[src] = time.time()

    def out_of_time(self, hard_only: bool = False) -> bool:
        if self.hard_stop_at and time.time() >= self.hard_stop_at: return True
        return bool(not hard_only and self.should_stop and self.should_stop())

    def _sleep(self, sec: float) -> None:
        """Sleep, but never past hard_stop_at."""
        if self.hard_stop_at: sec = min(sec, self.hard_stop_at - time.time())
        if sec > 0: time.sleep(sec)

    def _timeout(self, timeout):
        """Cap a socket timeout so a slow response cannot run past hard_stop_at (never below 3 s)."""
        if not self.hard_stop_at: return timeout
        left = self.hard_stop_at - time.time()
        if isinstance(timeout, tuple): return tuple(max(3.0, min(t, left)) for t in timeout)
        return max(3.0, min(timeout, left))

    def request(self, src, method, url, *, params=None, body=None, headers=None, gap=0.3, timeout=25, retries=2, bo_base=30):
        if self.in_backoff(src): raise Backoff(src)
        if self.out_of_time(hard_only=True): raise Backoff(f"{src}: time budget used up")
        last = None
        hdr = dict(UA); hdr.update(headers or {})
        for i in range(retries + 1):
            self._pace(src, gap)
            try:
                r = requests.request(method, url, params=params, json=body, headers=hdr, timeout=self._timeout(timeout))
                if r.status_code == 429 or r.status_code >= 500:
                    last = f"HTTP {r.status_code}"
                    if i < retries and not self.out_of_time(): self._sleep(min(20, 2 ** (i + 1) + random.random())); continue
                    break
                if r.status_code != 200: raise Backoff(f"{src} HTTP {r.status_code}")
                d = r.json()
                if isinstance(d, dict) and "error" in d and method == "POST":      # JSON-RPC error
                    code = d["error"].get("code") if isinstance(d["error"], dict) else None
                    if code in (-32005, 429):
                        last = "rpc rate limit"
                        if i < retries and not self.out_of_time(): self._sleep(3 * 2 ** i); continue
                        break
                    raise Backoff(f"{src} rpc error {str(d['error'])[:120]}")
                self._ok(src); return d
            except requests.RequestException as e:
                last = type(e).__name__
                if i < retries and not self.out_of_time(): self._sleep(2 + i * 2)
                elif i < retries: break
            except ValueError:
                last = "bad json"
                if i < retries and not self.out_of_time(): self._sleep(2)
                elif i < retries: break
        self._fail(src, bo_base)
        raise Backoff(f"{src}: {last}")

    def get(self, src, url, params=None, **kw): return self.request(src, "GET", url, params=params, **kw)
    def post(self, src, url, body, **kw): return self.request(src, "POST", url, body=body, **kw)
