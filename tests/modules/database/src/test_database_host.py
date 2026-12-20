"""Agent context persistence and general store requests use real bus events."""

import asyncio
from dataclasses import replace
from pathlib import Path

import apixis
import pytest

from alira.kernel.comlink import (
    ReqRespDTO,
    bus,
    get_request,
    get_result,
    set_request,
)
from alira.modules.agent.src.helper.message_helper import save_messages
from alira.modules.agent.src.manager.generation_manager import GenerationManager
from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraUserMessage,
    TextContent,
)
from alira.modules.database.main import DatabaseModule
from alira.modules.database.src.manager import StoreManager
from alira.modules.database.src.shared.events import (
    DATABASE_QUERY,
    DatabaseQueryRequest,
)
from alira.modules.tool.src.mcp.mcp_tool_manager import MCPToolManager
from alira.shared.type import ModuleNotLoadedError


@pytest.fixture(autouse=True)
def module_sources(comlink_test_sources):
    comlink_test_sources(Path(__file__).resolve().parent, "caller")


@pytest.fixture
async def host(tmp_path, database_module, monkeypatch):
    store = StoreManager(
        db_path=tmp_path / "host.sqlite3",
    )
    from alira.modules.database.src import database_host as host_module

    host = host_module.DatabaseHost(store)
    monkeypatch.setattr(host_module, "DatabaseHost", lambda: host)
    try:
        yield host
    finally:
        await database_module.shutdown()


async def query(action, payload):
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request=DatabaseQueryRequest(action, payload)),
        time_out=2,
    )
    response = get_result(event)
    if response is None:
        return None
    return {
        "success": response.success,
        "code": response.code,
        "messages": response.messages,
    }


@pytest.fixture
def database_module():
    return DatabaseModule("database", "1")


@pytest.fixture
async def identity(host, database_module):
    await database_module.startup()
    created = await query(
        "account.create_user", {"user_name": "host-user", "password": "test-password"}
    )
    user = created["messages"]
    conversation = await query(
        "account.create_conversation", {"user_uid": user["user_uid"]}
    )
    return {
        "id": user["user_uid"],
        "name": user["user_name"],
        "platform": "test",
        "conversation_uid": conversation["messages"]["conversation_uid"],
    }


def message(node, parent="-"):
    return AliraUserMessage(node_id=node, parent_id=parent, content=[TextContent(node)])


async def history(identity, selection=None):
    generation = await GenerationManager().create_generation(
        identity=identity,
        config={"sandbox": None},
        previous_response_id=selection,
    )
    return generation.loop_parameter["context"]["messages"]


async def test_agent_save_load_and_separate_compression_preserve_inputs(host, identity):
    assert await history(identity) == []
    rows = [
        message("msg-1"),
        message("msg-2", "msg-1"),
        message("msg-3", "summary"),
        message("msg-4", "msg-3"),
    ]
    before = [row.to_record() for row in rows]
    await save_messages(rows[:2], identity)
    assert [row.node_id for row in await history(identity)] == ["msg-1", "msg-2"]
    summary = AliraCompressedMessage(
        node_id="summary",
        parent_id="msg-2",
        content=[TextContent("summary")],
    )
    await save_messages([summary], identity)
    await save_messages(rows[2:], identity)
    loaded = await history(identity, "msg-4")
    assert [row.node_id for row in loaded] == [
        "msg-1",
        "msg-2",
        "summary",
        "msg-3",
        "msg-4",
    ]
    assert isinstance(loaded[2], AliraCompressedMessage)
    assert [row.to_record() for row in rows] == before
    assert summary.parent_id == "msg-2"
    scope = {
        "user_uid": identity["id"],
        "conversation_uid": identity["conversation_uid"],
    }
    main = (
        await query("context.list_messages", {**scope, "current_node_id": "msg-4"})
    )["messages"]
    assert main["current_chain"] == ["msg-1", "msg-2", "summary", "msg-3", "msg-4"]
    summaries = (await query("context.list_compressed_contexts", scope))["messages"]
    assert summaries[0]["node_id"] == "summary"
    assert summaries[0]["parent_id"] == "msg-2"
    assert "last_node_id" not in summaries[0]
    chain = await query("context.get_branch_chain", scope)
    assert chain["messages"] == ["msg-1", "msg-2", "summary", "msg-3", "msg-4"]


