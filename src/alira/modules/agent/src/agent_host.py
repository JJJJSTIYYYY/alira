from typing import ClassVar, Self

from alira.kernel.comlink import ApixEvent, bus, get_request, set_result
from alira.modules.agent.src.manager.generation_manager import GenerationManager
from alira.modules.agent.src.shared.events import (
    AGENT_GENERATION_CREATE,
    GenerationCreateRequest,
    GenerationCreateResponse,
)


@bus.subscriber
class AgentHost:
    """Listen for generation requests and delegate creation to GenerationManager.

    AgentModule registers declared handlers after start and awaits aunhandle
    before stop, including captured requests and their history loads. Construction
    needs no event core. The host does not execute or close generations.
    """

    _instance: ClassVar[Self | None] = None

    def __new__(cls) -> Self:
        """Return the process-wide host without replacing its generation manager."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        if getattr(self, "_initialized", False):
            return
        self._generation_manager = GenerationManager()
        self._started = False
        self._initialized = True

    @classmethod
    def _new_for_tests(cls) -> Self:
        """Create isolated state without replacing the production singleton."""
        instance = object.__new__(cls)
        instance.__init__()
        return instance

    @property
    def is_running(self) -> bool:
        """Whether the host has started; AgentModule owns subscription readiness."""
        return self._started

    async def start(self) -> None:
        """Mark the host started before AgentModule registers its handlers."""
        self._started = True

    async def stop(self) -> None:
        """Mark the host stopped after AgentModule has drained its handlers."""
        self._started = False

    @bus.handles(AGENT_GENERATION_CREATE, module="*", background=False)
    async def handle_generation_create(self, event: ApixEvent) -> None:
        """Read the current typed request and assign the prepared generation response.

        Module shutdown waits for this handler, including history loading and
        cancellation cleanup, before stopping the host or its dependencies.
        """
        request: GenerationCreateRequest = get_request(event)
        generation = await self._generation_manager.create_generation(
            inputs=request.inputs, previous_response_id=request.previous_response_id,
            identity=request.identity, config=request.config, unsuspend=request.unsuspend,
        )
        set_result(event, GenerationCreateResponse(generation))
