"""Agent context persistence and general store requests use real bus events."""

import asyncio
from importlib import import_module
from pathlib import Path

import pytest

from alira.kernel.comlink import ReqRespDTO, bus, get_request, get_result, set_request
from alira.kernel.module import BaseModule
from alira.modules.agent.src.agent_host import AgentHost
from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraUserMessage,
    TextContent,
)
from alira.modules.database.src.database_host import DatabaseHost
from alira.modules.database.src.manager import StoreManager
from alira.modules.database.src.shared.events import DATABASE_QUERY
from alira.modules.tool.src.mcp.mcp_tool_manager import MCPToolManager
from alira.shared.type import ModuleNotLoadedError


@pytest.fixture(autouse=True)
def module_sources(module_manager_factory, monkeypatch):
    source = Path(__file__).resolve()
    manager = module_manager_factory(source.parents[4] / "src/alira/modules")
    for name in ("agent", "database", "tool"):
        manager.register(BaseModule(name, "1"))
    manager._registry.register(BaseModule("caller", "1"), directory=source.parent)
    monkeypatch.setattr(import_module("alira.kernel.comlink.bus"), "module_manager", manager)


@pytest.fixture
async def host(tmp_path):
    store = StoreManager(
        db_path=tmp_path / "host.sqlite3", cache_path=tmp_path / "cache.json",
    )
    host = DatabaseHost(store)
    try:
        yield host
    finally:
        await host.stop()


async def query(action, payload):
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request={"action": action, "payload": payload}),
        time_out=2,
    )
    return get_result(event)


@pytest.fixture
async def identity(host):
    await host.start()
    created = await query("create_user", {"user_name": "host-user"})
    user = created["messages"]
    conversation = await query("create_conversation", {"user_uid": user["user_uid"]})
    return {
        "id": user["user_uid"], "name": user["user_name"], "platform": "test",
        "conversation_uid": conversation["messages"]["conversation_uid"],
    }


def message(node, parent="-"):
    return AliraUserMessage(node_id=node, parent_id=parent, content=[TextContent(node)])


async def history(identity, selection=None):
    generation = await AgentHost._new_for_tests().create_generation(
        identity=identity, config={"sandbox": None}, previous_response_id=selection,
    )
    return generation.loop_parameter["context"]["messages"]


async def test_agent_save_load_and_separate_compression_preserve_inputs(host, identity):
    agent = AgentHost._new_for_tests()
    assert await history(identity) == []
    rows = [message(f"msg-{index}", f"msg-{index - 1}" if index > 1 else "-") for index in range(1, 5)]
    before = [row.to_record() for row in rows]
    assert await agent.save_messages(rows, identity) == 4
    summary = AliraCompressedMessage(
        node_id="summary", parent_id="msg-2", content=[TextContent("summary")],
    )
    assert await agent.save_messages([summary], identity) == 1
    loaded = await history(identity, "msg-4")
    assert [row.node_id for row in loaded] == ["msg-1", "msg-2", "summary", "msg-3", "msg-4"]
    assert isinstance(loaded[2], AliraCompressedMessage)
    assert [row.to_record() for row in rows] == before
    assert summary.parent_id == "msg-2"
    scope = {"user_uid": identity["id"], "conversation_uid": identity["conversation_uid"]}
    main = (await query("list_messages", {**scope, "current_node_id": "msg-4"}))["messages"]
    assert main["current_chain"] == ["msg-1", "msg-2", "summary", "msg-3", "msg-4"]
    summaries = (await query("list_compressed_contexts", scope))["messages"]
    assert summaries[0]["last_node_id"] == "msg-2"
    chain = await query("get_branch_chain", scope)
    assert chain["messages"] == ["msg-1", "msg-2", "msg-3", "msg-4"]


async def test_request_plugins_can_edit_messages_and_replace_the_save_delta(host, identity):
    original = message("original")

    @bus.subscribe("context.save.messages", module="agent", priority=10)
    async def plugin(event):
        request = get_request(event)
        request["messages"][0].node_id = "edited"
        request["messages"][0].content[0].text = "plugin content"
        set_request(event, {
            **request, "messages": [*request["messages"], message("added", "edited")],
        })

    saved = await AgentHost._new_for_tests().save_messages([original], identity)
    assert saved == 2
    assert original.node_id == "edited"
    assert original.content[0].text == "plugin content"
    loaded = await history(identity)
    assert [row.node_id for row in loaded] == ["edited", "added"]
    assert loaded[0].content[0].text == "plugin content"


