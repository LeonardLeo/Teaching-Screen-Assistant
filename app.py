from __future__ import annotations

import argparse
import base64
import io
import os
import sys
import threading
import time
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

BASE_MODIFIERS = {
    keyboard.Key.alt,
    keyboard.Key.alt_gr,
    keyboard.Key.ctrl,
    keyboard.Key.cmd,
    keyboard.Key.shift,
}


def hotkey_token(key, canonical=None):
    """Normalise listener keys and HotKey.parse results to comparable tokens."""
    if canonical is not None:
        key = canonical(key)

    if isinstance(key, keyboard.Key):
        if key in BASE_MODIFIERS:
            return key
        value = getattr(key, "value", None)
        if isinstance(value, keyboard.KeyCode) and value.vk is not None:
            return ("vk", value.vk)
        return key

    if isinstance(key, keyboard.KeyCode):
        if key.vk is not None:
            return ("vk", key.vk)
        if key.char:
            return ("char", key.char.lower())

    return key


def parsed_hotkey_tokens(hotkey: str) -> set:
    return {hotkey_token(part) for part in keyboard.HotKey.parse(hotkey)}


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


def run_hotkey_listener(on_activate, *, stop_event: threading.Event | None = None) -> None:
    required = parsed_hotkey_tokens(HOTKEY)
    pressed: set = set()
    listener_holder: dict[str, keyboard.Listener] = {}

    def token_for(key):
        listener = listener_holder["listener"]
        return hotkey_token(key, canonical=listener.canonical)

    def on_press(key, *args):
        token = token_for(key)
        already_active = required <= pressed
        pressed.add(token)
        if required <= pressed and not already_active:
            on_activate()

    def on_release(key, *args):
        pressed.discard(token_for(key))

    with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
        listener_holder["listener"] = listener
        if stop_event is None:
            listener.join()
            return

        while not stop_event.is_set():
            time.sleep(0.05)
        listener.stop()


def inject_hotkey() -> None:
    """Synthesize the configured hotkey so automated tests do not need a physical keypress."""
    keys = keyboard.HotKey.parse(HOTKEY)
    controller = keyboard.Controller()

    # Prefer Key enum members for special keys so Controllers emit real key events.
    to_press = []
    for key in keys:
        if isinstance(key, keyboard.KeyCode) and key.vk is not None:
            matched = next(
                (
                    special
                    for special in keyboard.Key
                    if isinstance(special.value, keyboard.KeyCode)
                    and special.value.vk == key.vk
                ),
                key,
            )
            to_press.append(matched)
        else:
            to_press.append(key)

    for key in to_press:
        controller.press(key)
    time.sleep(0.05)
    for key in reversed(to_press):
        controller.release(key)


def self_test(client: OpenAI) -> int:
    print("Running hotkey self-test (injecting configured hotkey)...")
    activated = threading.Event()
    stop_event = threading.Event()
    errors: list[BaseException] = []

    def on_activate() -> None:
        if activated.is_set():
            return
        print(f"\n[INFO] Hotkey {HOTKEY} detected.")
        activated.set()
        try:
            process_capture(client)
        except BaseException as exc:  # noqa: BLE001 - surface test failures
            errors.append(exc)
        finally:
            stop_event.set()

    listener_thread = threading.Thread(
        target=run_hotkey_listener,
        args=(on_activate,),
        kwargs={"stop_event": stop_event},
        daemon=True,
    )
    listener_thread.start()
    time.sleep(0.4)

    try:
        inject_hotkey()
    except Exception as exc:
        print(f"[ERROR] Failed to inject hotkey: {exc}")
        stop_event.set()
        listener_thread.join(timeout=2)
        return 1

    if not activated.wait(5):
        print("[ERROR] Hotkey listener did not activate after injected keypress.")
        stop_event.set()
        listener_thread.join(timeout=2)
        return 1

    # Allow capture/API work to finish before exiting.
    deadline = time.time() + 90
    while time.time() < deadline and not stop_event.wait(0.1):
        if not processing_lock.locked():
            break

    stop_event.set()
    listener_thread.join(timeout=2)

    if errors:
        print(f"[ERROR] Capture failed during self-test: {errors[0]}")
        return 1

    print("[OK] Self-test passed: hotkey injection + capture pipeline.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Teaching Screen Assistant")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Inject the configured hotkey and run one capture cycle, then exit.",
    )
    args = parser.parse_args()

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
    if args.self_test:
        print("Mode: self-test")
    else:
        print("Keep this terminal open. Press Ctrl+C here to stop.")
    print("-" * 72)

    if args.self_test:
        return self_test(client)

    def on_activate() -> None:
        print(f"\n[INFO] Hotkey {HOTKEY} detected.")
        threading.Thread(
            target=process_capture,
            args=(client,),
            daemon=True,
        ).start()

    run_hotkey_listener(on_activate)
    return 0


if __name__ == "__main__":
    sys.exit(main())
