"""Observable Agent loop contracts over the real kernel event bus and AliraBot."""

import asyncio
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from my_llm import (
    AssistantMessage,
    Attribute,
    Config,
    InputParameter,
    MessageEvent,
    ModelProfile,
    ProviderProfile,
    TextContent,
    ToolCall,
    Usage,
)

from alira.kernel.comlink import bus
from alira.kernel.module import BaseModule
from alira.modules.agent.src.core.bot import AliraBot, BaseProvider, CustomProvider
from alira.modules.agent.src.core.loop import AgentLoop
from alira.modules.agent.src.shared.events import (
    AGENT_LOOP_PERSIST,
    AGENT_LOOP_PREPARE,
    AGENT_LOOP_STREAM,
    AGENT_LOOP_TOOLS,
    LoopLimitError,
)
from alira.modules.agent.src.shared.model.generation import (
    Generation,
    generation_context,
    get_generation,
)
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraSystemMessage,
    AliraToolMessage,
    AliraUserMessage,
)
from alira.shared import ModuleNotLoadedError


def generation():
    return Generation(identity={
        "id": "loop-user", "name": "Loop User", "platform": "test",
        "conversation_uid": "loop-conversation",
    })


def user(text="hello", node_id="input-user"):
    return AliraUserMessage(content=[TextContent(text)], node_id=node_id)


def answer(text="done", *, calls=(), usage=None):
    return AssistantMessage(
        "assistant", [TextContent(text), *calls], usage=usage,
    )


@pytest.fixture(autouse=True)
def loop_module_sources(module_manager_factory, monkeypatch):
    source = Path(__file__).resolve()
    manager = module_manager_factory(source.parents[6] / "src/alira/modules")
    manager.register(BaseModule("agent", "1"))
    manager._registry.register(BaseModule("observer", "1"), directory=source.parent)
    monkeypatch.setattr(import_module("alira.kernel.comlink.bus"), "module_manager", manager)


@pytest.fixture
def make_bot(monkeypatch):
    def create(responses=None, events=()):
        name = f"loop-test-{uuid4().hex}"
        BaseProvider.register(CustomProvider(
            name=name,
            profile=ProviderProfile(
                protocol=Config(default_value="openai_chat"),
                api_key=InputParameter(path="$.api_key", default_value="test"),
                models=Attribute(default_value=[ModelProfile(
                    model=Attribute(default_value="test"),
                    max_context_window=Attribute(default_value=100),
                )]),
            ),
        ))
        try:
            bot = AliraBot(provider=name, model="test")
        finally:
            BaseProvider.unregister(name)
        replies = iter(responses if responses is not None else [answer()])
        streams = []

        def generate(**options):
            reply = next(replies)
            if not options["stream"]:
                return reply
            stream = MagicMock()
            stream.__aenter__.return_value = stream
            stream.__aiter__.return_value = events
            stream.result = reply
            streams.append(stream)
            return stream

        generate_mock = AsyncMock(side_effect=generate)
        monkeypatch.setattr(bot.llm, "generate", generate_mock)
        return bot, generate_mock, streams

    return create


@pytest.mark.parametrize("stream", [False, True])
async def test_plain_reply_without_subscribers(make_bot, stream):
    bot, generate, streams = make_bot()
    run = generation()
    messages = [user()]
    result = await AgentLoop(bot).run(messages, generation=run, stream=stream)

    assert run.status == "finished"
    assert result.generation is run
    assert result.llm_calls == 1
    assert result.response.content == [TextContent("done")]
    assert result.response.parent_id == "input-user"
    assert result.response.generation_id == run.generation_id
    assert result.messages == (messages[0], result.response)
    assert len(messages) == 1
    assert generate.await_count == 1
    if stream:
        streams[0].__aexit__.assert_awaited_once()
    with pytest.raises(RuntimeError, match="generation_context"):
        get_generation()


