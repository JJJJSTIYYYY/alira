"""Prepare generation contexts and own their conversation cache."""

from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    ContextLoadMessagesRequest,
    ContextLoadMessagesResponse,
)
from alira.modules.agent.src.shared.model.controller import Config, LoopParameter
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import (
    ConversationIdentity,
    is_valid_conversation_identity,
    key,
)
from alira.modules.agent.src.shared.model.message import AliraMessage


class GenerationManager:
    """Own pending context creation, history loading and suspended-context reuse.

    Each manager owns its conversation cache. Construction starts no resources
    and needs no event core; history requests require the module bus at use time.
    Generation execution and persistence remain owned by their callers.
    """

    def __init__(self) -> None:
        self.generation_cache: dict[str, Generation] = {}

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

        The history handler assigns ContextLoadMessagesResponse before foreground
        completion; a missing response is an error.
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
        input_count = len(messages)
        if conversation_key is not None:
            event = await bus.post_and_wait(
                event_name=AGENT_CONTEXT_LOAD_MESSAGES,
                context=ReqRespDTO(
                    request=ContextLoadMessagesRequest(
                        user_uid=identity["id"], conversation_uid=identity["conversation_uid"],
                        platform=identity["platform"], previous_response_id=previous_response_id,
                    )
                ),
                time_out=5,
            )
            response: ContextLoadMessagesResponse = get_result(event)
            if response is None:
                raise RuntimeError("Failed to load messages from context.")
            messages[:0] = response.messages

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

        generation = Generation(
            identity=identity, loop_parameter=loop_parameter, input_count=input_count,
        )
        if conversation_key is not None:
            self.generation_cache[conversation_key] = generation
        return generation
