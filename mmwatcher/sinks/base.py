from ..models import Delivery, Message

class Sink:
    """A destination for messages. send() returns a Delivery (ok, optional message_id) - a plain bool is also accepted.
    required=True: a failure keeps the alerts queued and retries next cycle. required=False: best-effort."""
    name = "sink"; required = True
    def send(self, msg: Message) -> Delivery: raise NotImplementedError
    def edit(self, message_id: int, html: str, buttons=None, photo: bool = False) -> bool: return False      # sinks that cannot edit just skip upgrades
    def pin(self, message_id: int) -> bool: return False                  # sinks that cannot pin just skip it
    last_error = ""
