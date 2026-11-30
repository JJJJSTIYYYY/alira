"""Alira application responsibilities around the library's standard Chat API."""

import asyncio
import json
from contextlib import aclosing
from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from my_llm import (
    AssistantMessage,
    Attribute,
    Config,
    FunctionTool,
    ImageContent,
    ImageSource,
    InputParameter,
    ModelProfile,
    MessageEvent,
    ProviderProfile,
    ReasoningContent,
    TextContent,
    ToolCall,
    Usage,
    omit,
)

from alira.modules.agent.src.core.bot import AliraBot, BaseProvider, CustomProvider
from alira.modules.tool.src import tool
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraSystemMessage,
    AliraToolMessage,
    AliraUserMessage,
    CompressedContext,
)


@tool
def weather(city: str) -> str:
    """Get weather for a city."""
    return f"sunny in {city}"


def make_profile_bot(*, provider, model, **kwargs):
    name = f"test-{uuid4().hex}"
    BaseProvider.register(
        CustomProvider(
            name=name,
            profile=replace(provider, models=Attribute(default_value=[model])),
        )
    )
    try:
        return AliraBot(provider=name, model=model.model.default_value, **kwargs)
    finally:
        BaseProvider.unregister(name)


def make_bot(**kwargs):
    return make_profile_bot(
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
        **kwargs,
    )


def make_mock_stream(message, events=()):
    stream = MagicMock()
    stream.__aenter__.return_value = stream
    stream.__aiter__.return_value = events
    stream.result = message
    return stream


def make_generate(return_value):
    return AsyncMock(side_effect=lambda **options: (
        make_mock_stream(return_value) if options.get("stream") else return_value
    ))


async def run_bot_method(bot, method, *args, **options):
    if method == "stream":
        async for _ in bot.stream(*args, **options):
            pass
        return bot.get_last_completed_message()
    return await getattr(bot, method)(*args, **options)


def test_profiles_are_library_types_and_stdio_is_explicit():
    bot = make_bot()
    assert bot.llm.stdio_protocol == "middleware"
    assert bot.model == "test"
    assert isinstance(bot.provider, CustomProvider)


def test_tool_binding_exposes_independent_schema_copies():
    bot = make_bot()
    assert bot.bind_tools([weather.get_schema()]) is bot
    schemas = bot.tool_schemas
    schemas[0].name = "changed"
    schemas[0].parameters["properties"]["city"]["type"] = "integer"
    assert bot.tool_schemas == [weather.get_schema()]


@pytest.mark.parametrize("method", ["invoke", "stream", "generate_json"])
@pytest.mark.parametrize("max_tokens", [40, None, omit])
async def test_generation_options_are_forwarded(monkeypatch, method, max_tokens):
    bot = make_bot()
    generate = make_generate(
        return_value=AssistantMessage(role="assistant", content=[TextContent("ok")])
    )
    monkeypatch.setattr(bot.llm, "generate", generate)
    options = {
        "api_key": omit,
        "max_tokens": max_tokens,
        "reasoning": True,
        "reasoning_effort": "high",
        "extra_headers": {"X-Request-ID": "request-1"},
        "extra_body": {"temperature": 0.2},
        "previous_response_id": "response-1",
    }
    if method == "generate_json":
        options.update(schema={"type": "object"}, max_retries=2)
        generate = AsyncMock(return_value=AssistantMessage("assistant", [TextContent('{"answer":"ok"}')]))
        monkeypatch.setattr(bot.llm, "generate_json", generate)

    await run_bot_method(bot, method, [AliraUserMessage(content=[TextContent("hi")])], **options)

    sent = generate.await_args.kwargs
    assert {name: sent[name] for name in options} == options
    if method == "generate_json":
        assert "stream" not in sent
    else:
        assert sent["stream"] is (method == "stream")


@pytest.mark.parametrize("method", ["invoke", "stream", "generate_json"])
async def test_unspecified_token_limit_is_left_to_library(monkeypatch, method):
    bot = make_bot()
    generate = make_generate(
        return_value=AssistantMessage(role="assistant", content=[TextContent("ok")])
    )
    monkeypatch.setattr(bot.llm, "generate", generate)
    options = {}
    if method == "generate_json":
        options["schema"] = {"type": "object"}
        generate = AsyncMock(return_value=AssistantMessage("assistant", [TextContent("{}")]))
        monkeypatch.setattr(bot.llm, "generate_json", generate)

    await run_bot_method(bot, method, [AliraUserMessage(content=[TextContent("hi")])], **options)

    assert "max_tokens" not in generate.await_args.kwargs