async def test_request_plugins_can_edit_messages_and_replace_the_save_delta(
    host, identity
):
    original = message("original")

    @bus.subscribe("context.save.messages", module="agent", priority=10)
    async def plugin(event):
        request = get_request(event)
        request.messages[0].node_id = "edited"
        request.messages[0].content[0].text = "plugin content"
        set_request(
            event,
            replace(
                request,
                messages=[*request.messages, message("added", "edited")],
            ),
        )

    await save_messages([original], identity)
    assert original.node_id == "edited"
    assert original.content[0].text == "plugin content"
    loaded = await history(identity)
    assert [row.node_id for row in loaded] == ["edited", "added"]
    assert loaded[0].content[0].text == "plugin content"


async def test_agent_branch_selection_does_not_load_other_branch_summaries(
    host, identity
):
    await save_messages(
        [message("root"), message("left", "root"), message("right", "root")], identity
    )
    await save_messages(
        [AliraCompressedMessage(node_id="summary-left", parent_id="left")], identity
    )
    assert [row.node_id for row in await history(identity, "left")] == [
        "root",
        "left",
    ]
    assert [row.node_id for row in await history(identity, "summary-left")] == [
        "root",
        "left",
        "summary-left",
    ]
    assert [row.node_id for row in await history(identity, "right")] == [
        "root",
        "right",
    ]


async def test_save_acknowledges_empty_delta_and_reports_partially_committed_failure(
    host, identity
):
    assert await save_messages([], identity) is None
    first = message("first")
    invalid = message("duplicate", "first")
    invalid.message_uid = first.message_uid
    with pytest.raises(RuntimeError, match="constraint violation"):
        await save_messages([first, invalid], identity)
    assert [row.node_id for row in await history(identity)] == ["first"]


async def test_compressed_nodes_do_not_require_an_existing_parent(host, identity):
    summary = AliraCompressedMessage(node_id="summary", parent_id="missing")
    await save_messages([summary], identity)

    loaded = await history(identity, "summary")
    assert len(loaded) == 1 and isinstance(loaded[0], AliraCompressedMessage)
    assert loaded[0].node_id == "summary"
    assert loaded[0].parent_id == "missing"


async def test_context_load_exposes_store_failure_instead_of_empty_history(
    host, identity, monkeypatch
):
    original = host._store.query

    async def fail(action, payload):
        if action == "context.list_messages":
            return {
                "success": False,
                "code": 3002,
                "messages": "Database operation failed.",
            }
        return await original(action, payload)

    monkeypatch.setattr(host._store, "query", fail)
    with pytest.raises(RuntimeError, match="Database operation failed"):
        await history(identity)


async def test_general_requests_keep_business_codes_and_tool_metadata_uses_events(
    host, database_module, identity
):
    result = await query("account.get_user", {"user_uid": "missing"})
    assert result["success"] is True and result["code"] == 2001
    assert (await query("unknown", {}))["code"] == 1002
    created = await query(
        "integration.create_mcp_server",
        {
            "mcp_name": "test-server",
            "transport": "stdio",
            "endpoint": None,
            "config": {"command": "test"},
        },
    )
    assert created["code"] == 0
    rows = await MCPToolManager().get_mcp_meta()
    assert len(rows) == 1 and rows[0]["mcp_name"] == "test-server"
    await database_module.shutdown()
    with pytest.raises(ModuleNotLoadedError, match="database"):
        await MCPToolManager().get_mcp_meta()


