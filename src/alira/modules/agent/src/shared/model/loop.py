"""Public inputs, event payloads and outcomes of one Agent loop run."""

from dataclasses import dataclass
from types import EllipsisType
from typing import Any, TypedDict

from my_llm import Omit, ReasoningEffort

from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraMessage,
    AliraMessageEvent,
)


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


@dataclass(frozen=True, slots=True)
class LoopStream:
    """One native model event in the generation's stream queue.

    The call number is one-based. A native finish ends one model response.
    A separate None sentinel ends the run, including failure and cancellation.
    """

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
    """The model call or output budget ended after completing the last tool batch.

    result retains the last response and paired tool results for explicit
    continuation with a new Generation. The original generation is aborted.
    """

    def __init__(self, result: LoopResult):
        self.result = result
        super().__init__(f"Agent budget exhausted after {result.llm_calls} model calls.")


__all__ = ["GenerationOptions", "LoopLimitError", "LoopResult", "LoopStream"]
