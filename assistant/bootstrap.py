from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from openai import OpenAI

from assistant.config import Settings, load_settings
from assistant.db.store import Store
from assistant.delivery.telegram_out import send_telegram
from assistant.dispatcher import Dispatcher
from assistant.logging_setup import (
    configure_logging,
    log_detail,
    log_info,
    log_rule,
    log_section,
    log_warn,
    logger,
)
from assistant.media.capture import screen_bounds
from assistant.modes.hotkeys import HotkeyMode
from assistant.modes.hybrid import HybridMode
from assistant.modes.telegram_mode import TelegramMode
from assistant.processes.base import ProcessManager
from assistant.queue import Action, ActionQueue
from assistant.stdin_cmd import StdinCommandMode
from assistant.telegram.commands import HELP_TEXT


def make_notifier(settings: Settings) -> Callable[[str], None]:
    def notify(message: str) -> None:
        logger.info(message, extra={"event": "NOTIFY"})
        if settings.telegram_enabled:
            try:
                send_telegram(
                    bot_token=settings.telegram_bot_token,
                    chat_id=settings.telegram_chat_id,
                    body=message,
                    max_chars=settings.telegram_max_chars,
                )
            except Exception:
                pass

    return notify


def print_banner(settings: Settings, *, stdin_ok: bool, mode_note: str = "") -> None:
    logger.info("+" + "=" * 62 + "+", extra={"event": "BANNER"})
    logger.info(
        "|" + "  Teaching Screen Assistant v2".ljust(62) + "|",
        extra={"event": "BANNER"},
    )
    logger.info("+" + "=" * 62 + "+", extra={"event": "BANNER"})
    log_info("START", "Mode: %s%s", settings.control_mode, f" ({mode_note})" if mode_note else "")
    log_detail("Model", settings.openai_model)
    log_detail("Hotkey capture", settings.hotkeys.get("capture"))
    log_detail(
        "Region",
        f"left={settings.region.left} top={settings.region.top} "
        f"width={settings.region.width} height={settings.region.height}",
    )
    try:
        bounds = screen_bounds()
        log_detail(
            "Screen",
            f"left={bounds['left']} top={bounds['top']} "
            f"width={bounds['width']} height={bounds['height']}",
        )
        r = settings.region
        region_right = r.left + r.width
        region_bottom = r.top + r.height
        screen_right = bounds["left"] + bounds["width"]
        screen_bottom = bounds["top"] + bounds["height"]
        if (
            r.left < bounds["left"]
            or r.top < bounds["top"]
            or region_right > screen_right
            or region_bottom > screen_bottom
        ):
            log_warn(
                "START",
                "Capture region is outside virtual screen bounds "
                "(region=%s,%s %sx%s vs screen=%s,%s %sx%s)",
                r.left,
                r.top,
                r.width,
                r.height,
                bounds["left"],
                bounds["top"],
                bounds["width"],
                bounds["height"],
            )
    except Exception as exc:
        log_warn("START", "Could not read screen bounds: %s", exc)
    log_detail("Telegram", "enabled" if settings.telegram_enabled else "disabled")
    log_detail("Stdin cmds", "yes" if stdin_ok else "no (not a TTY)")
    log_detail("Memory DB", settings.memory_db)
    log_info("START", "Privacy: local wipe does not delete Telegram history")
    log_info("HELP", HELP_TEXT.replace("\n", " | "))
    log_info("START", "Listening... Ctrl+C to stop. Stdin: :help")
    log_rule()


def build_runtime(settings: Settings) -> tuple[ActionQueue, Dispatcher, ProcessManager, object]:
    configure_logging(settings.log_dir, settings.log_level)
    store = Store(settings.memory_db)
    if settings.memory_retention_days > 0:
        pruned = store.prune_older_than(settings.memory_retention_days)
        if pruned:
            log_info("MEMORY", "Pruned %s old turns", pruned)

    # Clean stale batch dirs older than 24h
    _cleanup_stale_batches(settings.batch_dir)

    client = OpenAI(api_key=settings.openai_api_key)
    queue = ActionQueue()
    notify = make_notifier(settings)
    manager = ProcessManager(settings, store, client, queue, notify=notify)
    dispatcher = Dispatcher(queue, manager)

    if settings.control_mode == "hotkeys":
        mode: object = _HotkeysOnly(queue, settings)
    elif settings.control_mode == "telegram":
        mode = _TelegramPlusHotkeys(queue, store, settings)
    else:
        mode = HybridMode(queue, store, settings)

    return queue, dispatcher, manager, mode


class _HotkeysOnly:
    def __init__(self, queue: ActionQueue, settings: Settings) -> None:
        self.hotkeys = HotkeyMode(queue, settings.hotkeys)
        self.stdin = StdinCommandMode(queue)

    def start(self) -> None:
        self.hotkeys.start()
        self.stdin.start()

    def stop(self) -> None:
        self.hotkeys.stop()


