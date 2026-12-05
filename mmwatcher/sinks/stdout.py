import itertools
from ..models import Delivery
from .base import Sink

class StdoutSink(Sink):
    """Prints messages. Hands out fake message ids so reply/edit features can be exercised in dry mode."""
    name = "stdout"; _ids = itertools.count(1000)
    def __init__(self, required=True, **_): self.required = required
    def send(self, msg):
        mid = next(self._ids)
        flags = (" 🔕silent" if msg.silent else " 🔔notify") + (f" topic={msg.topic or msg.kind}")
        tag = f"[{msg.kind} #{mid}" + (f" ↩ reply to #{msg.reply_to}" if msg.reply_to else "") + (" +photo" if msg.photo else "") + flags + "]"
        print(tag); print(msg.plain, flush=True)
        if getattr(msg, "buttons", None): print("[buttons] " + "  |  ".join(f"[{b['text']}]({b['url']})" for row in msg.buttons for b in row), flush=True)
        print("-" * 40, flush=True)
        return Delivery(True, mid)
    def edit(self, message_id, html, buttons=None, photo=False):
        import re, html as h
        print(f"[edit of #{message_id}]"); print(h.unescape(re.sub(r"<[^>]+>", "", html)), flush=True); print("-" * 40, flush=True)
        return True
    def pin(self, message_id):
        print(f"[pin #{message_id} (silent)]", flush=True); return True
