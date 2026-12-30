"""Public Agent request and response contracts carried by ReqRespDTO."""

from dataclasses import dataclass, field

from alira.kernel.comlink import Request, Response

from .model.controller import Config
from .model.generation import Generation
from .model.identity import ConversationIdentity
from .model.loop import GenerationOptions, LoopResult
from .model.message import AliraMessage, AliraToolMessage, ToolCall
from .model.tools import FunctionTool


@dataclass(slots=True)
class GenerationCreateRequest(Request):
    """Prepare a generation; config is required unless resuming a cached one."""

    inputs: list[AliraMessage] | AliraMessage | None = None
    previous_response_id: str | None = None
    identity: ConversationIdentity | None = None
    config: Config | None = None
    unsuspend: bool = False


@dataclass(slots=True)
class GenerationCreateResponse(Response):
    """Prepared pending generation, without starting execution."""

    generation: Generation


@dataclass(slots=True)
class GenerationRunRequest(Request):
    """Run a pending generation using only the supplied function schemas."""

    generation: Generation
    stream: bool = True
    system_prompt: list[AliraMessage] = field(default_factory=list)
    parameters: GenerationOptions = field(default_factory=dict)
    tools: list[FunctionTool] = field(default_factory=list)


@dataclass(slots=True)
class GenerationRunResponse(Response):
    """Final model reply, active context and number of regular model calls."""

    result: LoopResult


@dataclass(slots=True)
class LoopPrepareRequest(Request):
    """Extend the model context once, after history loading and before inference.

    Foreground subscribers may edit or replace the request, including runtime
    prompts, tool declarations and model options. Message objects are borrowed.
    History edits are model-only. Keep the generation and its identity intact.
    """

    generation: Generation
    messages: list[AliraMessage]
    system_prompt: list[AliraMessage]
    parameters: GenerationOptions
    tools: list[FunctionTool]


@dataclass(slots=True)
class LoopToolsRequest(Request):
    """Execute one model batch. The executor owns authorization and timeouts."""

    generation: Generation
    tool_calls: list[ToolCall]


@dataclass(slots=True)
class LoopToolsResponse(Response):
    """One tool message for each requested call, in the original order."""

    messages: list[AliraToolMessage]


@dataclass(slots=True)
class ContextLoadMessagesRequest(Request):
    """Select an existing user's conversation and optional history branch."""

    user_uid: str
    conversation_uid: str
    platform: str
    previous_response_id: str | None = None


@dataclass(slots=True)
class ContextLoadMessagesResponse(Response):
    """Branch-ordered history including anchored summaries; may be empty."""

    messages: list[AliraMessage]


@dataclass(slots=True)
class ContextSaveMessagesRequest(Request):
    """Prepared message delta, shared with plugins before persistence."""

    user_uid: str
    conversation_uid: str
    platform: str
    messages: list[AliraMessage]


@dataclass(slots=True)
class ContextSaveMessagesResponse(Response):
    """Number saved; each message commits independently, without batch rollback."""

    saved: int


AGENT_GENERATION_CREATE = "generation.create"
AGENT_GENERATION_RUN = "generation.run"
AGENT_GENERATION_SUSPEND = "generation.suspend"
AGENT_GENERATION_ABORT = "generation.abort"
AGENT_GENERATION_FINISH = "generation.finish"

AGENT_CONTEXT_LOAD_MESSAGES = "context.load.messages"
AGENT_CONTEXT_SAVE_MESSAGES = "context.save.messages"

AGENT_LOOP_PREPARE = "loop.prepare"
AGENT_LOOP_TOOLS = "loop.tools"
