"""Generation preparation, conversation caching and history event contracts."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import bus, get_request, set_result
from alira.modules.agent.src.manager.generation_manager import GenerationManager
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    ContextLoadMessagesResponse,
)
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import key
from alira.modules.agent.src.shared.model.message import AliraUserMessage, TextContent

pytestmark = pytest.mark.usefixtures("agent_sources")


@pytest.fixture
def manager():
    return GenerationManager()


async def test_new_contexts_have_independent_runtime_state(manager, config):
    first = await manager.create_generation(config=config)
    second = await manager.create_generation(config=config)
    first.loop_parameter["context"]["messages"].append(AliraUserMessage(content=[]))
    first.loop_parameter["runtime"]["errors"].append(ValueError("first only"))
    await first.stream_pipe.put("first only")
    assert first.generation_id != second.generation_id
    assert second.loop_parameter["context"]["messages"] == []
    assert second.loop_parameter["runtime"]["errors"] == []
    assert second.stream_pipe.empty()


@pytest.mark.parametrize("input_kind", ["none", "single", "list"])
async def test_no_identity_creates_pending_context_without_loading_history(
    manager, config, input_kind
):
    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def unexpected_history(event):
        pytest.fail("A generation without identity must not load persisted history.")

    message = AliraUserMessage(content=[TextContent("input")])
    inputs = (
        None
        if input_kind == "none"
        else message
        if input_kind == "single"
        else [message]
    )
    generation = await manager.create_generation(inputs=inputs, config=config)
    assert isinstance(generation, Generation)
    assert generation.status == "pending"
    assert generation.identity is None
    assert generation.loop_parameter["identity"] is None
    assert generation.loop_parameter["config"] is config
    assert generation.loop_parameter["context"] == {
        "goal": None,
        "role_definition": None,
        "sandbox": None,
        "todos": None,
        "skills": None,
        "messages": [] if inputs is None else [message],
        "tool_calls": None,
    }
    assert generation.loop_parameter["runtime"] == {
        "llm_calls": 0,
        "errors": [],
        "retries": 0,
    }
    assert generation.stream_pipe.empty()
    assert not manager.generation_cache


@pytest.mark.parametrize("has_history", [False, True])
async def test_history_accepts_empty_results_and_preserves_inputs(
    manager, identity, config, has_history
):
    history = (
        [AliraUserMessage(content=[TextContent("history")])] if has_history else []
    )
    inputs = [AliraUserMessage(content=[TextContent("input")])]
    original = list(inputs)
    received = []

    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def load(event):
        assert event.event_name == "agent.context.load.messages"
        received.append(get_request(event))
        set_result(event, ContextLoadMessagesResponse(history))

    generation = await manager.create_generation(
        inputs=inputs,
        identity=identity,
        config=config,
        previous_response_id="branch",
    )

    assert inputs == original
    assert generation.status == "pending"
    assert generation.identity is identity
    assert generation.loop_parameter["context"]["messages"] == history + inputs
    assert generation.loop_parameter["context"]["messages"] is not inputs
    assert manager.generation_cache[key(identity)] is generation
    assert len(received) == 1
    assert received[0].user_uid == identity["id"]
    assert received[0].conversation_uid == identity["conversation_uid"]
    assert received[0].platform == identity["platform"]
    assert received[0].previous_response_id == "branch"


async def test_history_failure_preserves_subscriber_diagnostics(manager, identity, config):
    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def load(event):
        raise ValueError("storage unavailable")

    with pytest.raises(RuntimeError, match="storage unavailable"):
        await manager.create_generation(identity=identity, config=config)


async def test_missing_history_handler_is_reported(manager, identity, config):
    with pytest.raises(RuntimeError, match="Failed to load messages"):
        await manager.create_generation(identity=identity, config=config)


async def test_cancelled_history_event_propagates_cancellation(
    manager, identity, config, monkeypatch
):
    monkeypatch.setattr(bus, "post_and_wait", AsyncMock(return_value=None))
    with pytest.raises(asyncio.CancelledError):
        await manager.create_generation(identity=identity, config=config)


async def test_suspended_generation_is_returned_without_config_or_history(
    manager, identity
):
    generation = Generation(identity=identity, status="suspended")
    manager.generation_cache[key(identity)] = generation
    assert await manager.create_generation(identity=identity, unsuspend=True) is generation
    assert generation.status == "pending"


@pytest.mark.parametrize(
    "previous_status", [None, "pending", "running", "suspended", "finished", "aborted"]
)
async def test_new_context_replaces_cache_without_starting_or_changing_existing_work(
    manager, identity, config, previous_status
):
    previous = (
        Generation(identity=identity, status=previous_status)
        if previous_status
        else None
    )
    if previous is not None:
        manager.generation_cache[key(identity)] = previous

    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def load(event):
        set_result(event, ContextLoadMessagesResponse([]))

    generation = await manager.create_generation(
        identity=identity,
        config=config,
        unsuspend=previous_status != "suspended",
    )
    assert generation is not previous
    assert generation.status == "pending"
    assert manager.generation_cache[key(identity)] is generation
    if previous is not None:
        assert previous.status == previous_status


async def test_new_generation_requires_config(manager):
    with pytest.raises(RuntimeError, match="config can not be empty"):
        await manager.create_generation()
