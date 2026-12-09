"""Own database event handlers and their store-thread lifecycle."""

import asyncio
from collections.abc import Awaitable, Callable

from alira.kernel.comlink import ApixEvent, as_event_handler, bus
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    AGENT_CONTEXT_SAVE_MESSAGES,
)
from alira.modules.agent.src.shared.model.message import AliraMessage
from alira.modules.database.src.manager import StoreManager
from alira.modules.database.src.shared.events import DATABASE_QUERY
from alira.modules.database.src.utils.errors import StoreCode, StoreError


class DatabaseHost:
    """Register foreground requests and close their store after handlers finish.

    Construction starts no resources and registers no handlers. The database
    module owns this host; callers exchange business data through bus events.
    An optional store supports independently configured storage instances.
    """

    def __init__(self, store: StoreManager | None = None):
        self._store = StoreManager() if store is None else store
        self._started = False
        self._handlers: list[str] = []
        self._active = 0
        self._idle = asyncio.Event()
        self._idle.set()

    @property
    def is_running(self) -> bool:
        """Whether requests are accepted and the owned store has finished startup."""
        return self._started and self._store.is_running

    async def start(self) -> None:
        """Start storage, then register agent context and general store requests.

        Call after module discovery and event-core startup. Repeated successful
        calls preserve registrations. Errors propagate; the module's shutdown
        hook must close any store and handlers acquired before a startup failure.
        """
        if self._started:
            return
        await self._store.start()
        self._subscribe(
            AGENT_CONTEXT_LOAD_MESSAGES, "agent", "context.load.messages",
            self.load_messages,
        )
        self._subscribe(
            AGENT_CONTEXT_SAVE_MESSAGES, "agent", "context.save.messages",
            self.save_messages,
        )
        self._subscribe(DATABASE_QUERY, "*", "store.query", self._store.query)
        self._started = True

    async def stop(self) -> None:
        """Unregister requests, wait for active handlers, then close storage.

        Captured handlers that enter after shutdown begins fail with
        STORE_UNAVAILABLE. Already active handlers finish before services close.
        Repeated calls are safe, including after partial startup. The module
        manager protects its shutdown hook from caller cancellation.
        """
        self._started = False
        for name in self._handlers:
            bus.unsubscribe(name)
        self._handlers.clear()
        await self._idle.wait()
        await self._store.stop()

    def _subscribe(
        self, event_name: str, source: str, name: str,
        method: Callable[..., Awaitable[object]],
    ) -> None:
        adapted = as_event_handler(method)

        async def handler(event: ApixEvent) -> None:
            if not self._started:
                raise StoreError(StoreCode.STORE_UNAVAILABLE)
            self._active += 1
            self._idle.clear()
            try:
                await adapted(event)
            finally:
                self._active -= 1
                if self._active == 0:
                    self._idle.set()

        bus.subscribe(
            event_name, module=source, name=name, exist_ok=False, background=False,
        )(handler)
        self._handlers.append(name)

    async def _execute(self, action: str, payload: dict):
        result = await self._store.query(action, payload)
        if result["code"] != StoreCode.SUCCESS:
            raise StoreError(StoreCode(result["code"]))
        return result["messages"]

    async def load_messages(
        self, user_uid: str, conversation_uid: str, platform: str,
        previous_response_id: str | None = None,
    ) -> list[AliraMessage]:
        """Load an agent history branch, including independently stored summaries.

        Args:
            user_uid: Owning user ID.
            conversation_uid: Conversation to read.
            platform: Agent identity field; storage is scoped by user/conversation.
            previous_response_id: Main-node branch selector. None selects the
                default latest branch; "-" reuses the cached branch when present.

        Returns:
            Alira messages in branch order, including summaries at their anchors.
            An empty history is valid. This loader does not modify its input
            parameters or stored records.

        Raises:
            StoreError: A nonzero store result; the event records the failure.
            asyncio.CancelledError: The admitted handler is cancelled. Waiting
                callers own deadlines; timeout does not retract admitted work.
        """
        result = await self._execute(
            "list_messages",
            {
                "user_uid": user_uid,
                "conversation_uid": conversation_uid,
                "current_node_id": previous_response_id,
            },
        )
        return result["messages"]

    async def save_messages(
        self, user_uid: str, conversation_uid: str, platform: str,
        messages: list[AliraMessage],
    ) -> int:
        """Persist a prepared message delta without modifying its messages.

        Args:
            user_uid: Owning user ID; it overrides message-level storage scope.
            conversation_uid: Owning conversation, which must already exist.
            platform: Agent identity field; not a separate storage partition.
            messages: Ordered Alira messages with prepared node/parent IDs.
                Messages named __COMPRESSOR__ go to compressed_context; their
                parent_id is the last ordinary node of the compressed prefix.
                Other messages go to messages and retain their main-tree parents.

        Returns:
            Number saved, including zero for an empty delta. Foreground completion
            confirms persistent writes and their cache updates have completed.

        Raises:
            StoreError: A nonzero store result. Earlier messages may already be
                committed: each message uses the store's own transaction. There
                is no retry or implicit transaction spanning the entire delta.
            asyncio.CancelledError: The admitted handler is cancelled; a write
                already executing on the store thread may still finish.
        """
        for message in messages:
            payload = {
                "user_uid": user_uid,
                "conversation_uid": conversation_uid,
                "message": message,
            }
            if message.name == "__COMPRESSOR__":
                await self._execute(
                    "create_compressed_context", {**payload, "last_node_id": message.parent_id},
                )
            else:
                await self._execute("append_message", payload)
        return len(messages)
