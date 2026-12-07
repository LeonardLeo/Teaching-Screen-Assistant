from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from assistant.logging_setup import log_exception, log_info, log_warn
from assistant.queue import Action, ActionQueue
from assistant.telegram.commands import parse_telegram_text


def _redact_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***")


class TelegramInbound:
    """Long-poll Telegram updates and only enqueue Actions (no DB writes)."""

    def __init__(
        self,
        *,
        queue: ActionQueue,
        bot_token: str,
        chat_id: str,
        initial_offset: int = 0,
    ) -> None:
        self.queue = queue
        self.bot_token = bot_token
        self.chat_id = str(chat_id)
        self._offset = int(initial_offset)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="telegram-in", daemon=True)
        self._thread.start()
        log_info("MODE", "Telegram inbound polling started")

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self._poll_once()
            except Exception as exc:
                log_exception(
                    "TELEGRAM",
                    "Inbound poll failed: %s",
                    _redact_token(str(exc), self.bot_token),
                )
                time.sleep(2)

    def _poll_once(self) -> None:
        params = urllib.parse.urlencode(
            {
                "timeout": 25,
                "offset": self._offset,
                "allowed_updates": json.dumps(["message"]),
            }
        )
        # Token stays in the Request object; never include it in raised messages.
        url = f"https://api.telegram.org/bot{self.bot_token}/getUpdates?{params}"
        try:
            with urllib.request.urlopen(url, timeout=35) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise RuntimeError(
                f"getUpdates HTTP {exc.code}: {_redact_token(detail, self.bot_token)}"
            ) from None
        except Exception as exc:
            raise RuntimeError(_redact_token(str(exc), self.bot_token)) from None

        if not data.get("ok"):
            raise RuntimeError("getUpdates returned an unsuccessful response")

        for upd in data.get("result") or []:
            upd_id = int(upd["update_id"])
            next_offset = upd_id + 1
            self._offset = next_offset
            # Persist offset only via dispatcher (single DB writer).
            self.queue.enqueue(
                Action(
                    type="telegram_offset",
                    payload={"offset": next_offset},
                    source="telegram",
                )
            )
            message = upd.get("message") or {}
            chat = message.get("chat") or {}
            if str(chat.get("id")) != self.chat_id:
                log_warn("TELEGRAM", "Ignored message from an unconfigured chat")
                continue
            text = message.get("text") or ""
            reply = message.get("reply_to_message") or {}
            reply_id = reply.get("message_id")
            parsed = parse_telegram_text(text, reply_to_message_id=reply_id)
            if parsed["type"] == "ignore":
                continue
            payload = dict(parsed.get("payload") or {})
            self.queue.enqueue(
                Action(type=parsed["type"], payload=payload, source="telegram")
            )
