from __future__ import annotations

import threading

from assistant.logging_setup import log_info, log_warn
from assistant.processes.base import ProcessManager
from assistant.queue import ActionQueue


class Dispatcher:
    def __init__(self, queue: ActionQueue, manager: ProcessManager) -> None:
        self.queue = queue
        self.manager = manager
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="dispatcher", daemon=True)
        self._thread.start()
        log_info("MODE", "Dispatcher started")

    def stop(self) -> None:
        self._stop.set()
        self.queue.close()
        if self._thread:
            self._thread.join(timeout=2)

    def _loop(self) -> None:
        while not self._stop.is_set():
            action = self.queue.get(timeout=0.5)
            if action is None:
                # Periodic reconcile without action
                self.manager._reconcile_timeouts()
                continue
            try:
                self.manager.handle(action)
            except Exception:
                log_warn("PROCESS", "Dispatcher handler crashed — see logs")
                from assistant.logging_setup import log_exception

                log_exception("PROCESS", "Unhandled process error")