async def test_preparation_and_persistence_keep_prompts_out_of_history(make_bot):
    bot, generate, _ = make_bot()
    run = generation()
    original = [user()]
    prompts = [AliraSystemMessage(content=[TextContent("fixed")])]
    options = {"reasoning": False}
    stored = []

    @bus.subscribe(AGENT_LOOP_PREPARE, module="agent", name="test.prepare")
    async def prepare(event):
        request = event.context
        assert get_generation() is run
        request.messages.insert(0, user("history", "history-user"))
        request.system_prompt.append(AliraSystemMessage(content=[TextContent("dynamic")]))
        request.parameters["max_tokens"] = 50

    @bus.subscribe(AGENT_LOOP_PERSIST, module="agent", name="test.persist")
    async def persist(event):
        assert get_generation() is run
        assert run.status == "running"
        stored.append(event.context)

    result = await AgentLoop(bot).run(
        original, generation=run, system_prompt=prompts,
        parameters=options, stream=False,
    )

    sent = generate.await_args.kwargs
    assert [message.content[0].text for message in sent["messages"]] == [
        "fixed", "dynamic", "history", "hello",
    ]
    assert sent["max_tokens"] == 50
    assert sent["reasoning"] is False
    assert len(prompts) == len(original) == 1
    assert options == {"reasoning": False}
    assert stored[0].messages == (result.response,)
    assert stored[0].context is None
    assert all(message.role != "system" for message in result.messages)


@pytest.mark.parametrize("stream", [False, True])
async def test_model_tools_model_preserves_native_calls_and_business_fields(make_bot, stream):
    calls = [ToolCall("call-1", "first", {}), ToolCall("call-2", "second", {})]
    bot, generate, _ = make_bot([answer(calls=calls), answer("finished")])
    run = generation()
    batches = []
    delivered = []

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        request = event.context
        assert request.generation is get_generation() is run
        assert request.execution.tool_calls == calls
        request.execution.result = [
            AliraToolMessage(call_id=call.call_id, name=call.name, content=[TextContent("ok")])
            for call in request.execution.tool_calls
        ]
        delivered.extend(request.execution.result)

    @bus.subscribe(AGENT_LOOP_PERSIST, module="agent", name="test.persist")
    async def persist(event):
        batches.append(event.context.messages)

    result = await AgentLoop(bot).run([user()], generation=run, stream=stream)

    assert result.llm_calls == generate.await_count == 2
    assert [len(batch) for batch in batches] == [1, 2, 1]
    assert [message.role for message in result.messages] == [
        "user", "assistant", "tool", "tool", "assistant",
    ]
    tool_messages = result.messages[2:4]
    assert [message.call_id for message in tool_messages] == ["call-1", "call-2"]
    assert all(message.user_uid == run.user_uid for message in tool_messages)
    assert all(message.generation_id == run.generation_id for message in tool_messages)
    assert all(message.parent_id == result.messages[1].node_id for message in tool_messages)
    assert delivered[0].generation_id == ""  # Returned event payload stays untouched.
    assert generate.await_args_list[1].kwargs["messages"][2:4] == list(tool_messages)


async def test_missing_executor_aborts_instead_of_sending_unpaired_history(make_bot):
    bot, generate, _ = make_bot([answer(calls=[ToolCall("call-1", "missing", {})])])
    run = generation()
    with pytest.raises(ModuleNotLoadedError) as failure:
        await AgentLoop(bot).run([user()], generation=run, stream=False)
    assert failure.value.module_name == "tool"
    assert run.status == "aborted"
    assert generate.await_count == 1


@pytest.mark.parametrize("result_ids", [[], ["wrong"], ["call-2", "call-1"]])
async def test_tool_result_boundary_rejects_missing_or_mismatched_ids(make_bot, result_ids):
    bot, generate, _ = make_bot([answer(calls=[
        ToolCall("call-1", "first", {}), ToolCall("call-2", "second", {}),
    ])])

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id=call_id, content=[TextContent("ok")])
            for call_id in result_ids
        ]

    run = generation()
    with pytest.raises(ValueError, match="call IDs"):
        await AgentLoop(bot).run([user()], generation=run, stream=False)
    assert run.status == "aborted"
    assert generate.await_count == 1


