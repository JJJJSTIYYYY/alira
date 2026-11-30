"""Text projections used for conversation sizing and compression."""

import json

from alira.modules.agent.src.shared.model.message import (
    AliraMessage,
    ReasoningContent,
    TextContent,
    ToolCall,
)


def get_message_text(message: AliraMessage) -> str:
    """Render text, visible reasoning and tool calls, omitting multimodal data.

    Reasoning and tool calls use readable tags. Opaque reasoning feedback is
    omitted. Message role/name and application fields are outside this projection.
    The message and its content are not modified.
    """
    parts: list[str] = []
    for part in message.content:
        if isinstance(part, TextContent):
            parts.append(part.text)
        elif isinstance(part, ReasoningContent):
            if part.reasoning:
                parts.append(f"<reasoning>\n{part.reasoning}\n</reasoning>")
        elif isinstance(part, ToolCall):
            arguments = json.dumps(part.arguments, ensure_ascii=False)
            parts.append(
                f'<tool_call name="{part.name}" id="{part.call_id}">\n'
                f"{arguments}\n</tool_call>"
            )
    return "\n".join(parts)


def compute_messages_length(messages: list[AliraMessage]) -> list[int]:
    """Return each message's rendered text length, in the original order.

    Lengths count Unicode characters, including the projection's reasoning/tool
    tags and separators. Images and opaque feedback contribute no characters.
    Empty or image-only messages have length zero; an empty input returns [].
    """
    return [len(get_message_text(message)) for message in messages]
