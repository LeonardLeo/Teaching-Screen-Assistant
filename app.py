from __future__ import annotations

import base64
import io
import os
import threading
from dataclasses import dataclass
from pathlib import Path

import mss
import pyperclip
from dotenv import load_dotenv
from openai import OpenAI
from PIL import Image
from pynput import keyboard

load_dotenv()

APP_DIR = Path(__file__).resolve().parent
CAPTURE_DIR = APP_DIR / "captures"
CAPTURE_DIR.mkdir(exist_ok=True)


@dataclass(frozen=True)
class CaptureRegion:
    left: int
    top: int
    width: int
    height: int


def env_int(name: str, default: int) -> int:
    value = os.getenv(name, str(default))
    try:
        return int(value)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, received: {value!r}") from exc


REGION = CaptureRegion(
    left=env_int("CAPTURE_LEFT", 200),
    top=env_int("CAPTURE_TOP", 150),
    width=env_int("CAPTURE_WIDTH", 1200),
    height=env_int("CAPTURE_HEIGHT", 700),
)

MODEL = os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
HOTKEY = os.getenv("HOTKEY", "<ctrl>+<shift>+q")
SAVE_CAPTURE = os.getenv("SAVE_CAPTURE", "true").lower() in {"1", "true", "yes", "on"}

SYSTEM_INSTRUCTION = """
You are an instructor-support assistant being used during a disclosed teaching
session. Read the visible learning question and help the instructor teach it.

Return:
1. Interpreted question
2. Direct answer
3. Clear step-by-step explanation
4. A short teaching tip or common misconception
5. Any uncertainty caused by unreadable or missing information

Do not invent unreadable details. State uncertainty clearly. Do not assist with
a live closed-book examination, unauthorized assessment, or cheating. When a
question appears to be graded, provide conceptual guidance rather than a
paste-ready submission.
""".strip()

processing_lock = threading.Lock()


def validate_configuration() -> None:
    if not os.getenv("OPENAI_API_KEY"):
        raise RuntimeError(
            "OPENAI_API_KEY is missing. Copy .env.example to .env and add your key."
        )

    if REGION.width <= 0 or REGION.height <= 0:
        raise ValueError("CAPTURE_WIDTH and CAPTURE_HEIGHT must be greater than zero.")


def capture_region(region: CaptureRegion) -> bytes:
    monitor = {
        "left": region.left,
        "top": region.top,
        "width": region.width,
        "height": region.height,
    }

    with mss.mss() as screen:
        screenshot = screen.grab(monitor)

    image = Image.frombytes("RGB", screenshot.size, screenshot.rgb)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def encode_image(image_bytes: bytes) -> str:
    encoded = base64.b64encode(image_bytes).decode("utf-8")
    return f"data:image/png;base64,{encoded}"


def analyse_question(client: OpenAI, image_bytes: bytes) -> str:
    response = client.responses.create(
        model=MODEL,
        input=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "input_text",
                        "text": SYSTEM_INSTRUCTION,
                    },
                    {
                        "type": "input_image",
                        "image_url": encode_image(image_bytes),
                    },
                ],
            }
        ],
    )

    answer = response.output_text.strip()
    if not answer:
        raise RuntimeError("The model returned an empty response.")
    return answer


def save_latest_capture(image_bytes: bytes) -> None:
    if SAVE_CAPTURE:
        (CAPTURE_DIR / "latest_capture.png").write_bytes(image_bytes)


def process_capture(client: OpenAI) -> None:
    if not processing_lock.acquire(blocking=False):
        print("[INFO] A screenshot is already being processed.")
        return

    try:
        print("[1/3] Capturing configured screen region...")
        image_bytes = capture_region(REGION)
        save_latest_capture(image_bytes)

        print("[2/3] Sending image to the teaching assistant...")
        answer = analyse_question(client, image_bytes)

        print("[3/3] Copying response to clipboard...")
        pyperclip.copy(answer)

        print("\n" + "=" * 72)
        print(answer)
        print("=" * 72)
        print("Copied to clipboard. Review it, then paste with Ctrl+V.\n")

    except Exception as exc:
        message = f"Teaching Screen Assistant error: {exc}"
        print(f"\n[ERROR] {message}\n")
        try:
            pyperclip.copy(message)
        except Exception:
            pass
    finally:
        processing_lock.release()


def main() -> None:
    validate_configuration()
    client = OpenAI()

    print("Teaching Screen Assistant")
    print("-" * 72)
    print(f"Model: {MODEL}")
    print(f"Hotkey: {HOTKEY}")
    print(
        "Capture region: "
        f"left={REGION.left}, top={REGION.top}, "
        f"width={REGION.width}, height={REGION.height}"
    )
    print("Keep this terminal open. Press Ctrl+C here to stop.")
    print("-" * 72)

    hotkey = keyboard.HotKey(
        keyboard.HotKey.parse(HOTKEY),
        lambda: threading.Thread(
            target=process_capture,
            args=(client,),
            daemon=True,
        ).start(),
    )

    def canonicalise(function):
        return lambda key: function(listener.canonical(key))

    with keyboard.Listener() as listener:
        listener.on_press = canonicalise(hotkey.press)
        listener.on_release = canonicalise(hotkey.release)
        listener.join()


if __name__ == "__main__":
    main()
