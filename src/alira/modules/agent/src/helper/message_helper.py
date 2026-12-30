"""Agent message text projections and context persistence helpers."""

import json

from alira.kernel.comlink import ReqRespDTO, bus, check_event
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_SAVE_MESSAGES,
    ContextSaveMessagesRequest,
)
from alira.modules.agent.src.shared.model.identity import ConversationIdentity
from alira.modules.agent.src.shared.model.message import (
    AliraMessage,
    ReasoningContent,
    TextContent,
    ToolCall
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


async def save_messages(
    messages: list[AliraMessage], identity: ConversationIdentity,
) -> None:
    """Publish a prepared message delta and require successful event handling.

    Args:
        messages: Ordered Alira messages with node/parent IDs already filled.
            Compressed messages use parent_id for the selected branch leaf.
            Their retained tail is identified separately by message UID. The list and messages are shared with
            request plugins, which may modify them before persistence.
        identity: Existing user and conversation receiving the delta.

    Returns:
        None after foreground processing completes with at least one executed
        handler and no event errors or cancellation. Response data is ignored.

    Raises:
        RuntimeError: Foreground execution failed, or no handler execution was
            recorded. Diagnostics describe execution, without assuming a specific
            module is registered or has persisted the messages.
        TimeoutError: Event admission or foreground processing exceeds five seconds.
        asyncio.CancelledError: The caller or admitted event is cancelled.

    Successful completion acknowledges event handling. Timeout or caller
    cancellation does not retract an admitted event or roll back existing writes.
    """
    event = await bus.post_and_wait(
        event_name=AGENT_CONTEXT_SAVE_MESSAGES,
        context=ReqRespDTO(request=ContextSaveMessagesRequest(
            user_uid=identity["id"], conversation_uid=identity["conversation_uid"],
            platform=identity["platform"], messages=messages,
        )),
        time_out=5,
    )
    event = check_event(event)
    if not event.seen:
        raise RuntimeError(
            f"No handler execution was recorded for message-save event {event.event_name}; "
            f"a matching subscription may be missing. seen={event.seen}, "
            f"error_stack={event.error_stack}, cancelled={event.cancelled}"
        )
