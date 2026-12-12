"""Oneshot runs must finish before the workflow's `timeout 300`, even when an upstream is slow/failing.

Regression for the Dec 10-12 2026 failure emails: every failed mm-watcher run was exit code 124 (the 300 s timeout fired)
because a slow Blockscout HTTP 500 (retried up to 4 times, 40 s socket timeout) kept the current wallet going past the budget."""
import time
import pytest
import requests
from conftest import *
from mmwatcher.http import Http, Backoff


class Resp:
    def __init__(self, code, data=None): self.status_code = code; self._d = data if data is not None else {}
    def json(self): return self._d


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    real = time.sleep
    monkeypatch.setattr(time, "sleep", lambda s: real(min(s, 0.05)))


def slow_500(monkeypatch, delay):
    calls = []
    def fake(method, url, **kw):
        calls.append(kw.get("timeout")); time.sleep(delay); return Resp(500)
    monkeypatch.setattr(requests, "request", fake)
    return calls


def test_retries_unchanged_without_budget(monkeypatch):
    calls = slow_500(monkeypatch, 0)
    h = Http()
    try: h.get("bs:x", "https://example.invalid", retries=3); assert False
    except Backoff: pass
    assert len(calls) == 4


def test_soft_budget_stops_retrying(monkeypatch):
    calls = slow_500(monkeypatch, 0)
    h = Http(); h.should_stop = lambda: True
    try: h.get("bs:x", "https://example.invalid", retries=3); assert False
    except Backoff: pass
    assert len(calls) == 1          # first attempt happens, failed retries are skipped


def test_soft_budget_still_allows_successful_requests(monkeypatch):
    monkeypatch.setattr(requests, "request", lambda *a, **k: Resp(200, {"ok": 1}))
    h = Http(); h.should_stop = lambda: True
    assert h.get("bs:x", "https://example.invalid") == {"ok": 1}


def test_hard_stop_bounds_slow_failing_upstream(monkeypatch):
    calls = slow_500(monkeypatch, 0.3)
    h = Http(); h.hard_stop_at = time.time() + 1.0
    t0 = time.time()
    try: h.get("bs:x", "https://example.invalid", retries=3, timeout=40); assert False
    except Backoff: pass
    assert time.time() - t0 < 2.5
    # after the hard stop, new requests are refused immediately
    n = len(calls); h.hard_stop_at = time.time() - 1
    try: h.get("bs:y", "https://example.invalid"); assert False
    except Backoff as e: assert "time budget" in str(e)
    assert len(calls) == n


def test_socket_timeout_capped_by_hard_stop():
    h = Http(); assert h._timeout(40) == 40
    h.hard_stop_at = time.time() + 10
    assert 3.0 <= h._timeout(40) <= 10.0
    h.hard_stop_at = time.time() + 1
    assert h._timeout(40) == 3.0


def test_oneshot_sets_and_clears_http_budget(tmp_path, monkeypatch, reg):
    from test_oneshot import make
    eng = make(tmp_path, monkeypatch, reg, [])
    seen = {}
    def cyc(): seen["hard"] = eng.http.hard_stop_at; seen["stop"] = eng.http.should_stop
    eng.cycle = cyc
    t0 = time.time()
    eng.run_once(max_seconds=100, settle=False)
    assert seen["stop"] is not None and t0 + 90 < seen["hard"] <= t0 + 96
    assert eng.http.hard_stop_at == 0.0 and eng.http.should_stop is None
