from __future__ import annotations

import threading
import time
import uuid
from collections import deque
from dataclasses import dataclass, field
from typing import Any

# Never drop these when the queue is full.
PROTECTED = frozenset(
    {
        "status",
        "help",
        "last",
        "cancel",
        "timeout",
        "telegram_offset",
        "summarize_project",
        "summary_commit",
    }
)
READ_ONLY = PROTECTED  # alias used by enqueue path
MUTATING = frozenset(
    {
        "capture",
        "batch_start",
        "batch_add",
        "batch_close",
        "batch_cancel",
        "followup",
        "followup_with_capture",
        "retry",
        "retry_new",
        "explain",
        "new_project",
        "new_question",
        "note",
        "undo",
        "wipe",
        "rename",
    }
)


@dataclass
class Action:
    type: str
    payload: dict[str, Any] = field(default_factory=dict)
    source: str = "system"
    action_id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created_at: float = field(default_factory=time.time)


class ActionQueue:
    """Thread-safe action queue with debounce and max depth."""

    def __init__(self, max_depth: int = 8, debounce_ms: int = 300) -> None:
        self.max_depth = max_depth
        self.debounce_s = debounce_ms / 1000.0
        self._q: deque[Action] = deque()
        self._cond = threading.Condition()
        self._last_hotkey: dict[str, float] = {}
        self._closed = False

    def enqueue(self, action: Action) -> bool:
        with self._cond:
            if self._closed:
                return False

            if action.source == "hotkey":
                now = time.time()
                last = self._last_hotkey.get(action.type, 0.0)
                if now - last < self.debounce_s:
                    return False
                self._last_hotkey[action.type] = now

            if action.type in PROTECTED:
                self._q.append(action)
                self._cond.notify()
                return True

            while len(self._q) >= self.max_depth:
                # Drop oldest mutating action; never drop protected actions.
                dropped = False
                for idx, existing in enumerate(self._q):
                    if existing.type in MUTATING and existing.type not in PROTECTED:
                        del self._q[idx]
                        dropped = True
                        break
                if not dropped:
                    break

            if len(self._q) >= self.max_depth:
                return False

            self._q.append(action)
            self._cond.notify()
            return True

    def get(self, timeout: float | None = 0.5) -> Action | None:
        with self._cond:
            if not self._q:
                self._cond.wait(timeout=timeout)
            if not self._q:
                return None
            return self._q.popleft()

    def close(self) -> None:
        with self._cond:
            self._closed = True
            self._cond.notify_all()