class _TelegramPlusHotkeys:
    """Telegram mode still keeps capture hotkeys for speed (per plan)."""

    def __init__(self, queue: ActionQueue, store: Store, settings: Settings) -> None:
        self.hotkeys = HotkeyMode(queue, settings.hotkeys)
        self.stdin = StdinCommandMode(queue)
        self.telegram = TelegramMode(
            queue,
            store,
            bot_token=settings.telegram_bot_token,
            chat_id=settings.telegram_chat_id,
        )

    def start(self) -> None:
        self.hotkeys.start()
        self.stdin.start()
        self.telegram.start()

    def stop(self) -> None:
        self.hotkeys.stop()
        self.telegram.stop()


def _cleanup_stale_batches(batch_dir: Path) -> None:
    if not batch_dir.exists():
        return
    cutoff = time.time() - 86400
    for path in batch_dir.iterdir():
        try:
            if path.is_dir() and path.stat().st_mtime < cutoff:
                for child in path.glob("*"):
                    child.unlink(missing_ok=True)
                path.rmdir()
        except Exception:
            pass


def run_self_test(settings: Settings) -> int:
    from PIL import Image, ImageDraw
    import io

    queue, dispatcher, manager, _mode = build_runtime(settings)
    print_banner(settings, stdin_ok=False, mode_note="self-test")
    dispatcher.start()

    # Synthetic images to avoid depending on desktop content
    def synth(label: str) -> bytes:
        img = Image.new("RGB", (800, 400), color=(245, 245, 245))
        draw = ImageDraw.Draw(img)
        draw.text((40, 180), f"Self-test question: {label}. Answer: 42", fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    # Monkeypatch grab for deterministic test
    from assistant.processes import base as processes_base

    shots = [synth("A"), synth("B")]
    idx = {"n": 0}

    def fake_grab(region):
        i = min(idx["n"], len(shots) - 1)
        idx["n"] += 1
        return shots[i]

    processes_base.capture_region = fake_grab  # type: ignore[attr-defined]
    manager._grab = lambda: fake_grab(settings.region)  # type: ignore[method-assign]

    def wait_until(pred, timeout: float, label: str) -> bool:
        deadline = time.time() + timeout
        while time.time() < deadline:
            if pred():
                return True
            time.sleep(0.05)
        log_warn("TEST", "Timed out waiting for %s (state=%s)", label, manager.state)
        return False

    def wait_llm_roundtrip() -> bool:
        if not wait_until(lambda: manager.state == "llm_busy", 15, "llm_busy"):
            return False
        return wait_until(
            lambda: manager.state == "idle",
            settings.llm_timeout_seconds + 60,
            "idle after LLM",
        )

    log_section("SELF-TEST")
    queue.enqueue(Action(type="new_project", payload={"name": "self-test"}, source="test"))
    if not wait_until(
        lambda: manager.store.get_active()[0] is not None and manager.state == "idle",
        10,
        "project created",
    ):
        dispatcher.stop()
        return 1

    queue.enqueue(Action(type="capture", source="test"))
    if not wait_llm_roundtrip():
        dispatcher.stop()
        return 1

    queue.enqueue(Action(type="batch_start", source="test"))
    if not wait_until(lambda: manager.state == "batch_open", 10, "batch_open"):
        dispatcher.stop()
        return 1
    queue.enqueue(Action(type="capture", source="test"))
    if not wait_until(lambda: bool(manager.batch and len(manager.batch.png_bytes) >= 1), 10, "batch shot 1"):
        dispatcher.stop()
        return 1
    queue.enqueue(Action(type="capture", source="test"))
    if not wait_until(lambda: bool(manager.batch and len(manager.batch.png_bytes) >= 2), 10, "batch shot 2"):
        dispatcher.stop()
        return 1
    queue.enqueue(Action(type="batch_close", source="test"))
    if not wait_llm_roundtrip():
        dispatcher.stop()
        return 1

    project_id, group_id = manager.store.get_active()
    turns = manager.store.turns_for_group(group_id, limit=10) if group_id else []
    kinds = {t.get("kind") for t in turns}
    ok = (
        len(turns) >= 2
        and "capture" in kinds
        and "multi_capture" in kinds
        and any(t.get("answer") for t in turns)
    )
    queue.enqueue(Action(type="status", source="test"))
    time.sleep(0.3)
    dispatcher.stop()
    if ok:
        log_section("SELF-TEST PASSED")
        return 0
    log_warn("TEST", "SELF-TEST FAILED — expected capture + multi_capture answers, got %s", kinds)
    return 1
