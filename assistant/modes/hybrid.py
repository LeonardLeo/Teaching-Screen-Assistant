from __future__ import annotations

from assistant.config import Settings
from assistant.db.store import Store
from assistant.modes.hotkeys import HotkeyMode
from assistant.modes.telegram_mode import TelegramMode
from assistant.queue import ActionQueue
from assistant.stdin_cmd import StdinCommandMode


class HybridMode:
    def __init__(self, queue: ActionQueue, store: Store, settings: Settings) -> None:
        self.hotkeys = HotkeyMode(queue, settings.hotkeys)
        self.stdin = StdinCommandMode(queue)
        self.telegram: TelegramMode | None = None
        if settings.telegram_enabled:
            self.telegram = TelegramMode(
                queue,
                store,
                bot_token=settings.telegram_bot_token,
                chat_id=settings.telegram_chat_id,
            )

    def start(self) -> None:
        self.hotkeys.start()
        self.stdin.start()
        if self.telegram:
            self.telegram.start()

    def stop(self) -> None:
        self.hotkeys.stop()
        if self.telegram:
            self.telegram.stop()
