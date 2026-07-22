from __future__ import annotations

import argparse
import base64
import io
import json
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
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
HISTORY_DIR = CAPTURE_DIR / "history"
LOG_DIR = APP_DIR / "logs"
HISTORY_INDEX = CAPTURE_DIR / "history.jsonl"

CAPTURE_DIR.mkdir(exist_ok=True)
HISTORY_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

logger = logging.getLogger("teaching_screen_assistant")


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
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").upper()

TELEGRAM_ENABLED = os.getenv("TELEGRAM_ENABLED", "false").lower() in {
    "1",
    "true",
    "yes",
    "on",
}
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
# Telegram Bot API hard limit for sendMessage text.
TELEGRAM_MAX_CHARS = env_int("TELEGRAM_MAX_CHARS", 4096)

SYSTEM_INSTRUCTION = """
You are answering a question captured from the user's screen. The question may be
technical, expert-level, a coding challenge, multiple choice, single choice, or
another problem-solving prompt.

Think carefully and critically before answering:
- Read the full question and any visible constraints, code, diagrams, or options.
- Break the problem down logically.
- Check edge cases, assumptions, and common traps.
- Prefer the solution that best satisfies the stated requirements.

Output rules:
- Your entire response must be only the final answer.
- Do not include explanations, reasoning, headings, markdown labels, or commentary.
- If the question is multiple choice or single choice, return only the correct
  option exactly as shown (letter and/or full option text, matching the prompt's
  expected format when clear).
- If the question asks for code, return only the code.
- If the question asks for a short value, expression, or selection, return only that.
- If critical details are unreadable or missing, return only a brief uncertainty
  note (one short line). Do not invent missing content.
- If no question is found in the capture, say so clearly and then you may include
  a short explanation of what is visible or why nothing could be answered.
""".strip()

processing_lock = threading.Lock()

BASE_MODIFIERS = {
    keyboard.Key.alt,
    keyboard.Key.alt_gr,
    keyboard.Key.ctrl,
    keyboard.Key.cmd,
    keyboard.Key.shift,
}


LOG_RULE = "-" * 64
_LEVEL_LABELS = {
    logging.DEBUG: "DBG",
    logging.INFO: "INF",
    logging.WARNING: "WRN",
    logging.ERROR: "ERR",
    logging.CRITICAL: "CRT",
}
_LEVEL_COLORS = {
    logging.DEBUG: "\033[90m",
    logging.INFO: "\033[36m",
    logging.WARNING: "\033[33m",
    logging.ERROR: "\033[31m",
    logging.CRITICAL: "\033[35m",
}
_RESET = "\033[0m"
_DIM = "\033[2m"
_BOLD = "\033[1m"


def _configure_console_io() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    if sys.platform != "win32":
        return
    try:
        import ctypes

        handle = ctypes.windll.kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if ctypes.windll.kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            ctypes.windll.kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


class ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        label = _LEVEL_LABELS.get(record.levelno, record.levelname[:3])
        color = _LEVEL_COLORS.get(record.levelno, "")
        event = getattr(record, "event", "")
        event_part = f"{event:<8} " if event else ""
        timestamp = self.formatTime(record, "%H:%M:%S")
        message = record.getMessage()
        # Keep banner/rule lines uncluttered.
        if event == "BANNER" or not message:
            line = f"{_DIM}{message}{_RESET}"
        else:
            line = (
                f"{_DIM}{timestamp}{_RESET} "
                f"{color}{_BOLD}{label}{_RESET} "
                f"{_DIM}{event_part}{_RESET}{message}"
            )
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


class FileFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        label = _LEVEL_LABELS.get(record.levelno, record.levelname[:3])
        event = getattr(record, "event", "-")
        timestamp = self.formatTime(record, "%Y-%m-%d %H:%M:%S")
        line = f"{timestamp} | {label} | {event:<8} | {record.getMessage()}"
        if record.exc_info:
            line = f"{line}\n{self.formatException(record.exc_info)}"
        return line


