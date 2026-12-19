"""Own database event handlers and their store-thread lifecycle."""

from alira.kernel.comlink import ApixEvent, bus, get_request, set_result
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    AGENT_CONTEXT_SAVE_MESSAGES,
    ContextLoadMessagesRequest,
    ContextLoadMessagesResponse,
    ContextSaveMessagesRequest,
    ContextSaveMessagesResponse,
)
from alira.modules.database.src.manager import StoreManager
from alira.modules.database.src.shared.events import (
    DATABASE_QUERY,
    DatabaseQueryRequest,
    DatabaseQueryResponse,
)
from alira.modules.database.src.utils.errors import StoreCode, StoreError


@bus.subscriber
class DatabaseHost:
    """Register foreground requests and close their store after handlers finish.

    Construction starts no resources and registers no handlers. The database
    module owns this host; callers exchange business data through bus events.
    An optional store supports independently configured storage instances.
    """

    def __init__(self, store: StoreManager | None = None):
        self._store = StoreManager() if store is None else store
        self._started = False

    @property
    def is_running(self) -> bool:
        """Whether storage startup has completed and the store is running."""
        return self._started and self._store.is_running

    async def start(self) -> None:
        """Start storage before DatabaseModule registers the declared handlers."""
        if self._started:
            return
        await self._store.start()
        self._started = True

    async def stop(self) -> None:
        """Close storage after DatabaseModule has drained declared handlers.

        The module awaits aunhandle before calling this method, so captured
        requests and cancellation cleanup finish while storage remains available.
        Safe after partial startup and on repeated calls.
        """
        self._started = False
        await self._store.stop()

    @bus.handles(AGENT_CONTEXT_LOAD_MESSAGES, module="agent", background=False)
    async def handle_load_messages(self, event: ApixEvent) -> None:
        """Load a conversation branch into ContextLoadMessagesResponse.

        The request supplies user_uid, conversation_uid and previous_response_id.
        None selects the latest branch; "-" reuses the cached branch when present.
        platform is an agent identity field, not a storage partition. Messages
        include summaries at their anchors; an empty history is valid.

        A nonzero store code raises StoreError. Errors and cancellation propagate
        through Apixis without assigning a successful response. Waiting callers'
        timeouts do not retract admitted work.
        """
        request: ContextLoadMessagesRequest = get_request(event)
        result = await self._execute(
            "context.list_messages",
            {
                "user_uid": request.user_uid,
                "conversation_uid": request.conversation_uid,
                "current_node_id": request.previous_response_id,
            },
        )
        set_result(event, ContextLoadMessagesResponse(result["messages"]))

    @bus.handles(AGENT_CONTEXT_SAVE_MESSAGES, module="agent", background=False)
    async def handle_save_messages(self, event: ApixEvent) -> None:
        """Persist the requested delta into ContextSaveMessagesResponse.

        User and conversation IDs come from the request. Messages must already
        carry node/parent IDs; they are borrowed without modification. Messages
        named __COMPRESSOR__ are stored separately, using parent_id as the last
        ordinary node of their compressed prefix. platform does not partition
        storage. An empty delta returns a saved count of zero.

        Each message commits independently. A nonzero store code raises StoreError;
        earlier writes remain committed. Cancellation propagates, and an executing
        store write may still finish. No successful response is assigned on error.
        """
        request: ContextSaveMessagesRequest = get_request(event)
        user_uid, conversation_uid = request.user_uid, request.conversation_uid
        messages = request.messages
        for message in messages:
            action = "context.append_message"
            payload = {
                "user_uid": user_uid,
                "conversation_uid": conversation_uid,
                "message": message,
            }
            if message.name == "__COMPRESSOR__":
                action = "context.create_compressed_context"
                payload["last_node_id"] = message.parent_id
            await self._execute(action, payload)
        set_result(event, ContextSaveMessagesResponse(len(messages)))

    @bus.handles(DATABASE_QUERY, module="*", background=False)
    async def handle_query(self, event: ApixEvent) -> None:
        """Execute a typed general query, preserving the store's result fields."""
        request: DatabaseQueryRequest = get_request(event)
        result = await self._store.query(request.action, request.payload)
        set_result(event, DatabaseQueryResponse(**result))

    async def _execute(self, action: str, payload: dict):
        """Execute a context operation, raising on failure and returning its data."""
        result = await self._store.query(action, payload)
        if result["code"] != StoreCode.SUCCESS:
            raise StoreError(StoreCode(result["code"]))
        return result["messages"]
