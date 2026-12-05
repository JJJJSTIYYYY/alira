"""Actual SDK transport tests through the library; no Alira codec or client injection."""

import json
from copy import deepcopy

import httpx
import pytest
from anthropic import AsyncAnthropic
from my_llm import (
    Attribute,
    Config,
    InputParameter,
    ImageContent,
    ImageSource,
    MessageEvent,
    ModelProfile,
    ProviderProfile,
    TextContent,
    ToolCall,
)
from openai import AsyncOpenAI

from alira.modules.tool.src import ToolNode
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraToolMessage,
    AliraUserMessage,
)
from alira.modules.agent.src.shared.prompt.compressor import (
    SYSTEM_COMPRESS_NO_STRUCTURE,
    USER_COMPRESS_PROMPT,
)
from tests.modules.agent.src.sdk.test_bot import make_profile_bot, weather


def wire(protocol):
    if protocol == "openai_chat":
        events = [
            {
                "id": "c",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "test",
                "choices": [
                    {"index": 0, "delta": {"content": "hello"}, "finish_reason": "stop"}
                ],
            }
        ]
    elif protocol == "openai_responses":
        events = [
            {
                "type": "response.completed",
                "sequence_number": 1,
                "response": {
                    "id": "r",
                    "status": "completed",
                    "usage": {"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
                    "output": [
                        {
                            "type": "message",
                            "id": "m",
                            "role": "assistant",
                            "status": "completed",
                            "content": [
                                {
                                    "type": "output_text",
                                    "text": "hello",
                                    "annotations": [],
                                }
                            ],
                        }
                    ],
                },
            }
        ]
    elif protocol == "anthropic":
        events = [
            {
                "type": "message_start",
                "message": {
                    "id": "m",
                    "type": "message",
                    "role": "assistant",
                    "model": "test",
                    "content": [],
                    "stop_reason": None,
                    "usage": {"input_tokens": 1, "output_tokens": 0},
                },
            },
            {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "text", "text": ""},
            },
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "hello"},
            },
            {"type": "content_block_stop", "index": 0},
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                "usage": {"output_tokens": 1},
            },
            {"type": "message_stop"},
        ]
    return "".join(
        (f"event: {e['type']}\n" if "type" in e else "") + f"data: {json.dumps(e)}\n\n"
        for e in events
    )


