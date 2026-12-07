"""Agent loop configuration shared with modules integrating the agent runtime."""

from typing import Literal, NotRequired, TypedDict

from alira.modules.agent.src.shared.model.identity import ConversationIdentity
from alira.modules.agent.src.shared.model.message import AliraMessage, ToolCall


class Todo(TypedDict):
    content: str
    status: Literal["pending", "in_progress", "completed"]


class RoleDefinition(TypedDict):
    name: str
    definition: str
    tag: NotRequired[str | None]


class Context(TypedDict):
    """
    Context for the Alira agent.
    """

    goal: str | None
    role_definition: RoleDefinition | None
    sandbox: str | None
    todos: list[Todo] | None
    skills: list | None
    messages: list[AliraMessage] | None
    tool_calls: list[ToolCall] | None


class Config(TypedDict):
    """
    Configuration for the Alira agent loop.
    """

    models_provider: str
    model_name: str
    api_key: str

    sandbox: str | None

    enable_think: bool

    compress_trigger: float  # 0 ~ 1.0, If zero, not compress or truncate.
    compress_rate: float  # 0 ~ 1.0, If zero, not compress or truncate.

    max_llm_calls: int  # Maximum number of LLM calls allowed in a single loop.
    max_llm_retries: int  # Maximum number of retries for LLM calls in a single loop.
    max_output_tokens: int  # Maximum number of output tokens allowed in a single loop.


class Runtime(TypedDict):
    """
    Runtime information for the Alira agent loop.
    """

    llm_calls: int
    errors: list[Exception]
    retries: int


class LoopParameter(TypedDict):
    """
    Configuration for the Alira agent loop.
    """

    identity: ConversationIdentity | None
    context: Context
    config: Config
    runtime: Runtime
