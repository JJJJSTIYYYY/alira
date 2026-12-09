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
    generation = Generation(identity=identity, status="suspended")
    host.generation_cache[key(identity)] = generation
    options = {"identity": identity, "unsuspend": True}

    for _ in range(2):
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
        assert get_request(event) is options
        host.stop()
        host.stop()
        assert not bus.is_registered("agent.generation.create")

    assert generation.status == "suspended"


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


async def test_no_identity_skips_history_and_reaches_unimplemented_creation(
    host, config
):
    @bus.subscribe(AGENT_CONTEXT_LOAD_MESSAGES, module="agent")
    async def unexpected_history(event):
        pytest.fail("A generation without identity must not load persisted history.")

    with pytest.raises(NotImplementedError, match="New generation creation"):
        await host.create_generation(config=config)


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

    with pytest.raises(NotImplementedError, match="New generation creation"):
        await host.create_generation(
            inputs=inputs,
            identity=identity,
            config=config,
            previous_response_id="branch",
        )

    assert inputs == original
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
    assert generation.status == "suspended"


async def test_new_generation_requires_config(host):
    with pytest.raises(RuntimeError, match="config can not be empty"):
        await host.create_generation()