async def test_budget_finishes_admitted_tools_and_exposes_resumable_history(make_bot):
    bot, generate, _ = make_bot([
        answer(calls=[ToolCall("call-1", "tool", {})]), answer("continued"),
    ])

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]

    run = generation()
    with pytest.raises(LoopLimitError) as failure:
        await AgentLoop(bot, max_llm_calls=1).run([user()], generation=run, stream=False)
    assert failure.value.result.messages[-1].call_id == "call-1"
    assert failure.value.result.llm_calls == generate.await_count == 1
    assert run.status == "aborted"
    resumed = await AgentLoop(bot).run(
        list(failure.value.result.messages), generation=generation(), stream=False,
    )
    assert resumed.response.content == [TextContent("continued")]
    assert resumed.generation.status == "finished"


@pytest.mark.parametrize("failed_event", [
    AGENT_LOOP_PREPARE, AGENT_LOOP_PERSIST, AGENT_LOOP_TOOLS, AGENT_LOOP_STREAM,
])
async def test_foreground_handler_failures_abort_the_run(make_bot, failed_event):
    bot, _, _ = make_bot(
        [answer(calls=[ToolCall("call-1", "tool", {})])],
        events=[MessageEvent(type="delta", field="text", value="part")],
    )

    @bus.subscribe(failed_event, module="agent", name="test.failure")
    async def fail(event):
        raise ValueError("subscriber failed")

    run = generation()
    with pytest.raises(RuntimeError, match="subscriber failed"):
        await AgentLoop(bot).run([user()], generation=run)
    assert run.status == "aborted"


async def test_stream_events_retain_native_identity_and_call_number(make_bot):
    native = [MessageEvent(type="delta", field="text", value="part")]
    bot, _, streams = make_bot(events=native)
    received = []

    @bus.subscribe(AGENT_LOOP_STREAM, module="agent", name="test.stream")
    async def observe(event):
        received.append(event.context)

    run = generation()
    await AgentLoop(bot).run([user()], generation=run)
    assert received[0].event is native[0]
    assert received[0].generation is run
    assert received[0].llm_call == 1
    streams[0].__aexit__.assert_awaited_once()


async def test_usage_compression_keeps_latest_input_and_paired_tool_exchange(make_bot, monkeypatch):
    bot, generate, _ = make_bot([
        answer(calls=[ToolCall("call-1", "tool", {})], usage=Usage(total=90)),
        answer("final"),
    ])
    history = [
        user("old input", "old-user"),
        AliraAssistantMessage(content=[TextContent("old answer")], node_id="old-answer"),
        user("current input"),
    ]
    compress = AsyncMock(return_value=AliraCompressedMessage(content=[TextContent("summary")]))
    monkeypatch.setattr(bot, "compress", compress)
    stored = []

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]

    @bus.subscribe(AGENT_LOOP_PERSIST, module="agent", name="test.persist")
    async def persist(event):
        stored.append(event.context)

    run = generation()
    result = await AgentLoop(bot, keep_tail_messages=2).run(
        history, generation=run, parameters={"max_tokens": 80}, stream=False,
    )
    assert compress.await_args.args[0] == history[:2]
    assert compress.await_args.kwargs["max_tokens"] == 80
    assert result.llm_calls == generate.await_count == 2
    assert [message.role for message in result.messages] == [
        "user", "user", "assistant", "tool", "assistant",
    ]
    summary = result.messages[0]
    assert isinstance(summary, AliraCompressedMessage)
    assert summary.generation_id == run.generation_id
    assert summary.parent_id == "old-answer"
    assert summary.node_id != history[-1].node_id
    assert result.messages[1] is history[-1]
    compression_delta = stored[2]
    assert compression_delta.messages == (summary,)
    assert compression_delta.context == result.messages[:-1]
    assert len(history) == 3


@pytest.mark.parametrize("compress_trigger,old_history", [(None, True), (0.8, False)])
async def test_compression_disabled_or_without_safe_prefix_is_skipped(
    make_bot, monkeypatch, compress_trigger, old_history,
):
    bot, _, _ = make_bot([
        answer(calls=[ToolCall("call-1", "tool", {})], usage=Usage(total=90)), answer(),
    ])
    compress = AsyncMock()
    monkeypatch.setattr(bot, "compress", compress)

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]

    messages = [user("old"), user()] if old_history else [user()]
    await AgentLoop(bot, compress_trigger=compress_trigger, keep_tail_messages=0).run(
        messages, generation=generation(), stream=False,
    )
    compress.assert_not_awaited()


