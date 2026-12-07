from __future__ import annotations

import json
import urllib.error
import urllib.request


def _redact_token(text: str, token: str) -> str:
    if not token:
        return text
    return text.replace(token, "***")


def send_telegram(
    *,
    bot_token: str,
    chat_id: str,
    body: str,
    max_chars: int = 4096,
) -> int | None:
    if not 4 <= max_chars <= 4096:
        raise ValueError("max_chars must be between 4 and 4096")
    text = body.strip()
    if not text:
        return None
    if len(text) > max_chars:
        text = text[: max_chars - 3] + "..."

    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(
            f"Telegram API HTTP {exc.code}: {_redact_token(detail, bot_token)}"
        ) from None
    except Exception as exc:
        raise RuntimeError(_redact_token(str(exc), bot_token)) from None

    if not result.get("ok"):
        raise RuntimeError("Telegram API returned an unsuccessful response")
    return result.get("result", {}).get("message_id")
