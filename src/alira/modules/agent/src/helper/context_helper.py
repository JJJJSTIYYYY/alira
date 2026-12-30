"""Select and split conversation history without separating tool exchanges."""

from my_llm import Usage

from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraMessage,
    AliraToolMessage,
    AliraUserMessage,
    ToolCall,
)


def should_compress_context(
    usage: Usage | None,
    max_context_window: int | None,
    threshold: float = 0.8,
) -> bool:
    """Check the latest response's total token usage against its model window.

    Args:
        usage: Usage from the latest returned message. The caller supplies this
            value directly; older messages are not searched or accumulated.
        max_context_window: ModelProfile.max_context_window.default_value, or
            None when unknown. A nonpositive value also means unavailable.
        threshold: Fraction of the context window, in [0, 1], default 0.8.

    Returns:
        True only when usage.total / max_context_window strictly exceeds the
        threshold. Otherwise False, including when usage, its total, or a positive
        context window is unavailable. No total is inferred from input/output
        counters. The caller can still compress after an upstream context-overflow
        error when proactive compression is not triggered.

    This checks reported usage, not the size of a future request. Both the
    proactive and overflow paths can call divide_conversation_context
    to select history for compression, independently of this result. Exception
    handling, routing and retries belong to the caller.

    Raises:
        ValueError: threshold is outside [0, 1].
    """
    if not 0 <= threshold <= 1:
        raise ValueError("threshold must be in [0, 1]")
    if (
        usage is None
        or usage.total is None
        or max_context_window is None
        or max_context_window <= 0
    ):
        return False
    return usage.total / max_context_window > threshold


def divide_conversation_context(
    messages: list[AliraMessage],
    keep_tail_turns: int,
    keep_from_latest_input: bool = True,
) -> tuple[list[AliraMessage], list[AliraMessage]]:
    """Select a prefix for compression while preserving tool exchanges.

    Args:
        messages: Chronological history with correctly paired tool results.
        keep_tail_turns: Nonnegative initial exclusive split index, as in
            messages[:keep_tail_turns]. The value is used directly, without
            counting user turns from the end, and capped at len(messages).
        keep_from_latest_input: When True, check for user messages at or after
            the initial index. If none exist, move backward to the start of the
            nearest consecutive group of user messages, retaining the entire
            group. If no user input exists, leave the index unchanged. False
            skips this adjustment and uses the capped initial index directly.

    Returns:
        (messages_to_compress, retained_messages), sharing original message
        objects without modifying the history. The split advances as needed to
        keep tool calls and results together and ensure that the second list
        starts at a non-tool message. Tool pairing can move the final boundary
        past the selected user-input group. A zero index retains all messages.

    Both usage-triggered compression and upstream overflow recovery can use
    this interface. It does not trigger compression or enforce a token budget.

    Raises:
        ValueError: keep_tail_turns is negative.
    """
    if keep_tail_turns < 0:
        raise ValueError("keep_tail_turns must be nonnegative")
    boundary = min(keep_tail_turns, len(messages))
    if keep_from_latest_input and boundary > 0:
        if not any(
            isinstance(messages[index], AliraUserMessage)
            for index in range(boundary, len(messages))
        ):
            for index in range(boundary - 1, -1, -1):
                if isinstance(messages[index], AliraUserMessage):
                    boundary = index
                    while boundary > 0 and isinstance(
                        messages[boundary - 1], AliraUserMessage
                    ):
                        boundary -= 1
                    break

    if boundary == len(messages):
        return messages[:], []

    pending_calls: set[str | None] = set()
    for index, message in enumerate(messages):
        if index >= boundary:
            if not pending_calls and not isinstance(message, AliraToolMessage):
                break
            boundary = index + 1
        if isinstance(message, AliraAssistantMessage):
            for part in message.content:
                if isinstance(part, ToolCall):
                    pending_calls.add(part.call_id)
        elif isinstance(message, AliraToolMessage):
            pending_calls.discard(message.call_id)
    return messages[:boundary], messages[boundary:]


def cut_compressed_context(messages: list[AliraMessage]) -> list[AliraMessage]:
    """Project the last summary and its retained messages into model order.

    Legacy markers already precede their tail. A summary appended to a stored
    branch names the first retained message, which may precede older summaries.
    Never include those superseded markers or mutate the caller's history.
    """
    for index in range(len(messages) - 1, -1, -1):
        marker = messages[index]
        if marker.name != "__COMPRESSOR__":
            continue
        retained_uid = marker.extensions.get("retained_from_uid")
        if retained_uid and index:
            for start in range(index - 1, -1, -1):
                if messages[start].message_uid == retained_uid:
                    return [
                        marker,
                        *(m for m in messages[start:] if m.name != "__COMPRESSOR__"),
                    ]
        return messages[index:]
    return messages
