"""Generation request binding and context loading over the real module bus."""

import asyncio
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import ReqRespDTO, bus, get_request, get_result
from alira.modules.agent.main import AgentModule
from alira.modules.agent.src.shared.events import (
    AGENT_GENERATION_CREATE,
    GenerationCreateRequest,
)
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.identity import key

pytestmark = pytest.mark.usefixtures("agent_sources")


@pytest.fixture
async def host(agent_module, monkeypatch):
    from alira.modules.agent.src import agent_host as host_module

    instance = host_module.AgentHost._new_for_tests()
    monkeypatch.setattr(host_module, "AgentHost", lambda: instance)
    yield instance
    await agent_module.shutdown()


@pytest.fixture
def agent_module():
    return AgentModule("agent", "1")


def test_import_does_not_register_handlers_or_create_a_graph():
    script = """
import sys
from alira.kernel.comlink import bus
assert not bus.get_event_runtime_status().initialized
from alira.modules.agent.src.agent_host import AgentHost
from alira.modules.agent.src.core.graph import run_generation
from alira.modules.agent.src.core.bot import AliraBot
AgentHost._new_for_tests()
assert not bus.get_event_runtime_status().initialized
assert callable(run_generation)
assert 'alira.modules.agent.src.core.loop.agent_loop' not in sys.modules
"""
    subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )


async def test_bound_creation_handler_returns_result_and_can_restart(host, agent_module, identity):
    generation = Generation(identity=identity)
    host._generation_manager.generation_cache[key(identity)] = generation
    options = GenerationCreateRequest(identity=identity, unsuspend=True)

    for _ in range(2):
        generation.transition_to("running")
        generation.transition_to("suspended")
        await agent_module.startup()
        await agent_module.startup()
        event = await bus.post_and_wait(
            event_name=AGENT_GENERATION_CREATE,
            context=ReqRespDTO(request=options),
            time_out=1,
        )
        assert not event.has_error
        assert event.event_name == "caller.generation.create"
        assert get_result(event).generation is generation
        assert generation.status == "pending"
        assert get_request(event) is options
        await agent_module.shutdown()
        await agent_module.shutdown()
        assert not bus.is_registered(host.handle_generation_create)

    assert generation.status == "pending"


async def test_shutdown_waits_for_generation_creation(host, agent_module, monkeypatch):
    entered = asyncio.Event()
    release = asyncio.Event()
    generation = Generation()

    async def blocked(**kwargs):
        entered.set()
        await release.wait()
        return generation

    monkeypatch.setattr(host._generation_manager, "create_generation", blocked)
    assert not bus.is_registered(host.handle_generation_create)
    await agent_module.startup()
    pending = asyncio.create_task(bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE,
        context=ReqRespDTO(request=GenerationCreateRequest()), time_out=2,
    ))
    await asyncio.wait_for(entered.wait(), timeout=1)
    stopping = asyncio.create_task(agent_module.shutdown())
    try:
        await asyncio.sleep(0)
        assert not bus.is_registered(host.handle_generation_create)
        assert host.is_running
        assert not stopping.done()
    finally:
        release.set()
        event = await pending
        await stopping
    assert get_result(event).generation is generation
    assert not host.is_running


async def test_creation_handler_exposes_failures(host, agent_module, monkeypatch):
    monkeypatch.setattr(
        host._generation_manager, "create_generation", AsyncMock(side_effect=ValueError("bad config"))
    )
    await agent_module.startup()
    event = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE, context=ReqRespDTO(request=GenerationCreateRequest()), time_out=1
    )
    assert event.has_error
    assert event.error_stack[0].message == "bad config"


async def test_creation_event_returns_prepared_context_and_keeps_request(host, agent_module, config):
    await agent_module.startup()
    request = GenerationCreateRequest(config=config)
    event = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE,
        context=ReqRespDTO(request=request),
        time_out=1,
    )
    generation = get_result(event).generation
    assert isinstance(generation, Generation)
    assert generation.status == "pending"
    assert generation.loop_parameter["config"] is config
    assert get_request(event) is request


async def test_shutdown_drains_a_running_graph(host, agent_module, config, monkeypatch):
    from my_llm import AssistantMessage, MyLLM, TextContent

    from alira.modules.agent.src.shared.events import AGENT_GENERATION_RUN, GenerationRunRequest
    from alira.modules.agent.src.shared.model.message import AliraUserMessage

    entered, release = asyncio.Event(), asyncio.Event()

    async def generate(self, **kwargs):
        entered.set()
        await release.wait()
        return AssistantMessage("assistant", [TextContent("done")])

    monkeypatch.setattr(MyLLM, "generate", generate)
    config.update(models_provider="openai", model_name="gpt-5.4")
    await agent_module.startup()
    creation = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE,
        context=ReqRespDTO(request=GenerationCreateRequest(
            inputs=AliraUserMessage(content=[TextContent("hi")]), config=config,
        )),
    )
    generation = get_result(creation).generation
    request = GenerationRunRequest(generation, stream=False)
    pending = asyncio.create_task(bus.post_and_wait(
        event_name=AGENT_GENERATION_RUN, context=ReqRespDTO(request=request), time_out=5,
    ))
    await asyncio.wait_for(entered.wait(), 2)
    stopping = asyncio.create_task(agent_module.shutdown())
    try:
        await asyncio.sleep(0)
        assert not bus.is_registered(host.handle_generation_run)
        assert generation.status == "running"
        assert not stopping.done()
    finally:
        release.set()
        event = await pending
        await stopping

    assert get_request(event) is request
    assert get_result(event).result.generation is generation
    assert generation.status == "finished"
    assert not host.is_running
