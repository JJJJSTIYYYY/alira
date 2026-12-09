from typing import ClassVar, Self

from alira.kernel.comlink import ReqRespDTO, as_event_handler, bus, get_result
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    AGENT_CONTEXT_SAVE_MESSAGES,
    AGENT_GENERATION_CREATE,
)
from alira.modules.agent.src.shared.model.controller import Config, LoopParameter
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import (
    ConversationIdentity,
    is_valid_conversation_identity,
    key,
)
from alira.modules.agent.src.shared.model.message import AliraMessage


class AgentHost:
    """Own generation requests; module startup and shutdown own registration."""

    _instance: ClassVar[Self | None] = None

    def __new__(cls) -> Self:
        """Return the process singleton, allocating it on the first call."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self.generation_cache: dict[str, Generation] = {}
        self._started = False
        self._initialized = True

    @classmethod
    def _new_for_tests(cls) -> Self:
        """Create an isolated manager without replacing the singleton."""
        instance = object.__new__(cls)
        instance.__init__()
        return instance

    def start(self) -> None:
        """Register the bound creation handler after module discovery/core startup.

        Repeated calls preserve the registration. This does not start the core
        or execute generations. Registration failures propagate to the caller.
        """
        if self._started:
            return
        bus.subscribe(
            AGENT_GENERATION_CREATE,
            module="*",
            name="generation.create",
            exist_ok=False,
        )(as_event_handler(self.create_generation))
        self._started = True

    def stop(self) -> None:
        """Remove this host's subscription; admitted handlers may still finish.

        Repeated calls are safe. The module owns waiting for any admitted work
        before closing its resources; unregistration does not cancel it.
        """
        if not self._started:
            return
        bus.unsubscribe("generation.create")
        self._started = False

    async def save_messages(
        self, messages: list[AliraMessage], identity: ConversationIdentity,
    ) -> int:
        """Save a prepared message delta through the database's context listener.

        Args:
            messages: Ordered Alira messages with node/parent IDs already filled.
                Compressed messages use parent_id for the last ordinary node of
                their compressed prefix. The list and messages are shared with
                request plugins, which may modify them before persistence.
            identity: Existing user and conversation receiving the delta.

        Returns:
            Number saved, including zero for an empty delta. Each message commits
            independently; a later failure does not undo earlier writes.

        Raises:
            RuntimeError: A listener failed or returned no valid save count.
            TimeoutError: Foreground persistence exceeds five seconds.
            asyncio.CancelledError: The caller or admitted event is cancelled.

        Waiting for completion acknowledges persistence. Timeout or caller
        cancellation does not retract an admitted event or roll back its writes.
        """
        event = await bus.post_and_wait(
            event_name=AGENT_CONTEXT_SAVE_MESSAGES,
            context=ReqRespDTO(request={
                "user_uid": identity["id"],
                "conversation_uid": identity["conversation_uid"],
                "platform": identity["platform"],
                "messages": messages,
            }),
            time_out=5,
        )
        saved = get_result(event)
        if not isinstance(saved, int):
            raise RuntimeError("Failed to save messages to context.")
        return saved

    async def create_generation(
        self,
        inputs: list[AliraMessage] | AliraMessage | None = None,
        previous_response_id: str | None = None,
        identity: ConversationIdentity | None = None,
        config: Config | None = None,
        unsuspend: bool = False,
    ) -> Generation:
        """Return a prepared generation context without starting execution.

        Args:
            inputs: Current input message(s), borrowed without modifying the list.
            previous_response_id: History branch selector sent to the context loader.
            identity: Conversation to load; None skips persisted history loading.
            config: Required for a new generation; unused when retrieving a
                suspended generation.
            unsuspend: Return the cached suspended generation if one exists,
                transitioning it to pending without starting execution.

        Returns:
            A new pending Generation with history, inputs, config and fresh
            runtime state, or the cached generation reset from suspended to
            pending when requested, retaining its context and runtime state.
            Valid conversations cache the new object by identity, replacing the
            previous cached reference without changing that object's status.
            Generations without a valid conversation identity are not cached.
            Identity, config and message objects are borrowed; message lists,
            context and runtime containers belong to the new generation.

        Raises:
            RuntimeError: Config is absent, or history loading fails/returns an
                invalid payload. Empty history is valid.
            TimeoutError: History loading exceeds five seconds.
            asyncio.CancelledError: The caller or admitted history event is cancelled.

        The history handler assigns ReqRespDTO.result to a message list before
        foreground completion. No history handler or an invalid result is an
        error. A generation.create request uses this method's keyword arguments
        as ReqRespDTO.request; success assigns the Generation to its result.
        This method makes no model calls and starts no loop or background task.
        """
        conversation_key = (
            key(identity)
            if identity is not None and is_valid_conversation_identity(identity)
            else None
        )
        if unsuspend and conversation_key is not None:
            existing_generation = self.generation_cache.get(conversation_key)
            if (
                existing_generation is not None
                and existing_generation.status == "suspended"
            ):
                existing_generation.transition_to("pending")
                return existing_generation

        if not config:
            raise RuntimeError("generation config can not be empty")

        messages: list[AliraMessage] = (
            list(inputs) if isinstance(inputs, list) else [inputs] if inputs else []
        )
        if conversation_key is not None:
            event = await bus.post_and_wait(
                event_name=AGENT_CONTEXT_LOAD_MESSAGES,
                context=ReqRespDTO(
                    request={
                        "user_uid": identity["id"],
                        "conversation_uid": identity["conversation_uid"],
                        "platform": identity["platform"],
                        "previous_response_id": previous_response_id,
                    }
                ),
                time_out=5,
            )
            history = get_result(event)
            if not isinstance(history, list):
                raise RuntimeError("Failed to load messages from context.")
            messages[:0] = history

        loop_parameter = LoopParameter(
            identity=identity,
            context={
                "goal": None,
                "role_definition": None,
                "sandbox": config["sandbox"],
                "todos": None,
                "skills": None,
                "messages": messages,
                "tool_calls": None,
            },
            config=config,
            runtime={
                "llm_calls": 0,
                "errors": [],
                "retries": 0,
            },
        )

        generation = Generation(identity=identity, loop_parameter=loop_parameter)
        if conversation_key is not None:
            self.generation_cache[conversation_key] = generation
        return generation
