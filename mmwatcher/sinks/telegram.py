"""Telegram sink. Uses ONLY these Bot API methods: sendMessage, editMessageText, editMessageCaption, sendPhoto, pinChatMessage.
Never getUpdates / setWebhook / deleteWebhook (another bot process owns the update stream). Token and chat id come from the environment.

Best practices applied (docs/BOT_PRACTICES.md): disable_notification for low-priority messages, link previews off,
message_thread_id per message type for forum groups, >= ~1 s between messages to the chat, 429 retry_after respected
(short waits are retried once; long waits leave the message queued for the next run), group->supergroup migration
handled via migrate_to_chat_id (the new id is remembered in state; update the secret too).
Redesign (docs/MESSAGE_FORMAT.md): inline URL buttons only (reply_markup.inline_keyboard with `url`, never callback buttons - those would produce
callback_query updates that the other bot sharing this token would have to consume); photo cards use the card as caption (<= 1024 chars,
longer ones go out as plain text instead); forum topics via `topics` (category -> message_thread_id) when enabled."""
import json, logging, os, time
import requests
from ..models import Delivery
from .base import Sink

log = logging.getLogger("mmw.telegram")
ALLOWED_METHODS = ("sendMessage", "editMessageText", "editMessageCaption", "sendPhoto", "pinChatMessage")
CAPTION_MAX = 1024

class TelegramSink(Sink):
    name = "telegram"
    _last_send = 0.0
    def __init__(self, required=True, token_env="OPENGRID_TG_BOT_TOKEN", chat_env="OPENGRID_TG_CHAT_ID", threads=None, min_gap_sec=1.1, topics=None, **_):
        self.required = required
        self.token = os.environ.get(token_env, ""); self.chat_id = os.environ.get(chat_env, "")
        if not self.token or not self.chat_id:
            raise RuntimeError(f"telegram sink needs env {token_env} and {chat_env}")
        self.threads = threads or {}; self.min_gap = min_gap_sec
        self.topics = {k: v for k, v in (topics or {}).items() if v}        # category -> thread id; empty unless features.topics_routing is on
        self.last_error = ""; self.last_photo = False        # last_photo: did the last send() go out as a photo (edits then use editMessageCaption)
        self.on_migrate = None                  # engine hook: persist a migrated chat id

    def _url(self, method):
        assert method in ALLOWED_METHODS
        return f"https://api.telegram.org/bot{self.token}/{method}"

    def _thread(self, msg):
        if self.topics and msg.category and self.topics.get(msg.category): return int(self.topics[msg.category])
        t = self.threads.get(msg.topic or msg.kind) or self.threads.get("default")
        return int(t) if t else None

    def _call(self, method, body=None, files=None, data=None, _retry=True):
        gap = self.min_gap - (time.time() - TelegramSink._last_send)
        if gap > 0: time.sleep(gap)
        try:
            if files: r = requests.post(self._url(method), data=data, files=files, timeout=40)
            else: r = requests.post(self._url(method), json=body, timeout=20)
        except requests.RequestException as e:
            log.error("telegram %s error: %s", method, type(e).__name__); return None, None
        finally:
            TelegramSink._last_send = time.time()
        try: j = r.json()
        except ValueError: j = {}
        if r.status_code == 200 and j.get("ok"): return True, j.get("result")
        params = j.get("parameters") or {}
        if r.status_code == 429:
            ra = int(params.get("retry_after", 10))
            log.warning("telegram 429 on %s, retry_after %ss", method, ra)
            if ra <= 10 and _retry:
                time.sleep(ra + 0.5); return self._call(method, body, files, data, _retry=False)
            return None, None                        # leave it queued; the next run retries
        if params.get("migrate_to_chat_id") and _retry:  # group was upgraded to a supergroup (e.g. Topics enabled)
            new = str(params["migrate_to_chat_id"])
            log.error("TELEGRAM GROUP MIGRATED to a supergroup: chat %s -> %s. Using the new id for the rest of this run (and later runs while the secret still has the old id). Update the OPENGRID_TG_CHAT_ID secret.", self.chat_id, new)
            self.chat_id = new
            if self.on_migrate:
                try: self.on_migrate(new)
                except Exception: pass
            if body is not None: body = {**body, "chat_id": new}
            if data is not None: data = {**data, "chat_id": new}
            return self._call(method, body, files, data, _retry=False)
        desc = str(j.get("description", ""))[:200].replace(self.token, "***")
        self.last_error = desc
        if method in ("editMessageText", "editMessageCaption") and "not modified" in desc: return True, None
        log.error("telegram %s HTTP %s: %s", method, r.status_code, desc); return False, None

    @staticmethod
    def _markup(buttons):
        return {"inline_keyboard": buttons} if buttons else None

    def send(self, msg) -> Delivery:
        th = self._thread(msg); mk = self._markup(getattr(msg, "buttons", None)); self.last_photo = False
        if msg.photo and len(msg.html) <= CAPTION_MAX:
            data = {"chat_id": self.chat_id, "caption": msg.html, "parse_mode": "HTML", "disable_notification": json.dumps(bool(msg.silent))}
            if th: data["message_thread_id"] = th
            if mk: data["reply_markup"] = json.dumps(mk)
            ok, res = self._call("sendPhoto", data=data, files={"photo": ("chart.png", msg.photo, "image/png")}); self.last_photo = bool(ok)
            if not ok and msg.kind == "alert":                     # e.g. a caption/photo error: the alert itself must still go out as text
                log.warning("sendPhoto failed (%s); sending the card as text", self.last_error[:80]); ok, res = self._send_text(msg, th, mk)
        else:
            if msg.photo: log.info("caption too long (%d > %d): sending text without the chart", len(msg.html), CAPTION_MAX)
            ok, res = self._send_text(msg, th, mk)
        if ok:
            try: return Delivery(True, int(res["message_id"]))
            except Exception: return Delivery(True, None)
        return Delivery(False)

    def _send_text(self, msg, th, mk):
        body = {"chat_id": self.chat_id, "text": msg.html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
        if msg.silent: body["disable_notification"] = True
        if th: body["message_thread_id"] = th
        if mk: body["reply_markup"] = mk
        if msg.reply_to: body["reply_parameters"] = {"message_id": msg.reply_to, "allow_sending_without_reply": True}
        return self._call("sendMessage", body)

    def edit(self, message_id: int, html: str, buttons=None, photo: bool = False) -> bool:
        """Edit text (or the caption of a photo card). `buttons` is re-sent because an edit without reply_markup would drop the keyboard."""
        mk = self._markup(buttons)
        if photo:
            body = {"chat_id": self.chat_id, "message_id": message_id, "caption": html, "parse_mode": "HTML"}
            if mk: body["reply_markup"] = mk
            ok, _ = self._call("editMessageCaption", body)
        else:
            body = {"chat_id": self.chat_id, "message_id": message_id, "text": html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
            if mk: body["reply_markup"] = mk
            ok, _ = self._call("editMessageText", body)
        return bool(ok)

    def pin(self, message_id: int) -> bool:
        """Pin silently. Needs the bot to be an admin with 'Pin messages'; False (and last_error) otherwise."""
        ok, _ = self._call("pinChatMessage", {"chat_id": self.chat_id, "message_id": message_id, "disable_notification": True})
        return bool(ok)