async def test_agent_branch_selection_does_not_load_other_branch_summaries(host, identity):
    agent = AgentHost._new_for_tests()
    await agent.save_messages([message("root"), message("left", "root"), message("right", "root")], identity)
    await agent.save_messages([AliraCompressedMessage(node_id="summary-left", parent_id="left")], identity)
    assert [row.node_id for row in await history(identity, "left")] == ["root", "left", "summary-left"]
    assert [row.node_id for row in await history(identity, "right")] == ["root", "right"]


async def test_save_acknowledges_empty_delta_and_reports_partially_committed_failure(host, identity):
    agent = AgentHost._new_for_tests()
    assert await agent.save_messages([], identity) == 0
    first = message("first")
    invalid = AliraCompressedMessage(node_id="summary", parent_id="missing")
    with pytest.raises(RuntimeError, match="constraint violation"):
        await agent.save_messages([first, invalid], identity)
    assert [row.node_id for row in await history(identity)] == ["first"]


async def test_context_load_exposes_store_failure_instead_of_empty_history(host, identity, monkeypatch):
    original = host._store.query

    async def fail(action, payload):
        if action == "list_messages":
            return {"success": False, "code": 3002, "messages": "Database operation failed."}
        return await original(action, payload)

    monkeypatch.setattr(host._store, "query", fail)
    with pytest.raises(RuntimeError, match="Database operation failed"):
        await history(identity)


async def test_general_requests_keep_business_codes_and_tool_metadata_uses_events(host, identity):
    result = await query("verify_user", {"user_uid": "missing"})
    assert result["success"] is True and result["code"] == 2001
    assert (await query("unknown", {}))["code"] == 1002
    created = await query("create_mcp_server", {
        "mcp_name": "test-server", "transport": "stdio", "endpoint": None,
        "config": {"command": "test"},
    })
    assert created["code"] == 0
    rows = await MCPToolManager().get_mcp_meta()
    assert len(rows) == 1 and rows[0]["mcp_name"] == "test-server"
    await host.stop()
    with pytest.raises(ModuleNotLoadedError, match="database"):
        await MCPToolManager().get_mcp_meta()


async def test_registration_is_idempotent_and_shutdown_unregisters_before_draining(host, identity, monkeypatch):
    await host.stop()
    entered = asyncio.Event()
    release = asyncio.Event()
    original = host.load_messages

    async def blocked(**kwargs):
        entered.set()
        await release.wait()
        return await original(**kwargs)

    monkeypatch.setattr(host, "load_messages", blocked)
    await host.start()
    await host.start()
    pending = asyncio.create_task(history(identity))
    await asyncio.wait_for(entered.wait(), timeout=2)
    stopping = asyncio.create_task(host.stop())
    try:
        await asyncio.sleep(0)
        assert not host.is_running
        assert host._store.is_running
        assert not stopping.done()
        assert not bus.is_registered("context.load.messages", module="database")
        assert not bus.is_registered("context.save.messages", module="database")
        assert not bus.is_registered("store.query", module="database")
    finally:
        release.set()
        await pending
        await stopping
    assert host._store._state is None
    await host.stop()
    assert await query("list_all_user", {}) is None
    assert host._store._state is None


async def test_partial_registration_failure_removes_only_acquired_handlers_and_closes_store(host):
    async def existing(event):
        pass

    # Emulate an existing registration owned by database, rather than caller.
    source = Path(__file__).resolve().parents[4] / "src/alira/modules/database/main.py"
    exec(compile(
        "bus.subscribe('collision', module='*', name='context.save.messages', exist_ok=False)(existing)",
        str(source), "exec",
    ), {"bus": bus, "existing": existing})
    with pytest.raises(Exception, match="database.context.save.messages"):
        await host.start()
    assert bus.is_registered("context.load.messages", module="database")
    await host.stop()
    assert not bus.is_registered("context.load.messages", module="database")
    assert bus.is_registered("context.save.messages", module="database")
    assert host._store._state is None


async def test_captured_request_entering_after_shutdown_cannot_restart_storage(host, identity):
    entered = asyncio.Event()
    release = asyncio.Event()

    @bus.subscribe(
        "context.load.messages", module="agent", name="test.before-database",
        priority=1000,
    )
    async def gate(event):
        entered.set()
        await release.wait()

    pending = asyncio.create_task(history(identity))
    try:
        await asyncio.wait_for(entered.wait(), timeout=2)
        await host.stop()
        assert host._store._state is None
    finally:
        release.set()
    with pytest.raises(RuntimeError, match="unavailable"):
        await pending
    assert host._store._state is None
