"""Select and split conversation history without separating tool exchanges."""

from alira.modules.agent.src.core.helper.message_helper import compute_messages_length
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraMessage,
    AliraToolMessage,
    ToolCall,
)


def divide_conversation_context_by_ratio(
    messages: list[AliraMessage], ratio: float
) -> tuple[list[AliraMessage], list[AliraMessage]]:
    """Split at a text-length ratio, advancing to a safe tool boundary.

    ratio is the fraction assigned to the first list, in [0, 1]. First locate
    the whole-message boundary with get_message_index_by_ratio, then adjust it
    with divide_conversation_context. Tool pairing can enlarge the first list.
    Inputs must contain complete tool exchanges. The original messages are shared
    by the returned lists; neither the input list nor its messages are modified.
    """
    return divide_conversation_context(
        messages, get_message_index_by_ratio(messages, ratio)
    )


def divide_conversation_context(
    messages: list[AliraMessage], devide_idx: int
) -> tuple[list[AliraMessage], list[AliraMessage]]:
    """Split before devide_idx, keeping tool calls and results together.

    devide_idx is an exclusive prefix boundary in [0, len(messages)], as in
    messages[:devide_idx]. Track call IDs through the prefix and advance until
    their results have been included. Also include following consecutive tool
    messages so the second list starts at a non-tool message.

    The input must contain complete, correctly paired tool exchanges. Both
    returned lists retain the original message objects without modifying them.
    An out-of-range index raises ValueError.
    """
    if not 0 <= devide_idx <= len(messages):
        raise ValueError("devide_idx must be in [0, len(messages)]")
    boundary = devide_idx
    pending_calls: set[str | None] = set()
    for index, message in enumerate(messages):
        if index >= boundary:
            if not pending_calls and not isinstance(message, AliraToolMessage):
                break
            boundary = index + 1
        if isinstance(message, AliraAssistantMessage):
            pending_calls.update(
                part.call_id for part in message.content if isinstance(part, ToolCall)
            )
        elif isinstance(message, AliraToolMessage):
            pending_calls.discard(message.call_id)
    return messages[:boundary], messages[boundary:]


def cut_compressed_context(messages: list[AliraMessage]) -> list[AliraMessage]:
    """Return history from the latest __COMPRESSOR__ message, including it.

    Without a marker, return a new list containing all messages. Marker detection
    uses the message name. Message objects are shared and are never modified.
    """
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].name == "__COMPRESSOR__":
            return messages[index:]
    return messages[:]


def get_message_index_by_ratio(messages: list[AliraMessage], ratio: float) -> int:
    """Return an exclusive prefix boundary reaching ratio of the text length.

    ratio must be in [0, 1]. Lengths come from compute_messages_length. The
    boundary is rounded forward to the end of the message reaching the target;
    it may separate tool calls from results. Use divide_conversation_context to
    make it safe. Ratios 0 and 1 select boundaries 0 and len(messages), including
    zero-length trailing messages for ratio 1. With no text, other ratios return
    0. Invalid ratios raise ValueError. This function never trims old summaries.
    """
    if not 0 <= ratio <= 1:
        raise ValueError("ratio must be in [0, 1]")
    if ratio == 0:
        return 0
    if ratio == 1:
        return len(messages)
    lengths = compute_messages_length(messages)
    target = sum(lengths) * ratio
    boundary = covered = 0
    while covered < target:
        covered += lengths[boundary]
        boundary += 1
    return boundary
