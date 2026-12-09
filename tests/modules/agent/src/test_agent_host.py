"""Generation request binding and context loading over the real module bus."""

import asyncio
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import ReqRespDTO, bus, get_request, get_result, set_result
from alira.kernel.module import BaseModule
from alira.modules.agent.src.agent_host import AgentHost
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    AGENT_GENERATION_CREATE,
)
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import key
from alira.modules.agent.src.shared.model.message import AliraUserMessage, TextContent


@pytest.fixture(autouse=True)
def module_sources(module_manager_factory, monkeypatch):
    source = Path(__file__).resolve()
    manager = module_manager_factory(source.parents[4] / "src/alira/modules")
    manager.register(BaseModule("agent", "1"))
    manager._registry.register(BaseModule("caller", "1"), directory=source.parent)
    monkeypatch.setattr(
        import_module("alira.kernel.comlink.bus"), "module_manager", manager
    )


@pytest.fixture
def host():
    instance = AgentHost._new_for_tests()
    yield instance
    instance.stop()


@pytest.fixture
def identity():
    return {
        "id": "user",
        "name": "User",
        "platform": "test",
        "conversation_uid": "conv",
    }


@pytest.fixture
def config():
    return {
        "models_provider": "test",
        "model_name": "test",
        "api_key": "test",
        "sandbox": None,
        "enable_think": False,
        "compress_trigger": 0.8,
        "compress_rate": 0.5,
        "max_llm_calls": 32,
        "max_llm_retries": 2,
        "max_output_tokens": 100,
    }


def test_import_does_not_register_handlers_or_load_inactive_loop():
    script = """
import sys
from alira.kernel.comlink import bus
assert not bus.get_event_runtime_status().initialized
from alira.modules.agent.src.agent_host import AgentHost
from alira.modules.agent.src.core import context, loop
from alira.modules.agent.src.core.bot import AliraBot
AgentHost._new_for_tests()
assert not bus.get_event_runtime_status().initialized
assert not hasattr(loop, 'AgentLoop')
assert 'alira.modules.agent.src.core.loop.agent_loop' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )


async def test_bound_creation_handler_returns_result_and_can_restart(host, identity):
    generation = Generation(identity=identity)
    host.generation_cache[key(identity)] = generation
    options = {"identity": identity, "unsuspend": True}

    for _ in range(2):
        generation.transition_to("running")
        generation.transition_to("suspended")
        host.start()
        host.start()
        event = await bus.post_and_wait(
            event_name=AGENT_GENERATION_CREATE,
            context=ReqRespDTO(request=options),
            time_out=1,
        )
        assert not event.has_error
        assert event.event_name == "caller.generation.create"
        assert get_result(event) is generation
        assert generation.status == "pending"
        assert get_request(event) is options
        host.stop()
        host.stop()
        assert not bus.is_registered("generation.create", module="agent")

    assert generation.status == "pending"


async def test_creation_handler_exposes_failures(host, monkeypatch):
    monkeypatch.setattr(
        host, "create_generation", AsyncMock(side_effect=ValueError("bad config"))
    )
    host.start()
    event = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE, context=ReqRespDTO(request={}), time_out=1
    )
    assert event.has_error
    assert event.error_stack[0].message == "bad config"


async def test_creation_event_returns_prepared_context_and_keeps_request(host, config):
    host.start()
    request = {"config": config}
    event = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE,
        context=ReqRespDTO(request=request),
        time_out=1,
    )
    generation = get_result(event)
    assert isinstance(generation, Generation)
    assert generation.status == "pending"
    assert generation.loop_parameter["config"] is config
    assert get_request(event) is request


async def test_new_contexts_have_independent_runtime_state(host, config):
    first = await host.create_generation(config=config)
    second = await host.create_generation(config=config)
    first.loop_parameter["context"]["messages"].append(AliraUserMessage(content=[]))
    first.loop_parameter["runtime"]["errors"].append(ValueError("first only"))
    await first.stream_pipe.put("first only")
    assert first.generation_id != second.generation_id
    assert second.loop_parameter["context"]["messages"] == []
    assert second.loop_parameter["runtime"]["errors"] == []
    assert second.stream_pipe.empty()


@pytest.mark.parametrize("input_kind", ["none", "single", "list"])
async def test_no_identity_creates_pending_context_without_loading_history(
    host, config, input_kind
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
    generation = await host.create_generation(inputs=inputs, config=config)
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
    assert not host.generation_cache


@pytest.mark.parametrize("has_history", [False, True])
async def test_history_accepts_empty_results_and_preserves_inputs(
    host, identity, config, has_history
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
        set_result(event, history)

    generation = await host.create_generation(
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
    assert host.generation_cache[key(identity)] is generation
    assert received == [
        {
            "user_uid": identity["id"],
            "conversation_uid": identity["conversation_uid"],
            "platform": identity["platform"],
            "previous_response_id": "branch",
        }
    ]


async def test_history_failure_preserves_subscriber_diagnostics(host, identity, config):
    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def load(event):
        raise ValueError("storage unavailable")

    with pytest.raises(RuntimeError, match="storage unavailable"):
        await host.create_generation(identity=identity, config=config)


async def test_missing_history_handler_is_reported(host, identity, config):
    with pytest.raises(RuntimeError, match="Failed to load messages"):
        await host.create_generation(identity=identity, config=config)


async def test_cancelled_history_event_propagates_cancellation(
    host, identity, config, monkeypatch
):
    monkeypatch.setattr(bus, "post_and_wait", AsyncMock(return_value=None))
    with pytest.raises(asyncio.CancelledError):
        await host.create_generation(identity=identity, config=config)


async def test_suspended_generation_is_returned_without_config_or_history(
    host, identity
):
    generation = Generation(identity=identity, status="suspended")
    host.generation_cache[key(identity)] = generation
    assert await host.create_generation(identity=identity, unsuspend=True) is generation
    assert generation.status == "pending"


@pytest.mark.parametrize(
    "previous_status", [None, "pending", "running", "suspended", "finished", "aborted"]
)
async def test_new_context_replaces_cache_without_starting_or_changing_existing_work(
    host, identity, config, previous_status
):
    previous = (
        Generation(identity=identity, status=previous_status)
        if previous_status
        else None
    )
    if previous is not None:
        host.generation_cache[key(identity)] = previous

    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def load(event):
        set_result(event, [])

    generation = await host.create_generation(
        identity=identity,
        config=config,
        unsuspend=previous_status != "suspended",
    )
    assert generation is not previous
    assert generation.status == "pending"
    assert host.generation_cache[key(identity)] is generation
    if previous is not None:
        assert previous.status == previous_status


async def test_new_generation_requires_config(host):
    with pytest.raises(RuntimeError, match="config can not be empty"):
        await host.create_generation()
