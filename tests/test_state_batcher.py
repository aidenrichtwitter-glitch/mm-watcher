import time
from mmwatcher.batcher import Batcher
from mmwatcher.formatter import Formatter
from mmwatcher.models import Alert
from mmwatcher.sinks.base import Sink
from mmwatcher.state import State

class Rec(Sink):
    name = "rec"
    def __init__(self, ok=True): self.msgs = []; self.ok = ok
    def send(self, m):
        if self.ok: self.msgs.append(m)
        return self.ok

def al(i, ts=None, **kw):
    d = dict(key=f"k{i}", ts=ts or time.time(), chain="ethereum", kind="deposit", entity="Wintermute", cp="Binance", usd=3e5, amt="1 ETH", tx=f"0x{i}")
    d.update(kw); return Alert(**d)

def mk(cfg, ok=True):
    s = State(":memory:"); r = Rec(ok); return s, r, Batcher(cfg, s, Formatter(), [r])

def test_state_seen_cursor_and_init(cfg):
    s = State(":memory:"); assert not s.initialized("w"); s.mark_init("w"); assert s.initialized("w")
    s.seen_add("w", ["a", "b"]); assert s.seen_set("w") == {"a", "b"}
    s.seen_add("w", [str(i) for i in range(10)], keep=5); assert len(s.seen_set("w")) == 5
    s.set("c", {"x": 1}); assert s.get("c") == {"x": 1}

def test_state_persists_to_disk(tmp_path):
    p = str(tmp_path / "s.db"); s = State(p); s.mark_posted(["k1"]); s.mark_init("w"); s.close()
    s2 = State(p); assert s2.is_posted("k1") and s2.initialized("w")

def test_batching_waits_for_window(cfg):
    s, r, b = mk(cfg); b.queue([al(1)]); assert b.flush() == 0 and r.msgs == []
    assert b.flush(force=True) == 1 and len(r.msgs) == 1

def test_window_expiry_sends_and_combines(cfg):
    s, r, b = mk(cfg); b.queue([al(1), al(2), al(3)])
    for a in s.pending_all(): a.queued_at = time.time() - 200; s.pending_add(a)
    assert b.flush() == 1 and len(r.msgs[0].alerts) == 3

def test_dedupe_no_double_post(cfg):
    s, r, b = mk(cfg); b.queue([al(1)]); b.flush(force=True); b.queue([al(1)]); assert b.flush(force=True) == 0 and len(r.msgs) == 1
    b.queue([al(2), al(2)]); assert len(s.pending_keys()) == 1

def test_stale_alerts_dropped(cfg):
    s, r, b = mk(cfg); b.queue([al(1, ts=time.time() - 4 * 3600)]); assert s.pending_keys() == set()

def test_hourly_cap_holds_alerts(cfg):
    cfg["batching"]["max_messages_per_hour"] = 2
    s, r, b = mk(cfg)
    for i in range(4): b.queue([al(i)]); b.flush(force=True)
    assert len(r.msgs) == 2 and len(s.pending_keys()) == 2

def test_max_lines_per_message(cfg):
    s, r, b = mk(cfg); b.queue([al(i) for i in range(11)]); b.flush(force=True)
    assert [len(m.alerts) for m in r.msgs] == [8, 3]

def test_failed_required_sink_keeps_pending_for_retry(cfg):
    s, r, b = mk(cfg, ok=False); b.queue([al(1)]); assert b.flush(force=True) == 0 and s.pending_keys() == {"k1"} and not s.is_posted("k1")
    r.ok = True; assert b.flush(force=True) == 1 and s.is_posted("k1")
