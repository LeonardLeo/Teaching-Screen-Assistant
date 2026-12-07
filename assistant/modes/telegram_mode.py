from __future__ import annotations

from assistant.db.store import Store
from assistant.queue import ActionQueue
from assistant.telegram.inbound import TelegramInbound


class TelegramMode:
    def __init__(
        self,
        queue: ActionQueue,
        store: Store,
        *,
        bot_token: str,
        chat_id: str,
    ) -> None:
        # Read offset once on the constructing (dispatcher/main) thread.
        initial_offset = store.get_telegram_offset()
        self.inbound = TelegramInbound(
            queue=queue,
            bot_token=bot_token,
            chat_id=chat_id,
            initial_offset=initial_offset,
        )

    def start(self) -> None:
        self.inbound.start()

    def stop(self) -> None:
        self.inbound.stop()