def install_sdk(monkeypatch, protocol, handler):
    def openai_factory(**kwargs):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return AsyncOpenAI(**kwargs, http_client=http)

    def anthropic_factory(**kwargs):
        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        return AsyncAnthropic(**kwargs, http_client=http)

    module, name, factory = {
        "openai_chat": ("openai.chat", "AsyncOpenAI", openai_factory),
        "openai_responses": ("openai.responses", "AsyncOpenAI", openai_factory),
        "anthropic": ("anthropic", "AsyncAnthropic", anthropic_factory),
    }[protocol]
    monkeypatch.setattr(f"my_llm.codec.{module}.transport.{name}", factory)


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "anthropic"])
async def test_compress_sends_native_context_and_uid_markers_through_the_sdk(monkeypatch, protocol):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, text=wire(protocol), headers={"content-type": "text/event-stream"}
        )

    install_sdk(monkeypatch, protocol, handler)
    token_path = {
        "openai_chat": "$.max_completion_tokens",
        "openai_responses": "$.max_output_tokens",
        "anthropic": "$.max_tokens",
    }[protocol]
    bot = make_profile_bot(
        provider=ProviderProfile(
            protocol=Config(default_value=protocol),
            api_key=InputParameter(path="$.api_key", default_value="test"),
        ),
        model=ModelProfile(
            model=Attribute(default_value="test"),
            max_tokens=InputParameter(path=token_path, default_value=100),
            supports_function_calling=Config(default_value=True),
            supports_vision=Config(default_value=True),
        ),
        role_schema={"name": "Business role", "definition": "Answer weather questions"},
    )
    bot.bind_tools([weather.get_schema()])
    history = [
        AliraUserMessage(content=[TextContent("original question"), ImageContent(
            ImageSource(type="base64", data="aW1hZ2U=", media_type="image/png")
        )]),
        AliraCompressedMessage(content=[TextContent("earlier summary")]),
        AliraUserMessage(content=[TextContent("middle question")]),
        AliraCompressedMessage(content=[TextContent("latest summary")]),
        AliraAssistantMessage(content=[ToolCall("original-call", "weather", {"city": "Tokyo"})]),
        AliraToolMessage(call_id="original-call", content=[TextContent("sunny")]),
        AliraAssistantMessage(content=[TextContent("last answer")]),
    ]
    before = deepcopy(history)

    result = await bot.compress(history)

    assert "hello" in result.content[0].text
    assert history == before
    request, = requests
    serialized = json.dumps(request, ensure_ascii=False)
    assert SYSTEM_COMPRESS_NO_STRUCTURE.strip() in serialized.replace("\\n", "\n")
    assert USER_COMPRESS_PROMPT.strip() in serialized.replace("\\n", "\n")
    assert "Business role" not in serialized
    assert not request.get("tools")
    for message in history:
        assert f"[message_uid={message.message_uid}]" in serialized
    for value in ("original question", "earlier summary", "middle question", "latest summary",
                  "original-call", "Tokyo", "sunny", "last answer", "aW1hZ2U="):
        assert value in serialized


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "anthropic"])
@pytest.mark.parametrize("streaming", [False, True])
async def test_sdk_protocols_keep_chat_input_and_output(
    monkeypatch, protocol, streaming
):
    requests = []

    def handler(request):
        requests.append(request)
        return httpx.Response(
            200,
            text=wire(protocol),
            headers={"content-type": "text/event-stream"},
        )

    install_sdk(monkeypatch, protocol, handler)
    token_paths = {
        "openai_chat": "$.max_completion_tokens",
        "openai_responses": "$.max_output_tokens",
        "anthropic": "$.max_tokens",
    }
    bot = make_profile_bot(
        provider=ProviderProfile(
            protocol=Config(default_value=protocol),
            base_url=Config(default_value="https://local.test"),
        ),
        model=ModelProfile(
            model=Attribute(default_value="test"),
            max_tokens=InputParameter(
                path=token_paths[protocol],
                default_value=100,
            ),
            supports_function_calling=Config(default_value=True),
        ),
    )
    bot.bind_tools([weather.get_schema()]).set_tool_permission()
    messages = [AliraUserMessage(content=[TextContent("hi")])]
    if streaming:
        events = [event async for event in bot.stream(messages, api_key="test")]
        assert all(isinstance(event, MessageEvent) for event in events)
        result = bot.get_last_completed_message()
    else:
        result = await bot.invoke(messages, api_key="test")
    assert result.content[0].text == "hello"
    if protocol == "openai_chat":
        assert result.usage is None
    else:
        assert result.usage.input == 1 and result.usage.output == 1
    body = json.loads(requests[0].content)
    assert "hi" in str(body)
    assert "weather" in str(body)
    assert "message_uid" not in str(body) and "extensions" not in str(body)


async def test_sdk_tool_round_trip_is_standard_and_executable(monkeypatch):
    calls = []

    def handler(request):
        calls.append(json.loads(request.content))
        delta = (
            {
                "tool_calls": [
                    {
                        "index": 0,
                        "id": "c1",
                        "type": "function",
                        "function": {
                            "name": "weather",
                            "arguments": '{"city":"Tokyo"}',
                        },
                    }
                ]
            }
            if len(calls) == 1
            else {"content": "sunny"}
        )
        event = {
            "id": "c",
            "object": "chat.completion.chunk",
            "created": 1,
            "model": "test",
            "choices": [
                {
                    "index": 0,
                    "delta": delta,
                    "finish_reason": "tool_calls" if len(calls) == 1 else "stop",
                }
            ],
        }
        return httpx.Response(
            200,
            text=f"data: {json.dumps(event)}\n\n",
            headers={"content-type": "text/event-stream"},
        )

    install_sdk(monkeypatch, "openai_chat", handler)
    bot = make_profile_bot(
        provider=ProviderProfile(
            protocol=Config(default_value="openai_chat"),
            api_key=InputParameter(
                path="$.api_key",
                default_value="test",
            ),
        ),
        model=ModelProfile(
            model=Attribute(default_value="test"),
            supports_function_calling=Config(default_value=True),
        ),
    ).bind_tools([weather.get_schema()]).set_tool_permission()
    prompt = AliraUserMessage(content=[TextContent("weather?")])
    first = await bot.invoke([prompt])
    output = await ToolNode(weather).execute({"messages": [first]})
    tool_result = output.update["messages"][0]
    assert tool_result.content[0].text == "sunny in Tokyo"
    assert tool_result.call_id == "c1"
    final = await bot.invoke([prompt, first, tool_result])
    assert final.content[0].text == "sunny"
    assert json.loads(
        calls[1]["messages"][1]["tool_calls"][0]["function"]["arguments"]
    ) == {"city": "Tokyo"}
