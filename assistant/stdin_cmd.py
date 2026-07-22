from __future__ import annotations

import sys
import threading

from assistant.logging_setup import log_info, log_warn
from assistant.queue import Action, ActionQueue


def parse_stdin_line(line: str) -> Action | None:
    text = line.strip()
    if not text.startswith(":"):
        return None
    body = text[1:].strip()
    if not body:
        return None
    parts = body.split(maxsplit=1)
    cmd = parts[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    if cmd == "retry" and rest.lower() == "new":
        return Action(type="retry_new", source="stdin")
    mapping = {
        "help": ("help", {}),
        "status": ("status", {}),
        "capture": ("capture", {}),
        "batch": ("batch_start", {}),
        "batchclose": ("batch_close", {}),
        "batchcancel": ("batch_cancel", {}),
        "newquestion": ("new_question", {}),
        "retry": ("retry", {}),
        "explain": ("explain", {}),
        "last": ("last", {}),
        "cancel": ("cancel", {}),
        "undo": ("undo", {}),
    }
    if cmd in mapping:
        return Action(type=mapping[cmd][0], payload=mapping[cmd][1], source="stdin")
    if cmd == "followup":
        return Action(type="followup", payload={"text": rest}, source="stdin")
    if cmd == "followup_shot":
        return Action(type="followup_with_capture", payload={"text": rest}, source="stdin")
    if cmd == "note":
        return Action(type="note", payload={"text": rest}, source="stdin")
    if cmd == "newproject":
        return Action(type="new_project", payload={"name": rest}, source="stdin")
    if cmd == "rename":
        return Action(type="rename", payload={"name": rest}, source="stdin")
    if cmd == "wipe":
        bits = rest.split()
        scope = bits[0].lower() if bits else "project"
        confirm = bits[1].upper() if len(bits) > 1 else ""
        return Action(
            type="wipe",
            payload={"scope": scope, "confirm": confirm},
            source="stdin",
        )
    return None


class StdinCommandMode:
    def __init__(self, queue: ActionQueue) -> None:
        self.queue = queue
        self._thread: threading.Thread | None = None

    @property
    def available(self) -> bool:
        return sys.stdin is not None and sys.stdin.isatty()

    def start(self) -> None:
        if not self.available:
            log_warn("MODE", "Stdin is not a TTY — :commands disabled")
            return
        self._thread = threading.Thread(target=self._loop, name="stdin-cmd", daemon=True)
        self._thread.start()
        log_info("MODE", "Stdin :commands enabled")

    def _loop(self) -> None:
        while True:
            try:
                line = sys.stdin.readline()
            except Exception:
                break
            if line == "":
                break
            action = parse_stdin_line(line)
            if action:
                self.queue.enqueue(action)
            else:
                log_warn("MODE", "Unknown stdin command. Try :help")
