"""Provider recovery must not replay tools, visible output or persisted input."""

from unittest.mock import AsyncMock

import pytest
from my_llm import (
    AssistantMessage, FunctionTool, MyLLM, ResponseFailedError, TextContent, ToolCall, Usage,
)

from alira.kernel.comlink import bus, set_result
from alira.modules.agent.src.core.graph import run_generation
from alira.modules.agent.src.manager.generation_manager import GenerationManager
from alira.modules.agent.src.shared.events import (
    AGENT_LOOP_TOOLS, GenerationRunRequest, LoopToolsResponse,
)
from alira.modules.agent.src.shared.model.loop import LoopLimitError
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage, AliraCompressedMessage, AliraToolMessage, AliraUserMessage,
)

pytestmark = pytest.mark.usefixtures("agent_sources")


@pytest.fixture
async def prepared(config, monkeypatch):
    config.update(models_provider="openai", model_name="gpt-5.4", compress_rate=1.0)
    generation = await GenerationManager().create_generation(
        inputs=[
            AliraUserMessage(content=[TextContent("old")]),
            AliraAssistantMessage(content=[TextContent("previous reply")]),
            AliraUserMessage(content=[TextContent("current")]),
        ],
        config=config,
    )
    generate = AsyncMock()
    compress = AsyncMock(return_value=AssistantMessage(
        "assistant", [TextContent('{"context":"old turn"}')],
    ))
    monkeypatch.setattr(MyLLM, "generate", generate)
    monkeypatch.setattr(MyLLM, "generate_json", compress)
    return GenerationRunRequest(generation, stream=False), generate, compress


async def test_overflow_uses_structured_summary_without_a_usage_estimate(prepared):
    request, generate, compress = prepared
    error = ResponseFailedError("overflow", details={"code": "context_length_exceeded"})
    generate.side_effect = [error, AssistantMessage("assistant", [TextContent("ok")])]
    result = await run_generation(request)
    assert result.llm_calls == 1
    assert result.generation.loop_parameter["runtime"] == {
        "errors": [error], "retries": 1, "llm_calls": 1,
    }
    compress.assert_awaited_once()
    assert compress.await_args.kwargs["tools"] == []
    summary, current, reply = result.messages
    assert isinstance(summary, AliraCompressedMessage)
    assert current.content == [TextContent("current")]
    assert generate.await_args.kwargs["messages"] == [summary, current]
    assert reply.content == [TextContent("ok")]


@pytest.mark.parametrize("disabled", ["compress_trigger", "compress_rate", "max_llm_retries"])
async def test_disabled_recovery_preserves_the_original_error(prepared, disabled):
    request, generate, compress = prepared
    request.generation.loop_parameter["config"][disabled] = 0
    error = ResponseFailedError("overflow", details={"code": "context_length_exceeded"})
    generate.side_effect = error
    with pytest.raises(ResponseFailedError) as failure:
        await run_generation(request)
    assert failure.value is error
    assert request.generation.status == "aborted"
    generate.assert_awaited_once()
    compress.assert_not_awaited()


async def test_overflow_with_no_safe_prefix_stops_after_one_compression(prepared):
    request, generate, compress = prepared
    generate.side_effect = ResponseFailedError("overflow", details={"code": "context_length_exceeded"})
    with pytest.raises(ResponseFailedError):
        await run_generation(request)
    assert request.generation.status == "aborted"
    assert generate.await_count == 2
    compress.assert_awaited_once()


async def test_compression_failure_does_not_retry_the_model(prepared):
    request, generate, compress = prepared
    generate.side_effect = ResponseFailedError("overflow", details={"code": "context_length_exceeded"})
    compress.side_effect = ValueError("invalid summary")
    with pytest.raises(ValueError, match="invalid summary"):
        await run_generation(request)
    generate.assert_awaited_once()
    assert request.generation.status == "aborted"


async def test_empty_replies_stop_at_retry_budget(prepared):
    request, generate, compress = prepared
    generate.return_value = AssistantMessage("assistant", [])
    with pytest.raises(ValueError, match="Empty assistant"):
        await run_generation(request)
    assert request.generation.status == "aborted"
    assert generate.await_count == 3
    compress.assert_not_awaited()


@pytest.mark.parametrize("used", [30, 100])
async def test_output_budget_is_shared_across_model_calls(prepared, used):
    request, generate, _ = prepared
    request.tools = [FunctionTool("test")]
    generate.side_effect = [
        AssistantMessage("assistant", [ToolCall("id", "test", {})], usage=Usage(output=used)),
        AssistantMessage("assistant", [TextContent("ok")]),
    ]

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def execute(event):
        set_result(event, LoopToolsResponse([AliraToolMessage(call_id="id")]))

    if used == 100:
        with pytest.raises(LoopLimitError) as failure:
            await run_generation(request)
        assert failure.value.result.messages[-1].call_id == "id"
        generate.assert_awaited_once()
    else:
        await run_generation(request)
        assert [call.kwargs["max_tokens"] for call in generate.await_args_list] == [100, 70]