async def test_generate_json_orders_context_and_returns_library_result(monkeypatch):
    bot = make_bot(role_schema={"name": "Alice", "definition": "Be concise"})
    bot.bind_tools([weather.get_schema()]).set_tool_permission({"weather"})
    result = AssistantMessage("assistant", [TextContent('{"answer":"ok"}')])
    generate_json = AsyncMock(return_value=result)
    monkeypatch.setattr(bot.llm, "generate_json", generate_json)
    history = [AliraUserMessage(content=[TextContent("question")])]
    prompts = [AliraSystemMessage(content=[TextContent("rules")])]
    schema = {"type": "object", "properties": {"answer": {"type": "string"}}}

    completed = await bot.generate_json(history, prompts, schema=schema)
    assert isinstance(completed, AliraAssistantMessage)
    assert json.loads(completed.content[0].text) == {"answer": "ok"}
    assert bot.get_last_completed_message() is completed

    generate_json.assert_awaited_once()
    sent = generate_json.await_args.kwargs
    assert sent["schema"] is schema
    assert sent["max_retries"] == 0
    assert sent["messages"][0] is prompts[0]
    assert isinstance(sent["messages"][1], AliraSystemMessage)
    assert "Alice" in sent["messages"][1].content[0].text
    assert "Be concise" in sent["messages"][1].content[0].text
    assert sent["messages"][2] is history[0]
    assert len(history) == len(prompts) == 1
    assert "tools" not in sent and "stream" not in sent
    assert bot.tool_schemas == [weather.get_schema()]


@pytest.mark.parametrize("method", ["invoke", "stream", "generate_json"])
@pytest.mark.parametrize(
    "length,compressed_indices,expected_start",
    [(0, (), 0), (3, (), 0), (3, (0,), 0), (3, (1,), 1), (3, (2,), 2), (5, (1, 3), 3)],
)
async def test_generation_keeps_history_from_last_compressed_message(
    monkeypatch, method, length, compressed_indices, expected_start
):
    bot = make_bot(role_schema={"name": "Alice", "definition": "Be concise"})
    history = [AliraUserMessage(content=[TextContent(str(i))]) for i in range(length)]
    for index in compressed_indices:
        history[index] = AliraCompressedMessage(content=[TextContent(f"Summary {index}")])
    original_history = history.copy()
    prompts = [AliraSystemMessage(content=[TextContent("rules")])]
    generate = make_generate(AssistantMessage(role="assistant"))
    options = {}
    if method == "generate_json":
        generate = AsyncMock(return_value=AssistantMessage("assistant", [TextContent("{}")]))
        options["schema"] = {"type": "object"}
    monkeypatch.setattr(
        bot.llm, "generate_json" if method == "generate_json" else "generate", generate
    )

    await run_bot_method(bot, method, history, prompts, **options)

    sent = generate.await_args.kwargs["messages"]
    assert sent[0] is prompts[0]
    assert isinstance(sent[1], AliraSystemMessage)
    assert "Alice" in sent[1].content[0].text
    assert sent[2:] == original_history[expected_start:]
    assert history == original_history
    assert len(prompts) == 1


@pytest.mark.parametrize("streaming", [False, True])
async def test_bound_tools_are_available_without_an_explicit_permission_filter(
    monkeypatch, streaming
):
    bot = make_bot().bind_tools([weather.get_schema()])
    generate = make_generate(AssistantMessage(role="assistant", content=[TextContent("ok")]))
    monkeypatch.setattr(bot.llm, "generate", generate)

    await run_bot_method(bot, "stream" if streaming else "invoke", [AliraUserMessage(content=[TextContent("hi")])])

    assert generate.await_args.kwargs["tools"] == [weather.get_schema()]


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("replacement", [[], [FunctionTool(name="other")]])
async def test_rebinding_tools_replaces_or_clears_tools_sent_to_the_model(
    monkeypatch, streaming, replacement
):
    bot = make_bot().bind_tools([weather.get_schema()]).set_tool_permission()
    assert bot.bind_tools(replacement) is bot
    generate = make_generate(AssistantMessage(role="assistant", content=[TextContent("ok")]))
    monkeypatch.setattr(bot.llm, "generate", generate)

    await run_bot_method(bot, "stream" if streaming else "invoke", [AliraUserMessage(content=[TextContent("hi")])])

    assert generate.await_args.kwargs["tools"] == replacement


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("permissions,expected_names", [
    (None, ["weather", "other"]),
    (set(), []),
    ({"weather"}, ["weather"]),
])
async def test_permission_selection_survives_tool_binding_and_rebinding(
    monkeypatch, streaming, permissions, expected_names
):
    bot = make_bot().set_tool_permission(permissions)
    generate = make_generate(
        return_value=AssistantMessage(role="assistant", content=[TextContent("ok")])
    )
    monkeypatch.setattr(bot.llm, "generate", generate)

    for tools in ([], [weather.get_schema(), FunctionTool(name="other")]):
        bot.bind_tools(tools)
        await run_bot_method(bot, "stream" if streaming else "invoke", [AliraUserMessage(content=[TextContent("hi")])])
        sent_tools = generate.await_args.kwargs["tools"]
        assert [schema.name for schema in sent_tools] == (expected_names if tools else [])


