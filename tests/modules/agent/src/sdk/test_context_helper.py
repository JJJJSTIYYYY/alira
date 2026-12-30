"""Conversation selection uses reported usage and preserves tool exchanges."""

import pytest
from my_llm import ImageContent, ImageSource, ReasoningContent, TextContent, ToolCall, Usage

from alira.modules.agent.src.helper.context_helper import (
    cut_compressed_context,
    divide_conversation_context,
    should_compress_context,
)
from alira.modules.agent.src.helper.message_helper import get_message_text
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraToolMessage,
    AliraUserMessage,
)


def test_message_text_omits_images_and_opaque_feedback():
    image = ImageContent(ImageSource(type="base64", data="x" * 10000, media_type="image/png"))
    messages = [
        AliraUserMessage(content=[TextContent("上海🙂"), image]),
        AliraUserMessage(content=[image]),
        AliraAssistantMessage(content=[ReasoningContent(feedback_item={"opaque": "hidden"})]),
        AliraUserMessage(),
    ]
    assert [get_message_text(message) for message in messages] == ["上海🙂", "", "", ""]
    assert messages[0].content[1] is image


def test_message_text_retains_visible_reasoning_and_tool_arguments():
    message = AliraAssistantMessage(content=[
        TextContent("answer"),
        ReasoningContent("why", feedback_item={"opaque": "hidden"}),
        ToolCall("call-1", "weather", {"city": "上海"}),
    ])
    text = get_message_text(message)
    assert "answer" in text and "<reasoning>\nwhy\n</reasoning>" in text
    assert '<tool_call name="weather" id="call-1">' in text
    assert '"city": "上海"' in text and "hidden" not in text


@pytest.mark.parametrize("total,threshold,expected", [
    (0, 0.8, False), (79, 0.8, False), (80, 0.8, False),
    (81, 0.8, True), (120, 0.8, True), (71, 0.7, True),
])
def test_compression_checks_reported_total_against_the_threshold(total, threshold, expected):
    assert should_compress_context(Usage(total=total), 100, threshold) is expected


@pytest.mark.parametrize("usage,window", [
    (None, 100), (Usage(input=90, output=10), 100),
    (Usage(total=90), None), (Usage(total=90), 0), (Usage(total=90), -1),
])
def test_missing_compression_accounting_does_not_trigger_compression(usage, window):
    assert should_compress_context(usage, window) is False


@pytest.mark.parametrize("threshold", [-0.1, 1.1, float("nan")])
def test_compression_rejects_invalid_thresholds(threshold):
    with pytest.raises(ValueError, match="threshold"):
        should_compress_context(None, None, threshold)


def test_compression_uses_the_default_threshold():
    assert should_compress_context(Usage(total=80), 100) is False
    assert should_compress_context(Usage(total=81), 100) is True


@pytest.fixture
def tool_history():
    return [
        AliraUserMessage(content=[TextContent("question")]),
        AliraAssistantMessage(content=[ToolCall("a", "first"), ToolCall("b", "second")]),
        AliraToolMessage(call_id="b", content=[TextContent("second result")]),
        AliraToolMessage(call_id="a", content=[TextContent("first result")]),
        AliraAssistantMessage(content=[ToolCall("c", "third")]),
        AliraToolMessage(call_id="c", content=[TextContent("third result")]),
        AliraUserMessage(content=[TextContent("next question")]),
    ]


@pytest.mark.parametrize("index,expected_boundary", [
    (0, 0), (1, 1), (2, 4), (3, 4), (4, 4), (5, 6), (6, 6), (7, 7), (8, 7),
])
def test_divide_keeps_parallel_and_successive_tool_exchanges_together(
    tool_history, index, expected_boundary
):
    prefix, suffix = divide_conversation_context(
        tool_history, keep_tail_turns=index, keep_from_latest_input=False
    )
    assert prefix == tool_history[:expected_boundary]
    assert suffix == tool_history[expected_boundary:]
    assert all(actual is original for actual, original in zip(prefix + suffix, tool_history))
    assert not suffix or not isinstance(suffix[0], AliraToolMessage)


def test_divide_rejects_negative_indices():
    with pytest.raises(ValueError, match="keep_tail_turns"):
        divide_conversation_context([AliraUserMessage()], -1)


def test_divide_caps_the_index_for_empty_history():
    assert divide_conversation_context([], 1) == ([], [])


@pytest.mark.parametrize("keep_tail_turns,expected_boundary", [
    (0, 0), (1, 1), (2, 2), (3, 5), (6, 7), (8, 7), (10, 7), (12, 7),
])
def test_context_split_uses_the_initial_index_and_retains_user_input_when_needed(
    tool_history, keep_tail_turns, expected_boundary
):
    messages = [AliraCompressedMessage(), *tool_history, AliraAssistantMessage(), AliraAssistantMessage()]
    original = messages.copy()
    prefix, suffix = divide_conversation_context(messages, keep_tail_turns)
    assert prefix == messages[:expected_boundary]
    assert suffix == messages[expected_boundary:]
    assert prefix is not messages and suffix is not messages
    assert messages == original
    assert all(actual is source for actual, source in zip(prefix + suffix, original))


@pytest.mark.parametrize("index,expected_boundary", [(1, 1), (2, 2), (3, 2)])
def test_context_split_includes_the_boundary_in_its_user_search(index, expected_boundary):
    messages = [AliraUserMessage(), AliraAssistantMessage(), AliraUserMessage()]
    assert divide_conversation_context(messages, index) == (
        messages[:expected_boundary], messages[expected_boundary:]
    )


