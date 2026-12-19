"""Agent message contracts shared with tool and persistence modules."""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from typing import Any, Literal, Self, TypeAlias
from uuid import uuid4

from my_llm import (
    AssistantMessage,
    InstructionMessage,
    ItemIdentity,
    Message,
    MessageEvent,
    MessageStream,
    ToolMessage,
    UserMessage,
    ImageContent,
    MessageContent,
    ReasoningContent,
    TextContent,
    ToolCall,
    ToolResult,
    Usage,
)
from my_llm.middleware.models import messages_from_wire
from pydantic import BaseModel, Field


@dataclass(kw_only=True)
class AliraMessageExtension:
    """Application fields shared by the native middleware message subclasses."""

    # Concrete message dataclasses allocate these slots alongside native fields.
    __slots__ = ()

    message_uid: str = field(default_factory=lambda: uuid4().hex)
    user_uid: str = ""
    conversation_uid: str = ""
    generation_id: str = ""
    node_id: str = ""
    parent_id: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    extensions: dict[str, Any] = field(default_factory=dict)

    def to_record(self) -> dict[str, Any]:
        """Project persistent fields, serializing Usage and omitting request provenance.

        Protocol and item identity are retained for native history replay. Origin
        only locates values for diagnostics and is regenerated when history is read.
        """
        return {
            "role": self.role,
            "content": [part.to_wire() for part in self.content],
            "name": self.name,
            "protocol": self.protocol,
            "item": self.item.to_wire() if self.item is not None else None,
            "usage": self.usage.to_record() if self.usage is not None else None,
            "call_id": self.call_id if isinstance(self, ToolMessage) else None,
            **{f.name: getattr(self, f.name) for f in fields(AliraMessageExtension)},
        }

    @classmethod
    def from_record(cls, record: dict[str, Any]) -> Self:
        """Restore typed content and Usage with fresh middleware source provenance."""
        (message,) = messages_from_wire([message_wire_from_record(record)])
        message.item = (
            ItemIdentity(**record["item"]) if record.get("item") is not None else None
        )
        return cls.from_middleware(
            message,
            **{
                f.name: record[f.name]
                for f in fields(AliraMessageExtension)
                if f.name in record
            },
        )

    @classmethod
    def from_middleware(cls, message: Message, **application_fields: Any) -> Self:
        """Restore the matching Alira type while borrowing native content."""
        message_class = _MESSAGE_CLASSES_BY_ROLE.get(message.role)
        if message_class is None:
            raise ValueError(f"unsupported message role: {message.role!r}")
        if cls is not AliraMessageExtension:
            if not issubclass(cls, message_class):
                raise ValueError(
                    f"{cls.__name__} does not support role {message.role!r}"
                )
            message_class = cls
        if message_class is AliraUserMessage and message.name == "__COMPRESSOR__":
            message_class = AliraCompressedMessage
        native_type = ToolMessage if isinstance(message, ToolMessage) else Message
        return message_class(
            **{f.name: getattr(message, f.name) for f in fields(native_type)},
            **application_fields,
        )

    @property
    def uploaded_files(self) -> list[str]:
        value = self.extensions.get("uploaded_files")
        return value if isinstance(value, list) else []

    @uploaded_files.setter
    def uploaded_files(self, value: list[str]) -> None:
        self.extensions["uploaded_files"] = value

    @property
    def active_file(self) -> str | None:
        value = self.extensions.get("active_file")
        return value if isinstance(value, str) else None

    @active_file.setter
    def active_file(self, value: str | None) -> None:
        if value is None:
            self.extensions.pop("active_file", None)
        else:
            self.extensions["active_file"] = value

    @property
    def referenced_message(self) -> dict[str, Any] | None:
        value = self.extensions.get("referenced_message")
        return value if isinstance(value, dict) else None

    @referenced_message.setter
    def referenced_message(self, value: dict[str, Any] | None) -> None:
        if value is None:
            self.extensions.pop("referenced_message", None)
        else:
            self.extensions["referenced_message"] = value


@dataclass(slots=True)
class AliraSystemMessage(InstructionMessage, AliraMessageExtension):
    """Runtime-only system instruction with application fields."""

    role: Literal["system"] = "system"

    def to_record(self) -> dict[str, Any]:
        raise ValueError("system messages are runtime-only and cannot be persisted")


@dataclass(slots=True)
class AliraUserMessage(UserMessage, AliraMessageExtension):
    """User message bound to an Alira DB record."""

    role: Literal["user"] = "user"


@dataclass(slots=True)
class AliraCompressedMessage(AliraUserMessage):
    """Compressed context carried as a user message named ``__COMPRESSOR__``.

    Inherits user-message content and application fields. Middleware and record
    restoration recognize this variant by its user role and __COMPRESSOR__ name.
    """

    name: Literal["__COMPRESSOR__"] = "__COMPRESSOR__"