async def test_permission_selection_is_independent_of_the_callers_set(monkeypatch):
    permissions = {"weather"}
    bot = make_bot().set_tool_permission(permissions)
    permissions.clear()
    bot.bind_tools([weather.get_schema()])
    generate = AsyncMock(
        return_value=AssistantMessage(role="assistant", content=[TextContent("ok")])
    )
    monkeypatch.setattr(bot.llm, "generate", generate)

    await bot.invoke([AliraUserMessage(content=[TextContent("hi")])])

    assert generate.await_args.kwargs["tools"] == [weather.get_schema()]


async def test_tool_permissions_can_be_changed_and_reset(monkeypatch):
    schema = weather.get_schema()
    bot = make_bot().bind_tools([schema])
    generate = make_generate(AssistantMessage(role="assistant", content=[TextContent("ok")]))
    monkeypatch.setattr(bot.llm, "generate", generate)

    for permissions, expected in (
        (set(), []),
        ({"weather"}, [schema]),
        ({"unknown"}, []),
        (None, [schema]),
    ):
        assert bot.set_tool_permission(permissions) is bot
        await bot.invoke([AliraUserMessage(content=[TextContent("hi")])])
        assert generate.await_args.kwargs["tools"] == expected
        assert bot.tool_schemas == [schema]


async def test_generator_tool_binding_survives_permission_changes(monkeypatch):
    schema = weather.get_schema()
    bot = make_bot().bind_tools(item for item in [schema])
    generate = AsyncMock(return_value=AssistantMessage(role="assistant", content=[TextContent("ok")]))
    monkeypatch.setattr(bot.llm, "generate", generate)

    for permissions in ({"weather"}, None):
        bot.set_tool_permission(permissions)
        await bot.invoke([AliraUserMessage(content=[TextContent("hi")])])
        assert generate.await_args.kwargs["tools"] == [schema]


@pytest.mark.asyncio
async def test_invoke_orders_context_and_delegates_standard_messages_and_options(
    monkeypatch,
):
    role = {"name": " Alice ", "definition": "Be concise", "tag": " helper "}
    bot = (
        make_bot(role_schema=role)
        .bind_tools([weather.get_schema()])
        .set_tool_permission()
    )
    role["name"] = "changed"
    assert bot.name == "Alice"
    call = ToolCall("c1", "weather", {"city": "Tokyo"})
    response = AssistantMessage(
        role="assistant", content=[ReasoningContent("why"), call]
    )
    generate = AsyncMock(return_value=deepcopy(response))
    monkeypatch.setattr(bot.llm, "generate", generate)
    result = await bot.invoke(
        [
            AliraUserMessage(
                content=[TextContent("weather")], extensions={"active_file": "notes"}
            )
        ],
        [AliraSystemMessage(content=[TextContent("global")])],
        api_key="invoke-test-key",
        reasoning=True,
        max_tokens=40,
    )
    sent = generate.await_args.kwargs
    assert sent["messages"][0].content[0].text == "global"
    assert isinstance(sent["messages"][1], AliraSystemMessage)
    role_prompt = sent["messages"][1].content[0].text
    assert all(value in role_prompt for value in ("Alice", "helper", "Be concise"))
    assert "changed" not in role_prompt
    assert sent["messages"][2].content[0].text == "weather"
    assert sent["tools"] == [weather.get_schema()]
    assert sent["api_key"] == "invoke-test-key"
    assert sent["reasoning"] is True and sent["max_tokens"] == 40
    assert isinstance(result, AliraAssistantMessage)
    assert result.content[1] == call
    assert result.content[0].reasoning == "why"
    assert result.extensions == {}
    bot.set_tool_permission(set())
    await bot.invoke([AliraUserMessage(content=[TextContent("hi")])])
    assert generate.await_args.kwargs["tools"] == []
    assert generate.await_args.kwargs["api_key"] is None
    assert bot.llm.provider.api_key.default_value == "test"
    assert bot.tool_schemas


