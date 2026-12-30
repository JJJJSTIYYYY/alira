"""Observable Agent graph behavior with the real kernel bus and AliraBot."""

import asyncio
import subprocess
import sys
from unittest.mock import AsyncMock, MagicMock

import pytest
from my_llm import AssistantMessage, FunctionTool, MessageEvent, MyLLM, TextContent, ToolCall

from alira.kernel.comlink import (
    NotificationDTO, bus, check_event, get_graph_context, get_request, set_result,
)
from alira.modules.agent.src.core.context import generation_context, get_generation
from alira.modules.agent.src.core.graph import run_generation
from alira.modules.agent.src.manager.generation_manager import GenerationManager
from alira.modules.agent.src.shared.events import (
    AGENT_LOOP_PREPARE,
    AGENT_LOOP_TOOLS,
    GenerationRunRequest,
    LoopToolsResponse,
)
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.loop import LoopLimitError
from alira.modules.agent.src.shared.model.message import (
    AliraSystemMessage,
    AliraToolMessage,
    AliraUserMessage,
)
from alira.shared import ModuleNotLoadedError

pytestmark = pytest.mark.usefixtures("agent_sources")


def answer(*calls):
    return AssistantMessage("assistant", [TextContent("done"), *calls])


def model_stream(message, *events):
    stream = MagicMock()
    stream.__aenter__.return_value = stream
    stream.__aiter__.return_value = events
    stream.result = message
    return stream


def tool_request(run, *, stream=False):
    return GenerationRunRequest(
        generation=run, stream=stream, tools=[FunctionTool("first"), FunctionTool("second")],
    )


def tool_result(call_id):
    return AliraToolMessage(call_id=call_id, content=[TextContent("ok")])


@pytest.fixture
def generate(monkeypatch):
    generate = AsyncMock(return_value=answer())
    monkeypatch.setattr(MyLLM, "generate", generate)
    return generate


@pytest.fixture
async def run(config):
    config.update(models_provider="openai", model_name="gpt-5.4", max_llm_retries=0)
    return await GenerationManager().create_generation(
        inputs=[AliraUserMessage(content=[TextContent("hello")])], config=config,
    )


@pytest.mark.parametrize("stream", [False, True])
async def test_plain_reply_without_subscribers(run, generate, stream):
    original = run.loop_parameter["context"]["messages"][0]
    native = MessageEvent(type="delta", field="text", value="part")
    if stream:
        generate.return_value = model_stream(answer(), native)
    result = await run_generation(GenerationRunRequest(generation=run, stream=stream))

    assert run.status == "finished"
    assert result.generation is run
    assert result.llm_calls == generate.await_count == 1
    assert result.response.content == [TextContent("done")]
    current, response = result.messages
    assert response is result.response
    assert current.node_id == result.response.parent_id == run.get_node_id("user")
    assert result.response.node_id == run.get_node_id("assistant")
    assert result.response.generation_id == run.generation_id
    assert original.node_id == original.generation_id == ""
    if stream:
        chunk = run.stream_pipe.get_nowait()
        assert chunk.event is native
        assert chunk.llm_call == 1
        generate.return_value.__aexit__.assert_awaited_once()
        assert run.stream_pipe.get_nowait() is None
    with pytest.raises(RuntimeError, match="generation_context"):
        get_generation()


async def test_preparation_keeps_runtime_prompts_out_of_history(run, generate):
    prompts = [AliraSystemMessage(content=[TextContent("fixed")])]

    @bus.subscribe(AGENT_LOOP_PREPARE, module="agent")
    async def prepare(event):
        request = get_request(event)
        assert request.generation is get_generation() is run
        assert run.status == "running"
        request.messages.insert(0, AliraUserMessage(
            content=[TextContent("history")], node_id="history-user",
        ))
        request.system_prompt.append(AliraSystemMessage(content=[TextContent("dynamic")]))
        request.parameters["max_tokens"] = 50

    result = await run_generation(GenerationRunRequest(
        generation=run, system_prompt=prompts, stream=False,
    ))
    sent = generate.await_args.kwargs
    assert [message.content[0].text for message in sent["messages"]] == [
        "fixed", "dynamic", "history", "hello",
    ]
    assert sent["max_tokens"] == 50
    assert sent["reasoning"] is False
    assert len(prompts) == 1
    assert all(message.role != "system" for message in result.messages)


