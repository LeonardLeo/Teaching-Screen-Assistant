from __future__ import annotations

import threading
import time

from pynput import keyboard

from assistant.logging_setup import log_info
from assistant.queue import Action, ActionQueue

BASE_MODIFIERS = {
    keyboard.Key.alt,
    keyboard.Key.alt_gr,
    keyboard.Key.ctrl,
    keyboard.Key.cmd,
    keyboard.Key.shift,
}


def hotkey_token(key, canonical=None):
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


def parsed_tokens(hotkey: str) -> set:
    return {hotkey_token(part) for part in keyboard.HotKey.parse(hotkey)}


class HotkeyMode:
    """Multi-hotkey listener that only enqueues actions."""

    ACTION_MAP = {
        "capture": "capture",
        "batch_start": "batch_start",
        "batch_close": "batch_close",
        "batch_cancel": "batch_cancel",
        "new_project": "new_project",
        "new_question": "new_question",
        "retry": "retry",
        "explain": "explain",
        "status": "status",
        "cancel": "cancel",
        "last": "last",
    }

    def __init__(self, queue: ActionQueue, hotkeys: dict[str, str]) -> None:
        self.queue = queue
        self.hotkeys = hotkeys
        self._listener: keyboard.Listener | None = None
        self._thread: threading.Thread | None = None
        self._bindings: list[tuple[set, str]] = []
        for name, action_type in self.ACTION_MAP.items():
            chord = hotkeys.get(name)
            if chord:
                self._bindings.append((parsed_tokens(chord), action_type))

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hotkeys", daemon=True)
        self._thread.start()
        log_info("MODE", "Hotkey listener started (%s bindings)", len(self._bindings))

    def stop(self) -> None:
        if self._listener:
            self._listener.stop()

    def _run(self) -> None:
        pressed: set = set()
        listener_holder: dict[str, keyboard.Listener] = {}

        def token_for(key):
            return hotkey_token(key, canonical=listener_holder["listener"].canonical)

        def fire(action_type: str) -> None:
            self.queue.enqueue(Action(type=action_type, source="hotkey"))

        active: set[str] = set()

        def on_press(key, *args):
            token = token_for(key)
            pressed.add(token)
            for required, action_type in self._bindings:
                if required <= pressed:
                    if action_type not in active:
                        active.add(action_type)
                        fire(action_type)

        def on_release(key, *args):
            pressed.discard(token_for(key))
            for required, action_type in self._bindings:
                if not required <= pressed:
                    active.discard(action_type)

        with keyboard.Listener(on_press=on_press, on_release=on_release) as listener:
            listener_holder["listener"] = listener
            self._listener = listener
            listener.join()


def run_check_hotkeys(hotkeys: dict[str, str]) -> int:
    """Interactive tap-to-verify: print which configured action fires."""
    print("Hotkey check mode — press configured chords. Ctrl+C to exit.")
    for name, chord in hotkeys.items():
        print(f"  {name}: {chord}")
    q = ActionQueue(debounce_ms=0)
    mode = HotkeyMode(q, hotkeys)
    mode.start()
    try:
        while True:
            action = q.get(timeout=0.5)
            if action:
                print(f"OK: detected {action.type}")
    except KeyboardInterrupt:
        print("\nHotkey check stopped.")
    finally:
        mode.stop()
        time.sleep(0.2)
    return 0