@pytest.mark.parametrize("streaming", [False, True])
@pytest.mark.parametrize("optional_fields", [{}, {"tag": None}, {"tag": ""}])
async def test_role_without_a_tag_can_generate(monkeypatch, streaming, optional_fields):
    bot = make_bot(role_schema={
        "name": "Alice", "definition": "Be concise", **optional_fields
    })
    generate = make_generate(AssistantMessage(role="assistant", content=[TextContent("ok")]))
    monkeypatch.setattr(bot.llm, "generate", generate)

    await run_bot_method(bot, "stream" if streaming else "invoke", [AliraUserMessage(content=[TextContent("hi")])])

    prompt = generate.await_args.kwargs["messages"][0]
    assert isinstance(prompt, AliraSystemMessage)
    assert "Alice" in prompt.content[0].text
    assert "Be concise" in prompt.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize("api_key", [None, "stream-test-key"])
async def test_stream_yields_library_events_and_retains_completed_message(monkeypatch, api_key):
    bot = make_bot()
    events = [MessageEvent(type="delta", field="text", value="answer")]
    native = AssistantMessage("assistant", [TextContent("answer")])
    stream = make_mock_stream(native, events)
    generate = AsyncMock(return_value=stream)
    monkeypatch.setattr(bot.llm, "generate", generate)
    received = [event async for event in bot.stream(
        [AliraUserMessage(content=[TextContent("hi")])], api_key=api_key
    )]
    assert received == events and received[0] is events[0]
    assert isinstance(bot.get_last_completed_message(), AliraAssistantMessage)
    assert bot.get_last_completed_message().content is native.content
    stream.__aexit__.assert_awaited_once()
    assert generate.await_args.kwargs["stream"] is True
    assert generate.await_args.kwargs["api_key"] == api_key
    assert bot.llm.provider.api_key.default_value == "test"


@pytest.mark.parametrize("method", ["invoke", "stream", "generate_json"])
@pytest.mark.parametrize("with_parent", [False, True])
@pytest.mark.parametrize(
    "usage",
    [None, Usage(), Usage(input=12, output=5, total=17, cached=3, reasoning=2, cache_write=1)],
)
async def test_generation_populates_business_fields_and_serializable_usage(
    monkeypatch, agent_generation, method, with_parent, usage
):
    bot = make_bot()
    native = AssistantMessage("assistant", [TextContent('{"answer":"ok"}')], usage=usage)
    generate = make_generate(native)
    monkeypatch.setattr(bot.llm, "generate", generate)
    monkeypatch.setattr(bot.llm, "generate_json", AsyncMock(return_value=native))
    history = [AliraUserMessage(node_id="parent-node")] if with_parent else []
    options = {"schema": {"type": "object"}} if method == "generate_json" else {}

    result = await run_bot_method(bot, method, history, **options)

    assert isinstance(result, AliraAssistantMessage)
    assert result.user_uid == agent_generation.user_uid
    assert result.conversation_uid == agent_generation.conversation_uid
    assert result.generation_id == agent_generation.generation_id
    assert result.node_id == agent_generation.get_node_id("assistant")
    assert result.parent_id == ("parent-node" if with_parent else "-")
    assert result.usage == usage
    assert bot.get_last_completed_message() is result
    assert result.content is native.content
    record = json.loads(json.dumps(result.to_record()))
    assert record["usage"] == (usage.to_record() if usage is not None else None)
    assert record["metadata"] == {}


async def test_stream_early_close_releases_response_without_publishing_completion(monkeypatch):
    bot = make_bot()
    bot.last_completed_message = AliraAssistantMessage(content=[TextContent("previous")])
    event = MessageEvent(type="delta", field="text", value="partial")
    stream = make_mock_stream(AssistantMessage("assistant", [TextContent("partial")]), [event])
    monkeypatch.setattr(bot.llm, "generate", AsyncMock(return_value=stream))

    async with aclosing(bot.stream([])) as events:
        assert await anext(events) is event
        assert bot.get_last_completed_message() is None

    stream.__aexit__.assert_awaited_once()
    assert bot.get_last_completed_message() is None


