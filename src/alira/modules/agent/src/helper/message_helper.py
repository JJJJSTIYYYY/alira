"""Text projections used for conversation compression."""

import json

from alira.modules.agent.src.shared.model.message import (
    AliraMessage,
    ReasoningContent,
    TextContent,
    ToolCall,
    ImageContent
)


def get_message_text(message: AliraMessage, include_uid: bool = True) -> str:
    """Render text, visible reasoning and tool calls, optional omitting multimodal data.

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
