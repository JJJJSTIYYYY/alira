"""Conversation selection preserves text ratios and complete tool exchanges."""

import pytest
from my_llm import ImageContent, ImageSource, ReasoningContent, TextContent, ToolCall

from alira.modules.agent.src.core.helper.context_helper import (
    cut_compressed_context,
    divide_conversation_context,
    divide_conversation_context_by_ratio,
    get_message_index_by_ratio,
)
from alira.modules.agent.src.core.helper.message_helper import (
    compute_messages_length,
    get_message_text,
)
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraToolMessage,
    AliraUserMessage,
)


def test_message_lengths_ignore_multimodal_payloads_and_opaque_feedback():
    image = ImageContent(ImageSource(type="base64", data="x" * 10000, media_type="image/png"))
    messages = [
        AliraUserMessage(content=[TextContent("上海🙂"), image]),
        AliraUserMessage(content=[image]),
        AliraAssistantMessage(content=[ReasoningContent(feedback_item={"opaque": "hidden"})]),
        AliraUserMessage(),
    ]
    assert compute_messages_length(messages) == [3, 0, 0, 0]
    assert messages[0].content[1] is image
    assert compute_messages_length([]) == []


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


@pytest.mark.parametrize("ratio,expected", [
    (0, 0), (0.2, 1), (0.21, 2), (0.5, 2), (0.51, 3), (1, 3),
])
def test_ratio_index_is_an_exclusive_whole_message_boundary(ratio, expected):
    messages = [AliraUserMessage(content=[TextContent("x" * length)]) for length in (4, 6, 10)]
    assert get_message_index_by_ratio(messages, ratio) == expected


@pytest.mark.parametrize("ratio,expected", [(0, 0), (0.5, 0), (1, 2)])
def test_zero_length_messages_and_ratio_endpoints(ratio, expected):
    messages = [AliraUserMessage(), AliraUserMessage()]
    assert get_message_index_by_ratio(messages, ratio) == expected
    assert get_message_index_by_ratio([], ratio) == 0


@pytest.mark.parametrize("ratio", [-0.1, 1.1, float("nan")])
def test_ratio_index_rejects_out_of_range_ratios(ratio):
    with pytest.raises(ValueError, match="ratio"):
        get_message_index_by_ratio([], ratio)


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
    (0, 0), (1, 1), (2, 4), (3, 4), (4, 4), (5, 6), (6, 6), (7, 7),
])
def test_divide_keeps_parallel_and_successive_tool_exchanges_together(
    tool_history, index, expected_boundary
):
    prefix, suffix = divide_conversation_context(tool_history, devide_idx=index)
    assert prefix == tool_history[:expected_boundary]
    assert suffix == tool_history[expected_boundary:]
    assert all(actual is original for actual, original in zip(prefix + suffix, tool_history))
    assert not suffix or not isinstance(suffix[0], AliraToolMessage)


@pytest.mark.parametrize("index", [-1, 2])
def test_divide_rejects_out_of_range_indices(index):
    with pytest.raises(ValueError, match="devide_idx"):
        divide_conversation_context([AliraUserMessage()], index)


def test_ratio_division_advances_an_unsafe_calculated_index(tool_history):
    # Two leading characters reach the target inside the assistant's tool calls.
    tool_history[0].content = [TextContent("a")]
    total_length = sum(compute_messages_length(tool_history))
    ratio = 2 / total_length
    assert get_message_index_by_ratio(tool_history, ratio) == 2
    prefix, suffix = divide_conversation_context_by_ratio(tool_history, ratio)
    assert prefix == tool_history[:4]
    assert suffix == tool_history[4:]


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
    assert result is not messages and messages == original
    assert all(actual is source for actual, source in zip(result, messages[expected_start:]))


def test_cut_context_accepts_empty_history():
    assert cut_compressed_context([]) == []


def test_cut_context_recognizes_the_marker_name_on_a_regular_user_message():
    marker = AliraUserMessage(name="__COMPRESSOR__", content=[TextContent("summary")])
    assert cut_compressed_context([AliraUserMessage(), marker]) == [marker]