async def test_stream_cancellation_releases_response_without_publishing_completion(monkeypatch):
    bot = make_bot()
    waiting = asyncio.Event()

    async def chunks():
        yield MessageEvent(type="delta", field="text", value="partial")
        waiting.set()
        await asyncio.Event().wait()

    stream = make_mock_stream(AssistantMessage("assistant", [TextContent("partial")]))
    stream.__aiter__.side_effect = chunks
    monkeypatch.setattr(bot.llm, "generate", AsyncMock(return_value=stream))
    events = bot.stream([])
    await anext(events)
    pending = asyncio.create_task(anext(events))
    await waiting.wait()
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending

    stream.__aexit__.assert_awaited_once()
    assert bot.get_last_completed_message() is None


@pytest.mark.parametrize("method", ["invoke", "stream", "generate_json"])
async def test_failed_generation_clears_previous_completion(monkeypatch, method):
    bot = make_bot()
    bot.last_completed_message = AliraAssistantMessage(content=[TextContent("previous")])
    failure = AsyncMock(side_effect=RuntimeError("provider failed"))
    monkeypatch.setattr(bot.llm, "generate", failure)
    monkeypatch.setattr(bot.llm, "generate_json", failure)
    options = {"schema": {"type": "object"}} if method == "generate_json" else {}

    with pytest.raises(RuntimeError, match="provider failed"):
        await run_bot_method(bot, method, [], **options)
    assert bot.get_last_completed_message() is None


def test_input_and_role_validation():
    bot = make_bot()
    with pytest.raises(TypeError):
        bot._messages([], ())
    for role in ({}, {"name": "x", "definition": "x", "tag": 1}):
        with pytest.raises(TypeError):
            bot.bind_role_schema(role)


def test_bot_message_assembly_uses_latest_compressed_context():
    bot = make_bot(role_schema={"name": "Alice", "definition": "Be concise"})
    history = [
        AliraUserMessage(content=[TextContent("old")]),
        AliraCompressedMessage(content=[TextContent("summary")]),
        AliraUserMessage(content=[TextContent("new")]),
    ]
    prompts = [AliraSystemMessage(content=[TextContent("rules")])]
    assembled = bot._messages(history, prompts)
    assert assembled[0] is prompts[0]
    assert "Alice" in assembled[1].content[0].text
    assert len(assembled) == 4
    assert assembled[2] is history[1] and assembled[3] is history[2]


async def test_compress_sends_all_supplied_history_and_compressor_prompt(
    monkeypatch
):
    bot = make_bot(role_schema={"name": "Alice", "definition": "Be concise"})
    generate = AsyncMock(return_value=AssistantMessage(
        role="assistant", content=[TextContent("summary")],
    ))
    monkeypatch.setattr(bot.llm, "generate", generate)
    image = ImageContent(ImageSource(type="base64", data="x" * 10000, media_type="image/png"))
    history = [
        AliraUserMessage(content=[TextContent("original question"), image]),
        AliraCompressedMessage(content=[TextContent("first summary")]),
        AliraUserMessage(content=[TextContent("middle question")]),
        AliraCompressedMessage(content=[TextContent("latest summary")]),
        AliraAssistantMessage(content=[TextContent("last answer")]),
    ]
    prompts = [AliraSystemMessage(content=[TextContent("fixed rules")])]

    result = await bot.compress(history, compressor_system_prompt=prompts)

    sent = generate.await_args.kwargs["messages"]
    assert sent[0] is prompts[0]
    assert "Alice" in sent[1].content[0].text
    assert len(sent) == len(history) + 3
    transcript = "\n".join(part.text for message in sent for part in message.content)
    for original in history:
        assert original.content[0].text in transcript
    assert all(isinstance(part, TextContent) for message in sent for part in message.content)
    assert image.source.data not in str([message.to_wire() for message in sent])
    assert history[0].content[1] is image
    assert len(history) == 5 and len(prompts) == 1
    assert result.to_wire() == {
        "role": "user", "name": "__COMPRESSOR__",
        "content": [{"type": "text", "text": "<compressed_context>\nsummary\n</compressed_context>"}],
    }


