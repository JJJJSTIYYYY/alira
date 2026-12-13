"""Public Agent event names and typed payloads.

Creation and context requests use ReqRespDTO and the request/response pairs
below. Other names reserve inactive lifecycle/loop integration points; they
have no active publication contract.
"""

from dataclasses import dataclass

from alira.kernel.comlink import Request, Response
from alira.modules.agent.src.shared.model.controller import Config
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import ConversationIdentity
from alira.modules.agent.src.shared.model.message import AliraMessage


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
AGENT_LOOP_PERSIST = "loop.persist"
AGENT_LOOP_STREAM = "loop.stream"
