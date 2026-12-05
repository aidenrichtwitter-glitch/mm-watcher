import itertools
from ..models import Delivery
from .base import Sink

class StdoutSink(Sink):
    """Prints messages. Hands out fake message ids so reply features (price follow-ups) can be exercised in dry mode."""
    name = "stdout"; _ids = itertools.count(1000)
    def __init__(self, required=True, **_): self.required = required
    def send(self, msg):
        mid = next(self._ids)
        tag = f"[{msg.kind} #{mid}" + (f" ↩ reply to #{msg.reply_to}" if msg.reply_to else "") + "]"
        print(tag); print(msg.plain, flush=True); print("-" * 40, flush=True)
        return Delivery(True, mid)