@dataclass(slots=True)
class AliraAssistantMessage(AssistantMessage, AliraMessageExtension):
    """Assistant message bound to an Alira DB record."""

    role: Literal["assistant"] = "assistant"


@dataclass(slots=True)
class AliraToolMessage(ToolMessage, AliraMessageExtension):
    """Tool message bound to an Alira DB record."""

    role: Literal["tool"] = "tool"


AliraMessage: TypeAlias = (
    AliraSystemMessage | AliraUserMessage | AliraAssistantMessage | AliraToolMessage
)
AliraMessageStream: TypeAlias = MessageStream
AliraMessageEvent: TypeAlias = MessageEvent

_MESSAGE_CLASSES_BY_ROLE = {
    "system": AliraSystemMessage,
    "user": AliraUserMessage,
    "assistant": AliraAssistantMessage,
    "tool": AliraToolMessage,
}


def message_wire_from_record(record: dict[str, Any]) -> dict[str, Any]:
    """Project a flat record to middleware wire fields without copying content."""
    role = record["role"]
    if role == "system":
        raise ValueError("system messages are runtime-only and cannot be persisted")
    if role not in _MESSAGE_CLASSES_BY_ROLE:
        raise ValueError(f"unsupported message role: {role!r}")
    call_id = record.get("call_id")
    if (role == "tool") != (call_id is not None):
        raise ValueError("the tool role requires call_id and vice versa")
    item = record.get("item")
    if item is not None and (
        not isinstance(item, dict) or not item.keys() <= {"id", "status"}
    ):
        raise ValueError("message item must contain only id and status")
    wire = {
        key: record[key]
        for key in ("role", "content", "name", "protocol", "item", "usage")
        if record.get(key) is not None
    }
    if role == "tool":
        if not isinstance(call_id, str) or not call_id:
            raise ValueError("the tool role requires a nonempty call_id")
        wire["content"] = [
            {
                "type": "tool_result",
                "tool_use_id": call_id,
                "content": record["content"],
                "name": record.get("name"),
            }
        ]
    return wire


class CompressedContext(BaseModel):
    user_intent: str | None = Field(
        default=None,
        description="The user's current intent, goals, and expected outcomes.",
    )

    user_requirements: list[str] = Field(
        default_factory=list,
        description="Relevant explicit user requirements, constraints, and preferences.",
    )

    decisions: list[str] = Field(
        default_factory=list,
        description="Established decisions and their rationale.",
    )

    unresolved: list[str] = Field(
        default_factory=list,
        description="Unresolved questions, pending tasks, and unverified issues.",
    )

    context: str = Field(
        default="",
        description=(
            "Additional context necessary for subsequent reasoning or conversation. "
            "Organize information freely using any appropriate format. "
            "Preserve important details and semantic relationships. "
            "Retain precision-sensitive information verbatim when necessary."
        ),
    )

    def to_message(self) -> AliraCompressedMessage:
        """Return a compressed user message with tagged, readable context.

        Nonempty fields appear in named sections inside ``<compressed_context>``.
        Requirements, decisions and unresolved items use bullet lists; intent
        and context retain their original text. Empty fields are omitted.
        The message uses the default ``__COMPRESSOR__`` name and newly
        initialized application fields.
        """
        sections: list[str] = []
        if self.user_intent:
            sections.append(f"<user_intent>\n{self.user_intent}\n</user_intent>")
        for tag, items in (
            ("user_requirements", self.user_requirements),
            ("decisions", self.decisions),
            ("unresolved", self.unresolved),
        ):
            if items:
                text = "\n".join(f"- {item}" for item in items)
                sections.append(f"<{tag}>\n{text}\n</{tag}>")
        if self.context:
            sections.append(f"<context>\n{self.context}\n</context>")
        text = "\n\n".join(sections)
        return AliraCompressedMessage(
            content=[TextContent(f"<compressed_context>\n{text}\n</compressed_context>")]
        )


@dataclass(slots=True)
class DecisionChoice:
    """An allowed decision value and the description used to evaluate it."""

    decision: str
    description: str


@dataclass(slots=True)
class Decision:
    """A decision whose output schema presents the rationale before the choice.

    Keep rationale first so models without native reasoning are prompted to
    explain the evidence before committing to a decision.
    """

    rationale: str
    decision: str


__all__ = [
    "AliraMessageStream",
    "AliraMessageEvent",
    "AliraMessage",
    "AliraAssistantMessage",
    "AliraCompressedMessage",
    "AliraMessageExtension",
    "AliraSystemMessage",
    "AliraToolMessage",
    "AliraUserMessage",
    "CompressedContext",
    "Decision",
    "DecisionChoice",
    "message_wire_from_record",
    "ImageContent",
    "MessageContent",
    "ReasoningContent",
    "TextContent",
    "ToolCall",
    "ToolResult",
    "Usage",
]
