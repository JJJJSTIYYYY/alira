"""Public inputs, event payloads and outcomes of one Agent loop run."""

from dataclasses import dataclass, field
from types import EllipsisType
from typing import Any, TypedDict

from my_llm import Omit, ReasoningEffort

from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraMessage,
    AliraMessageEvent,
)
from alira.modules.agent.src.shared.model.tools import ToolExecution


class GenerationOptions(TypedDict, total=False):
    """Per-request AliraBot options; omitted keys retain the bot's defaults.

    Used for regular generation and compression. Provider/model selection,
    role and tool permissions remain owned by the configured AliraBot.
    Server-side response IDs are excluded because the loop sends full history.
    """

    api_key: str | Omit | None
    max_tokens: int | Omit | None | EllipsisType
    reasoning: bool | None
    reasoning_effort: ReasoningEffort
    extra_headers: dict[str, str | Omit] | Omit | None
    extra_body: dict[str, Any] | Omit | None


@dataclass(slots=True)
class LoopPrepare:
    """Mutable preparation request, processed once before model generation.

    Foreground handlers may replace/extend messages and system_prompt and add
    generation parameters. Lists/dicts initially belong to this request;
    message objects are borrowed and must not be modified. History loading,
    dynamic prompts, skills and workspace preparation belong to subscribers.
    generation identifies the run and must not be replaced.
    """

    generation: Generation
    messages: list[AliraMessage]
    system_prompt: list[AliraMessage] = field(default_factory=list)
    parameters: GenerationOptions = field(default_factory=dict)


@dataclass(slots=True)
class LoopTools:
    """Execute a batch by assigning execution.result in a foreground handler.

    Results must contain exactly one AliraToolMessage for each requested call,
    ordered like execution.tool_calls. The handler owns tool validation,
    authorization, execution, timeouts and cancellation of its own tasks.
    An untouched ModuleNotLoaded marker means no executor accepted the batch.
    """

    generation: Generation
    execution: ToolExecution


@dataclass(frozen=True, slots=True)
class LoopPersist:
    """Persistence extension point for newly generated messages.

    messages is the new delta. context is supplied only for compression and is
    the replacement model history, including retained messages following the
    marker. Otherwise context is None and the delta follows existing history.
    Tuples borrow message objects; consumers must not mutate them. A storage
    subscriber must preserve this context order when saving a compressed prefix,
    rather than appending the marker after its retained messages.

    Foreground completion acknowledges only registered handlers; with no
    handler the loop remains in memory. User input/history persistence belongs
    to the caller or the preparation handler. There is no automatic transaction,
    rollback, retry or durability guarantee supplied by this payload.
    """

    generation: Generation
    messages: tuple[AliraMessage, ...]
    context: tuple[AliraMessage, ...] | None = None


@dataclass(frozen=True, slots=True)
class LoopStream:
    """Read-only native model event, with a one-based model call number.

    Finish indicates one model response, not loop completion or persistence.
    Foreground subscribers finish before the model iterator advances, providing
    backpressure. Native event fields and content must not be modified.
    """

    generation: Generation
    llm_call: int
    event: AliraMessageEvent


@dataclass(frozen=True, slots=True)
class LoopResult:
    """Completed run's final response, active history and model call count.

    messages excludes fixed system/role prompts and includes generated tool
    results and compression markers. Compression calls do not count as llm_calls.
    Message objects are shared with persistence events. Treat them as read-only.
    """

    generation: Generation
    response: AliraAssistantMessage
    messages: tuple[AliraMessage, ...]
    llm_calls: int


class LoopLimitError(RuntimeError):
    """The model call budget ended after completing the last tool batch.

    result retains the last response and paired tool results for explicit
    continuation with a new Generation. The original generation is aborted.
    """

    def __init__(self, result: LoopResult):
        self.result = result
        super().__init__(f"Agent loop exceeded {result.llm_calls} model calls.")


__all__ = [
    "GenerationOptions",
    "LoopLimitError",
    "LoopPersist",
    "LoopPrepare",
    "LoopResult",
    "LoopStream",
    "LoopTools",
]