@pytest.mark.parametrize("stream", [False, True])
async def test_model_tools_model_preserves_calls_and_conversation_branch(run, generate, stream):
    calls = [ToolCall("call-1", "first", {}), ToolCall("call-2", "second", {})]
    replies = [answer(*calls), answer()]
    if stream:
        replies = [model_stream(reply, MessageEvent(type="finish")) for reply in replies]
    generate.side_effect = replies
    delivered = [tool_result(call.call_id) for call in calls]

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        request = get_request(event)
        assert request.generation is get_generation() is run
        assert request.tool_calls == calls
        set_result(event, LoopToolsResponse(messages=delivered))

    result = await run_generation(tool_request(run, stream=stream))
    assert result.llm_calls == generate.await_count == 2
    assert [tool.name for tool in generate.await_args.kwargs["tools"]] == ["first", "second"]
    assert [message.role for message in result.messages] == [
        "user", "assistant", "tool", "tool", "assistant",
    ]
    for message in result.messages[1:]:
        assert message.generation_id == run.generation_id
        assert message.node_id == run.get_node_id("assistant")
        assert message.parent_id == run.get_node_id("user")
    tool_messages = result.messages[2:4]
    assert [message.call_id for message in tool_messages] == ["call-1", "call-2"]
    assert delivered[0].generation_id == ""  # Returned event payload stays untouched.
    assert run.loop_parameter["context"]["tool_calls"] is None
    assert generate.await_args.kwargs["messages"][2:4] == list(tool_messages)
    if stream:
        assert [run.stream_pipe.get_nowait().llm_call for _ in replies] == [1, 2]
        assert run.stream_pipe.get_nowait() is None


@pytest.mark.parametrize("calls,reason", [
    ([ToolCall("call-1", "undeclared", {})], "unavailable tool"),
    ([ToolCall("same", "first", {}), ToolCall("same", "second", {})], "Duplicate"),
])
async def test_invalid_model_calls_never_reach_tools(run, generate, calls, reason):
    generate.return_value = answer(*calls)
    dispatched = []

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        dispatched.append(get_request(event))

    with pytest.raises(ValueError, match=reason):
        await run_generation(tool_request(run))
    assert not dispatched
    assert run.status == "aborted"
    assert generate.await_count == 1


async def test_missing_executor_aborts_before_replaying_unpaired_history(run, generate):
    generate.return_value = answer(ToolCall("call-1", "first", {}))
    with pytest.raises(ModuleNotLoadedError) as failure:
        await run_generation(tool_request(run))
    assert failure.value.module_name == "tool"
    assert run.status == "aborted"
    assert generate.await_count == 1


@pytest.mark.parametrize("result_ids", [[], ["call-1", "wrong"], ["call-2", "call-1"]])
async def test_rejects_missing_or_mismatched_tool_results(run, generate, result_ids):
    generate.return_value = answer(ToolCall("call-1", "first", {}), ToolCall("call-2", "second", {}))

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        set_result(event, LoopToolsResponse(messages=[tool_result(uid) for uid in result_ids]))

    with pytest.raises(ValueError, match="call IDs"):
        await run_generation(tool_request(run))
    assert run.status == "aborted"
    assert generate.await_count == 1


async def test_budget_finishes_admitted_tools_before_failing(run, generate):
    run.loop_parameter["config"]["max_llm_calls"] = 1
    generate.return_value = answer(ToolCall("call-1", "first", {}))

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        set_result(event, LoopToolsResponse(messages=[tool_result("call-1")]))

    with pytest.raises(LoopLimitError) as failure:
        await run_generation(tool_request(run))
    assert failure.value.result.messages[-1].call_id == "call-1"
    assert failure.value.result.llm_calls == generate.await_count == 1
    assert run.status == "aborted"


@pytest.mark.parametrize("failed_event", [AGENT_LOOP_PREPARE, AGENT_LOOP_TOOLS])
async def test_foreground_handler_failures_abort_the_run(run, generate, failed_event):
    generate.return_value = answer(ToolCall("call-1", "first", {}))

    @bus.subscribe(failed_event, module="agent")
    async def fail(event):
        raise ValueError("subscriber failed")

    with pytest.raises(RuntimeError, match="subscriber failed"):
        await run_generation(tool_request(run))
    assert run.status == "aborted"
    assert generate.await_count == (0 if failed_event == AGENT_LOOP_PREPARE else 1)


async def test_model_failure_propagates_and_restores_outer_context(run, generate):
    error = ConnectionError("provider unavailable")
    generate.side_effect = error
    outer = Generation()
    with generation_context(outer):
        with pytest.raises(ConnectionError) as failure:
            await run_generation(GenerationRunRequest(generation=run, stream=False))
        assert get_generation() is outer
    assert failure.value is error
    assert generate.await_count == 1
    assert run.status == "aborted"


async def test_cancelling_stream_closes_response_and_rejects_concurrent_run(run, generate):
    entered = asyncio.Event()

    async def blocking_events():
        entered.set()
        await asyncio.Event().wait()
        yield MessageEvent(type="finish")

    stream = model_stream(answer())
    stream.__aiter__.side_effect = blocking_events
    generate.return_value = stream
    request = GenerationRunRequest(generation=run, stream=True)
    task = asyncio.create_task(run_generation(request))
    await asyncio.wait_for(entered.wait(), 2)
    with pytest.raises(RuntimeError):
        await asyncio.wait_for(run_generation(request), 2)
    assert run.status == "running"
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(task, 2)
    assert run.status == "aborted"
    stream.__aexit__.assert_awaited_once()
    assert run.stream_pipe.get_nowait() is None
    assert generate.await_count == 1


