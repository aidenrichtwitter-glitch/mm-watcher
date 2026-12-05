"""Telegram sink. Calls ONLY the sendMessage endpoint. Never getUpdates / setWebhook / deleteWebhook
(another bot process may own the update stream). Token and chat id come from the environment."""
import logging, os, time
import requests
from ..models import Delivery
from .base import Sink

log = logging.getLogger("mmw.telegram")

class TelegramSink(Sink):
    name = "telegram"
    def __init__(self, required=True, token_env="OPENGRID_TG_BOT_TOKEN", chat_env="OPENGRID_TG_CHAT_ID", **_):
        self.required = required
        self.token = os.environ.get(token_env, ""); self.chat_id = os.environ.get(chat_env, "")
        if not self.token or not self.chat_id:
            raise RuntimeError(f"telegram sink needs env {token_env} and {chat_env}")
    def send(self, msg) -> Delivery:
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"          # the ONLY Telegram method used
        body = {"chat_id": self.chat_id, "text": msg.html, "parse_mode": "HTML", "disable_web_page_preview": True}
        if msg.reply_to:                                                         # price follow-ups reply to the original alert
            body["reply_parameters"] = {"message_id": msg.reply_to, "allow_sending_without_reply": True}
        try:
            r = requests.post(url, json=body, timeout=20)
        except requests.RequestException as e:
            log.error("telegram error: %s", type(e).__name__); return Delivery(False)
        if r.status_code == 200:
            try: return Delivery(True, int(r.json()["result"]["message_id"]))
            except Exception: return Delivery(True, None)
        if r.status_code == 429:
            ra = 10
            try: ra = int(r.json().get("parameters", {}).get("retry_after", 10))
            except Exception: pass
            log.warning("telegram 429, retry_after %ss", ra); time.sleep(min(ra, 60)); return Delivery(False)
        log.error("telegram HTTP %s: %s", r.status_code, r.text[:200].replace(self.token, "***")); return Delivery(False)