def test_context_split_retains_pending_tools_in_the_latest_turn():
    messages = [
        AliraUserMessage(), AliraAssistantMessage(), AliraUserMessage(),
        AliraAssistantMessage(content=[ToolCall("pending", "tool")]),
    ]
    assert divide_conversation_context(messages, 3) == (messages[:2], messages[2:])


def test_context_split_advances_for_tool_calls_after_adjusting_the_input_boundary():
    messages = [
        AliraUserMessage(), AliraAssistantMessage(), AliraUserMessage(),
        AliraAssistantMessage(content=[ToolCall("a", "tool")]), AliraAssistantMessage(),
        AliraUserMessage(), AliraToolMessage(call_id="a"), AliraAssistantMessage(),
    ]
    assert divide_conversation_context(messages, 6) == (messages[:7], messages[7:])


@pytest.mark.parametrize("messages", [[], [AliraAssistantMessage()]])
def test_context_split_keeps_the_index_when_no_user_input_exists(messages):
    assert divide_conversation_context(messages, 1) == (messages, [])


@pytest.mark.parametrize("index,expected_boundary", [(0, 0), (1, 1), (3, 3), (10, 4)])
def test_context_split_can_disable_user_input_adjustment(index, expected_boundary):
    messages = [AliraUserMessage(), AliraAssistantMessage(), AliraUserMessage(), AliraAssistantMessage()]
    assert divide_conversation_context(messages, index, keep_from_latest_input=False) == (
        messages[:expected_boundary], messages[expected_boundary:]
    )


@pytest.mark.parametrize("keep_from_latest_input,expected_boundary", [(False, 9), (True, 4)])
def test_context_split_retains_the_entire_latest_consecutive_input_group(
    keep_from_latest_input, expected_boundary
):
    messages = [
        AliraUserMessage(), AliraAssistantMessage(content=[ToolCall("a", "first")]),
        AliraToolMessage(call_id="a"), AliraAssistantMessage(),
        AliraUserMessage(), AliraUserMessage(), AliraUserMessage(),
        AliraAssistantMessage(content=[ToolCall("b", "second")]),
        AliraToolMessage(call_id="b"), AliraAssistantMessage(),
    ]
    prefix, suffix = divide_conversation_context(
        messages, 9, keep_from_latest_input=keep_from_latest_input
    )
    assert prefix == messages[:expected_boundary]
    assert suffix == messages[expected_boundary:]


@pytest.mark.parametrize("index", [3, 4, 10])
def test_context_split_can_retain_an_input_group_starting_at_the_first_message(index):
    messages = [AliraUserMessage(), AliraUserMessage(), AliraAssistantMessage(), AliraAssistantMessage()]
    assert divide_conversation_context(messages, index) == ([], messages)


def test_context_split_groups_compressed_messages_with_other_user_messages():
    messages = [
        AliraUserMessage(), AliraCompressedMessage(),
        AliraUserMessage(), AliraUserMessage(), AliraAssistantMessage(),
    ]
    assert divide_conversation_context(messages, 4) == ([], messages)


@pytest.mark.parametrize("index", [2, 3])
def test_context_split_treats_compressed_messages_as_user_input(index):
    messages = [AliraUserMessage(), AliraAssistantMessage(), AliraCompressedMessage(), AliraAssistantMessage()]
    assert divide_conversation_context(messages, index) == (messages[:2], messages[2:])


def test_context_split_preserves_tool_pairing_when_input_adjustment_is_disabled(tool_history):
    prefix, suffix = divide_conversation_context(
        tool_history, 2, keep_from_latest_input=False
    )
    assert prefix == tool_history[:4]
    assert suffix == tool_history[4:]


@pytest.mark.parametrize("keep_from_latest_input", [True, False])
def test_context_split_rejects_negative_indices(keep_from_latest_input):
    with pytest.raises(ValueError, match="keep_tail_turns"):
        divide_conversation_context([], -1, keep_from_latest_input)


def test_overflow_recovery_can_split_without_usage_or_window_configuration(tool_history):
    assert should_compress_context(None, None) is False
    prefix, suffix = divide_conversation_context(tool_history, 7)
    assert prefix == tool_history[:6]
    assert suffix == tool_history[6:]


@pytest.mark.parametrize("marker_indices,expected_start", [
    ((), 0), ((0,), 0), ((1,), 1), ((1, 3), 3),
])
def test_cut_context_retains_latest_named_marker(marker_indices, expected_start):
    messages = [AliraUserMessage(content=[TextContent(str(index))]) for index in range(4)]
    for index in marker_indices:
        messages[index] = AliraCompressedMessage(content=[TextContent("summary")])
    original = messages.copy()
    result = cut_compressed_context(messages)
    assert result == messages[expected_start:]
    assert messages == original
    assert (result is messages) == (not marker_indices)
    assert all(actual is source for actual, source in zip(result, messages[expected_start:]))


def test_cut_context_accepts_empty_history():
    assert cut_compressed_context([]) == []


def test_cut_context_recognizes_the_marker_name_on_a_regular_user_message():
    marker = AliraUserMessage(name="__COMPRESSOR__", content=[TextContent("summary")])
    assert cut_compressed_context([AliraUserMessage(), marker]) == [marker]


def test_latest_appended_summary_replays_only_ordinary_retained_rows():
    old, first, second = AliraUserMessage(), AliraUserMessage(), AliraAssistantMessage()
    prior = AliraCompressedMessage(extensions={"retained_from_uid": first.message_uid})
    latest = AliraCompressedMessage(extensions={"retained_from_uid": first.message_uid})
    final = AliraAssistantMessage()
    stored = [old, first, prior, second, latest, final]
    projected = cut_compressed_context(stored)
    assert projected == [latest, first, second, final]
    assert cut_compressed_context(projected) == projected
