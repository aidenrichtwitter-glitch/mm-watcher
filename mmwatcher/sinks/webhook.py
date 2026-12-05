"""Generic webhook sink so OpenGrid systems can consume the same events as JSON.
POST {url} body: {"version":1,"kind":"alert|followup|digest","reply_to":null,"text":"...","events":[{key,ts,chain,kind,entity,cp,usd,amt,tx,extra,wallet,symbol,token,amount,size_mult,dormant_days}, ...]}
Optional HMAC-SHA256 signature in header X-MMW-Signature when env MMW_WEBHOOK_SECRET is set."""
import hashlib, hmac, json, logging, os
import requests
from ..models import Delivery
from .base import Sink

log = logging.getLogger("mmw.webhook")

class WebhookSink(Sink):
    name = "webhook"
    def __init__(self, required=False, url_env="MMW_WEBHOOK_URL", secret_env="MMW_WEBHOOK_SECRET", **_):
        self.required = required
        self.url = os.environ.get(url_env, ""); self.secret = os.environ.get(secret_env, "")
        if not self.url: raise RuntimeError(f"webhook sink needs env {url_env}")
    def send(self, msg) -> bool:
        body = json.dumps({"version": 1, "kind": msg.kind, "reply_to": msg.reply_to, "text": msg.plain, "events": [a.to_dict() for a in msg.alerts]}).encode()
        h = {"Content-Type": "application/json"}
        if self.secret: h["X-MMW-Signature"] = hmac.new(self.secret.encode(), body, hashlib.sha256).hexdigest()
        try:
            r = requests.post(self.url, data=body, headers=h, timeout=15)
            return Delivery(200 <= r.status_code < 300)
        except requests.RequestException as e:
            log.error("webhook error: %s", type(e).__name__); return Delivery(False)