async def test_compress_preserves_tool_and_visible_reasoning_as_transcript(
    monkeypatch
):
    bot = make_bot()
    generate = AsyncMock(return_value=AssistantMessage("assistant", [TextContent("summary")]))
    monkeypatch.setattr(bot.llm, "generate", generate)
    image = ImageContent(ImageSource(type="url", url="https://example.com/image.png"))
    history = [
        AliraAssistantMessage(content=[
            ReasoningContent("look up weather", feedback_item={"opaque": "private-state"}),
            ToolCall("call-1", "weather", {"city": "上海"}),
        ]),
        AliraToolMessage(call_id="call-1", name="weather", content=[TextContent("sunny"), image]),
    ]

    await bot.compress(history)

    sent = generate.await_args.kwargs["messages"]
    text = "\n".join(part.text for message in sent for part in message.content)
    assert all(message.role == "user" for message in sent)
    assert "role=assistant" in text and "role=tool" in text
    assert "look up weather" in text and "sunny" in text
    assert "weather" in text and "call-1" in text and "上海" in text
    assert "private-state" not in text and image.source.url not in text


@pytest.mark.parametrize("schema", [
    None,
    {"type": "object", "properties": {"summary": {"type": "string"}}},
])
@pytest.mark.parametrize("max_tokens", [..., 40, None, omit])
async def test_compress_routes_generation_and_forwards_options(
    monkeypatch, schema, max_tokens
):
    bot = make_bot()
    if schema is None:
        text = "summary"
    else:
        text = json.dumps({"summary": "完成接口", "details": {"path": "/tmp/example", "items": [1, 2]}})
    response = AssistantMessage("assistant", [ReasoningContent("private reasoning"), TextContent(text)])
    generate = AsyncMock(return_value=response)
    generate_json = AsyncMock(return_value=response)
    monkeypatch.setattr(bot.llm, "generate", generate)
    monkeypatch.setattr(bot.llm, "generate_json", generate_json)
    options = {
        "api_key": omit,
        "reasoning": True,
        "reasoning_effort": "high",
        "extra_headers": {"X-Request-ID": "compression-1"},
        "extra_body": {"temperature": 0.2},
        "previous_response_id": "response-1",
    }
    prompts = [AliraSystemMessage(content=[TextContent("compression rules")])]

    result = await bot.compress(
        [AliraUserMessage(content=[TextContent("history")])],
        compressor_system_prompt=prompts,
        compress_schema=schema, max_retries=2, max_tokens=max_tokens, **options,
    )

    selected = generate if schema is None else generate_json
    unused = generate_json if schema is None else generate
    selected.assert_awaited_once()
    unused.assert_not_awaited()
    sent = selected.await_args.kwargs
    assert sent["messages"][0] is prompts[0]
    assert {key: sent[key] for key in options} == options
    if max_tokens is ...:
        assert "max_tokens" not in sent
    else:
        assert sent["max_tokens"] == max_tokens
    assert isinstance(result, AliraCompressedMessage)
    summary = result.content[0].text
    assert "private reasoning" not in summary
    if schema is not None:
        assert sent["schema"] is schema and sent["max_retries"] == 2
        assert "完成接口" in summary
        assert "<summary>" in summary and "<details>" in summary
        assert "path: /tmp/example" in summary and "- 2" in summary


async def test_compress_formats_structured_context_with_defaults(
    monkeypatch
):
    bot = make_bot()
    generate_json = AsyncMock(return_value=AssistantMessage("assistant", [TextContent(
        json.dumps({"user_intent": "完成接口", "context": "keep details"}),
    )]))
    monkeypatch.setattr(bot.llm, "generate_json", generate_json)

    result = await bot.compress(
        [AliraUserMessage(content=[TextContent("history")])],
        compress_schema=CompressedContext,
    )

    summary = result.content[0].text
    assert "<user_intent>\n完成接口\n</user_intent>" in summary
    assert "<context>\nkeep details\n</context>" in summary
    assert "<decisions>" not in summary and "<unresolved>" not in summary


@pytest.mark.parametrize("history", [
    [],
    [AliraUserMessage(content=[ImageContent(ImageSource(type="url", url="https://example.com/image.png"))])],
])
async def test_compress_rejects_history_without_text(monkeypatch, history):
    bot = make_bot()
    generate = AsyncMock()
    monkeypatch.setattr(bot.llm, "generate", generate)
    with pytest.raises(ValueError, match="text to compress"):
        await bot.compress(history)
    generate.assert_not_awaited()