async def test_graph_abort_does_not_return_the_last_user_input_as_a_reply(run, generate):
    generate.return_value = answer(ToolCall("call-1", "first", {}))

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def abort(event):
        # Apixis returns the last committed state when a node's graph is aborted.
        get_graph_context().abort()
        set_result(event, LoopToolsResponse(messages=[tool_result("call-1")]))

    with pytest.raises(asyncio.CancelledError):
        await run_generation(tool_request(run))
    assert run.status == "aborted"
    assert generate.await_count == 1


async def test_cancelling_wait_does_not_cancel_admitted_tool_work(run, generate):
    generate.return_value = answer(ToolCall("call-1", "first", {}))
    entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        entered.set()
        await release.wait()
        set_result(event, LoopToolsResponse(messages=[tool_result("call-1")]))
        finished.set()

    task = asyncio.create_task(run_generation(tool_request(run)))
    await asyncio.wait_for(entered.wait(), 2)
    task.cancel()
    try:
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
        assert run.status == "aborted"
        assert not finished.is_set()
    finally:
        release.set()
    await asyncio.wait_for(finished.wait(), 2)
    assert generate.await_count == 1
    assert run.loop_parameter["context"]["tool_calls"] is None


@pytest.mark.parametrize("event_runtime_capacity", [1])
async def test_graph_inside_handler_can_wait_for_tool_event_at_capacity_one(run, generate):
    assert bus.get_event_runtime_status().event_loop.dispatch_capacity == 1
    generate.side_effect = [answer(ToolCall("call-1", "first", {})), answer()]

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def tools(event):
        set_result(event, LoopToolsResponse(messages=[tool_result("call-1")]))

    @bus.subscribe("test.run", module="caller")
    async def start(event):
        await run_generation(tool_request(run))

    check_event(await bus.post_and_wait(event_name="test.run", context=NotificationDTO(), time_out=3))
    assert run.status == "finished"
    assert generate.await_count == 2


@pytest.mark.parametrize("event_runtime_capacity", [1])
async def test_nested_cancellation_releases_the_only_dispatch_permit(run, generate):
    assert bus.get_event_runtime_status().event_loop.dispatch_capacity == 1
    entered, release, stopped = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def blocked_model(**options):
        entered.set()
        try:
            await release.wait()
            return answer()
        finally:
            stopped.set()

    generate.side_effect = blocked_model

    @bus.subscribe("test.run", module="caller")
    async def start(event):
        request = GenerationRunRequest(generation=run, stream=False)
        task = asyncio.create_task(run_generation(request))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            # wait() observes the first cancellation without issuing a second one.
            await asyncio.wait({task}, timeout=1)
            assert task.cancelled() and stopped.is_set()
        finally:
            # A broken invocation can only regain its permit once the model exits.
            release.set()
            await asyncio.gather(task, return_exceptions=True)

    check_event(await bus.post_and_wait(event_name="test.run", context=NotificationDTO(), time_out=5))
    assert run.status == "aborted"


def test_import_does_not_load_foreign_modules_or_start_event_core():
    script = """
import sys
from alira.modules.agent.src.core.graph import run_generation
from alira.kernel.comlink import bus
assert not bus.get_event_runtime_status().initialized
assert not any(name.startswith(('alira.modules.tool', 'alira.modules.database')) for name in sys.modules)
"""
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)


async def test_delegated_role_and_stream_use_the_native_sdk(run, monkeypatch):
    import httpx

    from tests.modules.agent.src.sdk.test_bot_protocols import install_sdk, wire

    requests = []

    def provider(request):
        requests.append(request)
        return httpx.Response(
            200, text=wire("openai_responses"), headers={"content-type": "text/event-stream"},
        )

    install_sdk(monkeypatch, "openai_responses", provider)
    context = run.loop_parameter["context"]
    context["role_definition"] = {"name": "Reviewer", "definition": "Review only."}
    context["goal"] = "Check the patch"
    context["todos"] = [{"status": "pending", "content": "Inspect changes"}]
    result = await run_generation(GenerationRunRequest(run))
    assert len(requests) == 1
    assert b"Review only." in requests[0].content
    assert b"Check the patch" in requests[0].content
    assert b"Inspect changes" in requests[0].content
    assert run.generation_id.encode() not in requests[0].content
    assert result.response.content[0].text == "hello"
    assert result.response.content[0].item.id == "m"
    assert [m.role for m in result.messages] == ["user", "assistant"]
    assert run.stream_pipe.get_nowait().llm_call == 1


async def test_no_retry_after_stream_output(run, generate):
    from my_llm import ResponseFailedError

    async def broken():
        yield MessageEvent(type="delta", field="text", value="partial")
        raise ResponseFailedError("overflow", details={"code": "context_length_exceeded"})

    run.loop_parameter["config"]["max_llm_retries"] = 2
    stream = model_stream(answer())
    stream.__aiter__.side_effect = broken
    generate.return_value = stream
    with pytest.raises(ResponseFailedError):
        await run_generation(GenerationRunRequest(run))
    generate.assert_awaited_once()
    stream.__aexit__.assert_awaited_once()
    assert run.stream_pipe.get_nowait().event.value == "partial"
    assert run.stream_pipe.get_nowait() is None
    assert run.status == "aborted"