async def test_model_failure_propagates_without_retry_and_restores_context(make_bot):
    bot, generate, _ = make_bot()
    error = ConnectionError("provider unavailable")
    generate.side_effect = error
    outer = generation()
    run = generation()
    with generation_context(outer):
        with pytest.raises(ConnectionError) as failure:
            await AgentLoop(bot).run([user()], generation=run, stream=False)
        assert get_generation() is outer
    assert failure.value is error
    assert generate.await_count == 1
    assert run.status == "aborted"


async def test_compression_failure_aborts_before_next_model_call(make_bot, monkeypatch):
    bot, generate, _ = make_bot([
        answer(calls=[ToolCall("call-1", "tool", {})], usage=Usage(total=90)),
    ])
    compress = AsyncMock(side_effect=ConnectionError("compression unavailable"))
    monkeypatch.setattr(bot, "compress", compress)

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]

    run = generation()
    history = [user("old"), AliraAssistantMessage(content=[TextContent("reply")]), user()]
    with pytest.raises(ConnectionError, match="compression unavailable"):
        await AgentLoop(bot, keep_tail_messages=2).run(history, generation=run, stream=False)
    assert generate.await_count == compress.await_count == 1
    assert run.status == "aborted"


async def test_cancelling_stream_closes_response_and_allows_next_run(make_bot):
    bot, generate, _ = make_bot()
    entered = asyncio.Event()
    stream = MagicMock()
    stream.__aenter__.return_value = stream

    async def blocking_events():
        entered.set()
        await asyncio.Event().wait()
        yield MessageEvent(type="finish")

    stream.__aiter__.side_effect = blocking_events
    generate.side_effect = None
    generate.return_value = stream
    loop = AgentLoop(bot)
    run = generation()
    task = asyncio.create_task(loop.run([user()], generation=run))
    await asyncio.wait_for(entered.wait(), 2)
    second = generation()
    with pytest.raises(RuntimeError, match="already running"):
        await loop.run([user()], generation=second)
    assert second.status == "running"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert run.status == "aborted"
    assert bot.get_last_completed_message() is None
    stream.__aexit__.assert_awaited_once()

    generate.return_value = answer()
    result = await loop.run([user()], generation=second, stream=False)
    assert result.generation.status == "finished"


async def test_cancelling_wait_does_not_claim_to_cancel_admitted_tool_work(make_bot):
    bot, _, _ = make_bot([answer(calls=[ToolCall("call-1", "tool", {})])])
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        entered.set()
        await release.wait()
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]
        finished.set()

    run = generation()
    task = asyncio.create_task(AgentLoop(bot).run([user()], generation=run, stream=False))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert run.status == "aborted"
    assert not finished.is_set()
    release.set()
    await asyncio.wait_for(finished.wait(), 2)


@pytest.mark.parametrize("event_runtime_capacity", [1], indirect=True)
async def test_loop_can_run_inside_handler_at_dispatch_capacity_one(make_bot):
    bot, _, _ = make_bot([answer(calls=[ToolCall("call-1", "tool", {})]), answer()])
    completed = []

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent", name="test.tools")
    async def tools(event):
        event.context.execution.result = [
            AliraToolMessage(call_id="call-1", content=[TextContent("ok")]),
        ]

    @bus.subscribe("test.run", module="observer", name="test.run")
    async def start(event):
        completed.append(await AgentLoop(bot).run([user()], generation=generation()))

    event = await bus.post_and_wait(event_name="test.run", time_out=3)
    assert not event.has_error
    assert completed[0].generation.status == "finished"
    assert completed[0].llm_calls == 2


def test_loop_import_does_not_load_agent_graph_or_other_business_modules():
    script = """
import sys
from alira.modules.agent.src.core.loop import AgentLoop
assert not any(name.startswith('alira.modules.agent.src.core.graph') for name in sys.modules)
assert not any(name.startswith(('alira.modules.tool', 'alira.modules.database')) for name in sys.modules)
from alira.modules.agent.src import shared
for name in shared.events.__all__:
    assert getattr(shared, name) is not None
"""
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)
