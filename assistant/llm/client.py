from __future__ import annotations

import base64
import threading
from typing import Any, Callable

from openai import OpenAI

from assistant.llm.prompts import PROMPT_ANSWER_V1, PROMPT_EXPLAIN_V1, PROMPT_VERSIONS


class CancelledError(Exception):
    pass


def _encode_image(image_bytes: bytes, *, jpeg: bool = True) -> str:
    mime = "image/jpeg" if jpeg else "image/png"
    encoded = base64.b64encode(image_bytes).decode("utf-8")
    return f"data:{mime};base64,{encoded}"


def _extract_usage(response: Any) -> dict[str, int] | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    if isinstance(usage, dict):
        return {
            "input_tokens": int(usage.get("input_tokens") or usage.get("prompt_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or usage.get("completion_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
        }
    return {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or getattr(usage, "prompt_tokens", 0) or 0),
        "output_tokens": int(
            getattr(usage, "output_tokens", 0) or getattr(usage, "completion_tokens", 0) or 0
        ),
        "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
    }


def run_inference(
    client: OpenAI,
    *,
    model: str,
    images: list[bytes] | None = None,
    user_text: str | None = None,
    session_context: str = "",
    mode: str = "answer",
    is_cancelled: Callable[[], bool] | None = None,
) -> tuple[str, str, dict[str, int] | None]:
    """Returns (answer, prompt_version, usage_or_none)."""
    if is_cancelled and is_cancelled():
        raise CancelledError("cancelled before request")

    system = PROMPT_EXPLAIN_V1 if mode == "explain" else PROMPT_ANSWER_V1
    prompt_version = PROMPT_VERSIONS["explain" if mode == "explain" else "answer"]

    content: list[dict] = [
        {
            "type": "input_text",
            "text": system
            + ("\n\nSession context:\n" + session_context if session_context else ""),
        }
    ]
    if user_text:
        content.append({"type": "input_text", "text": f"User message:\n{user_text}"})

    for image in images or []:
        content.append(
            {
                "type": "input_image",
                "image_url": _encode_image(image, jpeg=True),
            }
        )

    if is_cancelled and is_cancelled():
        raise CancelledError("cancelled before request")

    response = client.responses.create(
        model=model,
        input=[{"role": "user", "content": content}],
    )
    if is_cancelled and is_cancelled():
        raise CancelledError("cancelled after request")

    answer = (response.output_text or "").strip()
    if not answer:
        raise RuntimeError("The model returned an empty response.")
    return answer, prompt_version, _extract_usage(response)


class CancelFlag:
    def __init__(self) -> None:
        self._event = threading.Event()

    def set(self) -> None:
        self._event.set()

    def clear(self) -> None:
        self._event.clear()

    def is_set(self) -> bool:
        return self._event.is_set()