async def test_registration_is_idempotent_and_shutdown_unregisters_before_draining(
    host, database_module, identity, monkeypatch
):
    await database_module.shutdown()
    entered = asyncio.Event()
    release = asyncio.Event()
    original = host._store.query

    async def blocked(action, payload):
        if action == "context.list_messages":
            entered.set()
            await release.wait()
        return await original(action, payload)

    monkeypatch.setattr(host._store, "query", blocked)
    await database_module.startup()
    await database_module.startup()
    pending = asyncio.create_task(history(identity))
    await asyncio.wait_for(entered.wait(), timeout=2)
    stopping = asyncio.create_task(database_module.shutdown())
    try:
        await asyncio.sleep(0)
        assert host.is_running
        assert host._store.is_running
        assert not stopping.done()
        assert not bus.is_registered(host.handle_query)
        assert not (await database_module.health())["health"]
    finally:
        release.set()
        await pending
        await stopping
    assert host._store._state is None
    await database_module.shutdown()
    assert await query("account.list_all_user", {}) is None
    assert host._store._state is None


async def test_registration_failure_preserves_other_handlers_and_closes_store(
    host,
    database_module,
    monkeypatch,
):
    async def existing(event):
        pass

    apixis.subscribe(
        "*.collision",
        name="database.context.save.messages",
        group="database",
        exist_ok=False,
    )(existing)

    def fail_registration(target):
        assert target is host
        assert host._store.is_running
        raise RuntimeError("registration failed")

    monkeypatch.setattr(bus, "handle", fail_registration)
    with pytest.raises(RuntimeError, match="registration failed"):
        await database_module.startup()
    assert not bus.is_registered(host.handle_query)
    await database_module.shutdown()
    assert not bus.is_registered(host.handle_query)
    assert bus.is_registered("context.save.messages", module="database")
    assert host._store._state is None


@pytest.mark.parametrize("cancel_shutdown", [False, True])
async def test_shutdown_drains_captured_requests_before_closing_storage(
    host,
    database_module,
    identity,
    cancel_shutdown,
):
    entered = asyncio.Event()
    release = asyncio.Event()

    @bus.subscribe(
        "context.load.messages",
        module="agent",
        name="test.before-database",
        priority=1000,
    )
    async def gate(event):
        entered.set()
        await release.wait()

    pending = asyncio.create_task(history(identity))
    await asyncio.wait_for(entered.wait(), timeout=2)
    stopping = asyncio.create_task(database_module.shutdown())
    try:
        await asyncio.sleep(0)
        assert not bus.is_registered(host.handle_query)
        assert host._store.is_running
        assert not stopping.done()
        assert not (await database_module.health())["health"]
        if cancel_shutdown:
            stopping.cancel()
            with pytest.raises(asyncio.CancelledError):
                await stopping
            assert database_module._runtime is host
            assert host._store.is_running
            stopping = asyncio.create_task(database_module.shutdown())
            await asyncio.sleep(0)
            assert not stopping.done()
    finally:
        release.set()
        loaded = await pending
        await stopping
    assert loaded == []
    assert host._store._state is None


async def test_construction_does_not_register_requests_or_start_storage(host):
    assert not bus.is_registered(host.handle_query)
    assert await query("account.list_all_user", {}) is None
    assert host._store._state is None


async def test_stopping_one_database_module_preserves_another_host(
    host,
    database_module,
    tmp_path,
    monkeypatch,
):
    await database_module.startup()
    from alira.modules.database.src import database_host as host_module

    other = type(host)(
        StoreManager(
            db_path=tmp_path / "other.sqlite3",
        )
    )
    monkeypatch.setattr(host_module, "DatabaseHost", lambda: other)
    other_module = DatabaseModule("database", "1")
    try:
        await other_module.startup()
        await database_module.shutdown()
        assert not bus.is_registered(host.handle_query)
        assert bus.is_registered(other.handle_query)
        assert (await query("account.list_all_user", {}))["code"] == 0
    finally:
        await other_module.shutdown()


async def test_context_requests_keep_agent_source_restriction(host, database_module):
    await database_module.startup()
    event = await bus.post_and_wait(
        event_name="context.load.messages",
        context=ReqRespDTO(request=DatabaseQueryRequest("account.list_all_user")),
        time_out=1,
    )
    assert not event.has_error
    assert get_result(event) is None