def configure_logging() -> None:
    _configure_console_io()
    level = getattr(logging, LOG_LEVEL, logging.INFO)
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    console = logging.StreamHandler(sys.stdout)
    console.setLevel(level)
    console.setFormatter(ConsoleFormatter())
    logger.addHandler(console)

    file_handler = RotatingFileHandler(
        LOG_DIR / "app.log",
        maxBytes=1_000_000,
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setLevel(level)
    file_handler.setFormatter(FileFormatter())
    logger.addHandler(file_handler)


def log(level: int, event: str, message: str, *args) -> None:
    logger.log(level, message, *args, extra={"event": event})


def log_info(event: str, message: str, *args) -> None:
    log(logging.INFO, event, message, *args)


def log_warn(event: str, message: str, *args) -> None:
    log(logging.WARNING, event, message, *args)


def log_error(event: str, message: str, *args) -> None:
    log(logging.ERROR, event, message, *args)


def log_exception(event: str, message: str, *args) -> None:
    logger.exception(message, *args, extra={"event": event})


def log_rule() -> None:
    logger.info(LOG_RULE, extra={"event": "BANNER"})


def log_blank() -> None:
    logger.info("", extra={"event": "BANNER"})


def log_section(title: str) -> None:
    log_blank()
    log_rule()
    log_info("SECTION", title)
    log_rule()


def log_step(step: int, total: int, event: str, message: str, *args) -> None:
    log_info(event, f"[{step}/{total}] {message}", *args)


def log_detail(label: str, value: object) -> None:
    log_info("DETAIL", f"        {label:<12} {value}")


def log_answer_block(answer: str) -> None:
    log_blank()
    log_rule()
    log_info("ANSWER", "Model response")
    log_rule()
    for line in answer.splitlines() or [answer]:
        logger.info(line, extra={"event": "ANSWER"})
    log_rule()


def log_startup_banner(*, self_test: bool = False) -> None:
    log_blank()
    logger.info("+" + "=" * 62 + "+", extra={"event": "BANNER"})
    logger.info(
        "|" + "  Teaching Screen Assistant".ljust(62) + "|",
        extra={"event": "BANNER"},
    )
    logger.info("+" + "=" * 62 + "+", extra={"event": "BANNER"})
    log_info("START", "Ready" if not self_test else "Self-test mode")
    log_detail("Model", MODEL)
    log_detail("Hotkey", HOTKEY)
    log_detail(
        "Region",
        f"left={REGION.left} top={REGION.top} "
        f"width={REGION.width} height={REGION.height}",
    )
    log_detail("Save", SAVE_CAPTURE)
    log_detail("Log level", LOG_LEVEL)
    log_detail("Captures", CAPTURE_DIR)
    log_detail("Log file", LOG_DIR / "app.log")
    if TELEGRAM_ENABLED:
        log_detail("Telegram", f"enabled (chat {TELEGRAM_CHAT_ID})")
    else:
        log_detail("Telegram", "disabled")
    if not self_test:
        log_info("START", "Listening... keep this terminal open (Ctrl+C to stop)")
    log_rule()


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

    if TELEGRAM_ENABLED:
        missing = [
            name
            for name, value in (
                ("TELEGRAM_BOT_TOKEN", TELEGRAM_BOT_TOKEN),
                ("TELEGRAM_CHAT_ID", TELEGRAM_CHAT_ID),
            )
            if not value or value.startswith("replace_with_")
        ]
        if missing:
            raise RuntimeError(
                "TELEGRAM_ENABLED is true but Telegram config is incomplete. Set: "
                + ", ".join(missing)
            )


def send_telegram(body: str) -> int | None:
    """Send body via Telegram Bot API. Returns message_id on success."""
    if not TELEGRAM_ENABLED:
        return None

    text = body.strip()
    if not text:
        log_warn("TELEGRAM", "Skipping send: empty message body")
        return None

    if len(text) > TELEGRAM_MAX_CHARS:
        log_warn(
            "TELEGRAM",
            "Message truncated from %s to %s characters",
            len(text),
            TELEGRAM_MAX_CHARS,
        )
        text = text[: TELEGRAM_MAX_CHARS - 3] + "..."

    import urllib.error
    import urllib.request

    payload = json.dumps(
        {
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            result = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"Telegram API HTTP {exc.code}: {detail}") from exc

    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")

    message_id = result.get("result", {}).get("message_id")
    log_info(
        "TELEGRAM",
        "Sent to chat %s (message_id=%s)",
        TELEGRAM_CHAT_ID,
        message_id,
    )
    return message_id


def deliver_answer(answer: str) -> None:
    log_answer_block(answer)

    pyperclip.copy(answer)
    log_info("DELIVER", "Copied answer to clipboard")

    if TELEGRAM_ENABLED:
        try:
            send_telegram(answer)
            log_info("DELIVER", "Telegram delivery complete")
        except Exception:
            log_exception("TELEGRAM", "Telegram delivery failed")
            log_warn("DELIVER", "Clipboard OK; Telegram failed — see error above")
    else:
        log_info("DELIVER", "Telegram skipped (disabled)")


def capture_region(region: CaptureRegion) -> bytes:
    monitor = {
        "left": region.left,
        "top": region.top,
        "width": region.width,
        "height": region.height,
    }

    with mss.MSS() as screen:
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


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def save_capture_record(
    image_bytes: bytes,
    *,
    status: str,
    started_at: datetime,
    finished_at: datetime,
    answer: str | None = None,
    error: str | None = None,
) -> dict:
    """Save latest.png, a dated history image, sidecar metadata, and index entry."""
    capture_id = uuid.uuid4().hex[:12]
    stamp = started_at.strftime("%Y%m%d_%H%M%S_%f")
    stem = f"{stamp}_{capture_id}"
    image_name = f"{stem}.png"
    meta_name = f"{stem}.json"

    latest_path = CAPTURE_DIR / "latest_capture.png"
    history_image = HISTORY_DIR / image_name
    history_meta = HISTORY_DIR / meta_name

    metadata = {
        "id": capture_id,
        "started_at": started_at.isoformat(),
        "finished_at": finished_at.isoformat(),
        "duration_ms": int((finished_at - started_at).total_seconds() * 1000),
        "status": status,
        "model": MODEL,
        "hotkey": HOTKEY,
        "region": asdict(REGION),
        "image_bytes": len(image_bytes),
        "image_file": f"history/{image_name}",
        "metadata_file": f"history/{meta_name}",
        "latest_file": "latest_capture.png",
        "answer": answer,
        "error": error,
    }

    if not SAVE_CAPTURE:
        log_info("SAVE", "SAVE_CAPTURE=false — skipped local retention")
        return metadata

    latest_path.write_bytes(image_bytes)
    history_image.write_bytes(image_bytes)
    history_meta.write_text(json.dumps(metadata, indent=2), encoding="utf-8")

    with HISTORY_INDEX.open("a", encoding="utf-8") as index_file:
        index_file.write(json.dumps(metadata, separators=(",", ":")) + "\n")

    log_info(
        "SAVE",
        "Stored %s (%s) -> %s",
        capture_id,
        status,
        history_image.relative_to(APP_DIR),
    )
    return metadata


def process_capture(client: OpenAI) -> None:
    if not processing_lock.acquire(blocking=False):
        log_warn("BUSY", "Already processing a capture — ignoring this trigger")
        return

    started_at = utc_now()
    image_bytes = b""
    try:
        log_section(f"CAPTURE CYCLE  |  hotkey {HOTKEY}")
        log_step(1, 4, "CAPTURE", "Grabbing screen region")
        image_bytes = capture_region(REGION)
        log_detail("Bytes", len(image_bytes))
        log_detail("Region", asdict(REGION))

        log_step(2, 4, "MODEL", "Sending image to %s", MODEL)
        answer = analyse_question(client, image_bytes)
        finished_at = utc_now()
        duration_ms = int((finished_at - started_at).total_seconds() * 1000)
        log_detail("Latency", f"{duration_ms} ms")

        log_step(3, 4, "SAVE", "Writing latest + history metadata")
        save_capture_record(
            image_bytes,
            status="success",
            started_at=started_at,
            finished_at=finished_at,
            answer=answer,
        )

        log_step(4, 4, "DELIVER", "Clipboard%s" % (" + Telegram" if TELEGRAM_ENABLED else ""))
        deliver_answer(answer)

        log_rule()
        log_info("DONE", "Capture cycle finished successfully")
        log_rule()

    except Exception as exc:
        finished_at = utc_now()
        message = f"Teaching Screen Assistant error: {exc}"
        log_exception("ERROR", "Capture cycle failed: %s", exc)
        if image_bytes:
            try:
                save_capture_record(
                    image_bytes,
                    status="error",
                    started_at=started_at,
                    finished_at=finished_at,
                    error=str(exc),
                )
            except Exception:
                log_exception("SAVE", "Failed to persist error capture metadata")
        try:
            pyperclip.copy(message)
            log_warn("DELIVER", "Error message copied to clipboard")
        except Exception:
            log_exception("DELIVER", "Failed to copy error message to clipboard")
        log_rule()
        log_error("DONE", "Capture cycle ended with errors")
        log_rule()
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
        logger.debug("Hotkey listener started for %s", HOTKEY, extra={"event": "LISTEN"})
        if stop_event is None:
            listener.join()
            return

        while not stop_event.is_set():
            time.sleep(0.05)
        listener.stop()
        logger.debug("Hotkey listener stopped.", extra={"event": "LISTEN"})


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

    logger.debug("Injecting hotkey keys: %s", to_press, extra={"event": "TEST"})
    for key in to_press:
        controller.press(key)
    time.sleep(0.05)
    for key in reversed(to_press):
        controller.release(key)


def self_test(client: OpenAI) -> int:
    log_section("SELF-TEST  |  injecting hotkey")
    activated = threading.Event()
    stop_event = threading.Event()
    errors: list[BaseException] = []

    def on_activate() -> None:
        if activated.is_set():
            return
        log_info("HOTKEY", "Detected %s", HOTKEY)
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
        log_error("TEST", "Failed to inject hotkey: %s", exc)
        stop_event.set()
        listener_thread.join(timeout=2)
        return 1

    if not activated.wait(5):
        log_error("TEST", "Hotkey listener did not activate after injected keypress")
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
        log_error("TEST", "Capture failed during self-test: %s", errors[0])
        return 1

    log_section("SELF-TEST PASSED")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Teaching Screen Assistant")
    parser.add_argument(
        "--self-test",
        action="store_true",
        help="Inject the configured hotkey and run one capture cycle, then exit.",
    )
    args = parser.parse_args()

    configure_logging()
    validate_configuration()
    client = OpenAI()

    log_startup_banner(self_test=args.self_test)

    if args.self_test:
        return self_test(client)

    def on_activate() -> None:
        log_blank()
        log_info("HOTKEY", "Triggered %s - starting capture worker", HOTKEY)
        threading.Thread(
            target=process_capture,
            args=(client,),
            daemon=True,
        ).start()

    try:
        run_hotkey_listener(on_activate)
    except KeyboardInterrupt:
        log_blank()
        log_info("STOP", "Stopped by user")
        log_rule()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
