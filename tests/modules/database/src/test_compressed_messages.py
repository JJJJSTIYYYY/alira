"""Independent compressed records share logical message chains and cache ownership."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from my_llm import TextContent, Usage
from sqlalchemy import event, select, text

from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraMessageExtension,
    AliraUserMessage,
)
from alira.modules.database.src.helper.cache_keys import build_conversation_key
from alira.modules.database.src.schema.tables import compressed_context
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.context import ContextService
from alira.modules.database.src.utils.errors import StoreCode
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)

SCOPE = {"user_uid": "user-1", "conversation_uid": "conv-1"}


@pytest.fixture
async def store(tmp_path, monkeypatch):
    db = ServiceBundle(tmp_path / "compressed.sqlite3")
    await db.start()
    await create_user_and_conversation(db, monkeypatch)
    try:
        yield db
    finally:
        await db.stop()


async def append(store, node, parent="-", **fields):
    message = AliraUserMessage(node_id=node, parent_id=parent, **fields)
    assert (await store.context.append_message({**SCOPE, "message": message}))[
        "code"
    ] == 0
    return message


async def compress(store, node, parent, **fields):
    message = AliraCompressedMessage(
        **SCOPE,
        node_id=node,
        parent_id=parent,
        **fields,
    )
    result = await store.context.create_compressed_context(
        {
            **SCOPE,
            "message": message,
        }
    )
    assert result["code"] == 0
    return message, result["messages"]


@pytest.mark.parametrize("reader", ["list_messages", "list_user_face_messages"])
async def test_summary_is_an_independent_node_in_warm_and_cold_reads(store, reader):
    await append(store, "msg_1")
    await append(store, "msg_2", "msg_1")
    summary, created = await compress(
        store, "compressed_msg", "msg_2", content=[TextContent("summary")]
    )
    await append(store, "msg_3", "compressed_msg")
    await append(store, "msg_4", "msg_3")
    assert created["msg_cursor"] == 3
    expected = ["msg_1", "msg_2", "compressed_msg", "msg_3", "msg_4"]
    history = (await store.context._read_messages(SCOPE))["messages"]
    assert [row["node_id"] for row in history] == expected
    for cold in (False, True):
        if cold:
            await store.stop()
            await store.start()
            store.context.cache.clear()
        result = await getattr(store.context, reader)(
            {**SCOPE, "current_node_id": "msg_4"}
        )
        assert result["code"] == 0
        output = result["messages"]
        assert [m.node_id for m in output["messages"]] == expected
        assert output["current_chain"] == expected
        assert output["branches"] == {}
        assert output["messages"][2].to_record() == summary.to_record()
        assert isinstance(output["messages"][2], AliraCompressedMessage)
        assert (await store.context.get_branch_chain(SCOPE))["messages"] == expected
        output["messages"][2].content[0].text = "changed"
        again = await getattr(store.context, reader)({**SCOPE, "current_node_id": "-"})
        assert [m.node_id for m in again["messages"]["messages"]] == expected
        assert again["messages"]["messages"][2].content[0].text == "summary"

async def test_branch_cutoff_and_siblings_include_compressed_nodes(store):
    await append(store, "a")
    await compress(store, "summary-a", "a")
    await append(store, "b", "summary-a")
    await compress(store, "summary-b-1", "b")
    await compress(store, "summary-b-2", "summary-b-1")
    await append(store, "left", "summary-b-2")
    await append(store, "right", "summary-b-2")
    await compress(store, "summary-left", "left")
    await compress(store, "summary-right", "right")
    prefix = ["a", "summary-a", "b", "summary-b-1", "summary-b-2"]
    for selection, expected in (
        ("a", ["a"]),
        ("summary-a", ["a", "summary-a"]),
        ("b", prefix[:3]),
        ("summary-b-2", prefix),
        ("summary-left", prefix + ["left", "summary-left"]),
        ("summary-right", prefix + ["right", "summary-right"]),
    ):
        output = await store.context.list_messages({**SCOPE, "current_node_id": selection})
        assert output["code"] == 0
        assert output["messages"]["current_chain"] == expected
        assert [m.node_id for m in output["messages"]["messages"]] == expected
    user_face = await store.context.list_user_face_messages({**SCOPE, "current_node_id": "b"})
    assert user_face["messages"]["current_chain"] == prefix + ["right", "summary-right"]
    assert user_face["messages"]["branches"] == {
        "summary-b-2": [{"node_id": "left", "cursor": 6}, {"node_id": "right", "cursor": 7}],
    }

async def test_interleaved_ordinary_rows_do_not_pull_in_compressed_siblings(store):
    await append(store, "parent")
    await append(store, "child", "parent")
    await append(store, "parent")
    await append(store, "child", "parent")
    await compress(store, "summary", "parent")
    output = await store.context.list_messages({**SCOPE, "current_node_id": "child"})
    assert output["messages"]["current_chain"] == ["parent", "child", "parent", "child"]
    output = await store.context.list_messages({**SCOPE, "current_node_id": "summary"})
    assert output["messages"]["current_chain"] == ["parent", "summary"]
    assert len(output["messages"]["messages"]) == 3

async def test_compressed_schema_and_record_fields_match_main_messages(store):
    db = store
    main = await db.connection.fetch_all(text("PRAGMA table_info(messages)"))
    compressed = await db.connection.fetch_all(
        text("PRAGMA table_info(compressed_context)")
    )
    assert compressed == main
    await append(store, "anchor")
    summary, _ = await compress(
        store,
        "summary",
        "anchor",
        content=[TextContent("中文 summary")],
        metadata={"nested": {"value": 1}},
        extensions={"source": "compression"},
        protocol="openai_chat",
        usage=Usage(total=12),
        generation_id="generation",
    )
    record = (
        await store.context.list_compressed_contexts({**SCOPE, "node_ids": ["summary"]})
    )["messages"][0]
    assert record["parent_id"] == "anchor"
    assert "id" not in record and "conversation_id" not in record
    assert AliraMessageExtension.from_record(record).to_record() == summary.to_record()


async def test_parent_ids_are_logical_and_history_is_conversation_scoped(store, monkeypatch):
    await append(store, "ordinary")
    await create_user_and_conversation(
        store, monkeypatch, user_uid="other-user", conversation_uid="other-conv"
    )
    other = {"user_uid": "other-user", "conversation_uid": "other-conv"}
    for scope, parent in ((SCOPE, "missing"), (other, "ordinary")):
        result = await store.context.create_compressed_context({
            **scope, "message": AliraCompressedMessage(node_id="summary", parent_id=parent)
        })
        assert result["code"] == 0
        output = await store.context.list_messages({**scope, "current_node_id": "summary"})
        assert output["messages"]["current_chain"] == ["summary"]
        assert len((await store.context.list_compressed_contexts(scope))["messages"]) == 1

async def test_append_routes_by_name_and_explicit_subtype_enforces_its_kind(store):
    await append(store, "ordinary")
    assert (await store.context.append_message({
        **SCOPE, "message": AliraCompressedMessage(node_id="summary", parent_id="ordinary")
    }))["code"] == 0
    ordinary = await store.connection.fetch_all(text("SELECT name FROM messages"))
    compressed = await store.connection.fetch_all(text("SELECT name FROM compressed_context"))
    assert ordinary == [{"name": None}]
    assert compressed == [{"name": "__COMPRESSOR__"}]
    assert (await store.context.create_compressed_context({
        **SCOPE, "message": AliraUserMessage(node_id="invalid")
    }))["code"] == StoreCode.CONSTRAINT_VIOLATION
    assert (await store.account.get_conversation(SCOPE))["messages"][0]["latest_cursor"] == 2

async def test_soft_deleted_compressed_message_preserves_ordinary_descendants(store):
    await append(store, "a")
    summary, _ = await compress(store, "summary", "a")
    await append(store, "c", "summary")
    assert (await store.context.list_messages(SCOPE))["messages"]["current_chain"] == ["a", "summary", "c"]
    before = await store.connection.fetch_all(select(compressed_context))
    assert (await store.context.delete_messages({
        **SCOPE, "name": "__COMPRESSOR__", "messages": ["summary"]
    }))["code"] == 0
    after = await store.connection.fetch_all(select(compressed_context))
    assert after == [{**before[0], "is_deleted": 1}]
    for cold in (False, True):
        if cold:
            store.cache.clear()
        raw = (await store.context._read_messages(SCOPE))["messages"]
        assert [row["node_id"] for row in raw] == ["a", "summary", "c"]
        assert raw[1]["is_deleted"] == 1
        output = await store.context.list_messages(SCOPE)
        assert output["messages"]["current_chain"] == ["a", "c"]
    assert (await store.context.list_compressed_contexts(SCOPE))["messages"] == []

async def test_ordinary_soft_deletion_does_not_hide_or_write_compressed_children(store):
    await append(store, "anchor")
    await compress(store, "summary", "anchor")
    await store.connection.execute(
        text(
            "CREATE TRIGGER reject_summary_delete BEFORE UPDATE OF is_deleted ON compressed_context "
            "BEGIN SELECT RAISE(ABORT, 'reject'); END"
        )
    )
    assert (await store.context.delete_messages({**SCOPE, "messages": ["anchor"]}))[
        "code"
    ] == StoreCode.SUCCESS
    main = (await store.context._read_messages(SCOPE))["messages"]
    assert main[0]["is_deleted"] == 1
    summary = await store.connection.fetch_all(
        select(compressed_context.c.is_deleted)
    )
    assert summary == [{"is_deleted": 0}]
    assert len((await store.context.list_compressed_contexts(SCOPE))["messages"]) == 1
    output = await store.context.list_messages({**SCOPE, "current_node_id": "summary"})
    assert output["messages"]["current_chain"] == ["summary"]


async def test_summary_creation_preserves_notifications_and_caller_ownership(store):
    response = AliraAssistantMessage(node_id="anchor")
    assert (await store.context.append_message({**SCOPE, "message": response}))[
        "code"
    ] == 0
    summary, _ = await compress(
        store, "summary", "anchor", content=[TextContent("original")]
    )
    summary.content[0].text = "changed"
    meta = (await store.account.get_conversation(SCOPE))["messages"][0]
    assert meta["has_new_message"] == 1
    record = (await store.context.list_compressed_contexts(SCOPE))["messages"][0]
    assert record["content"][0]["text"] == "original"


async def test_combined_history_query_failure_is_propagated_without_populating_cache():
    from sqlalchemy.exc import SQLAlchemyError
    context = ContextService(SimpleNamespace(fetch_all=AsyncMock(return_value=[{"id": 1}])), CacheService())
    context._read_messages = AsyncMock(side_effect=SQLAlchemyError("query failed"))
    assert await context.list_messages(SCOPE) == {
        "code": 3002, "success": False, "messages": "Database operation failed."
    }
    assert context.cache.get(build_conversation_key(SCOPE)) is None

async def test_combined_history_uses_one_query_and_own_node_filter_skips_empty_input(store):
    await append(store, "ordinary")
    await compress(store, "summary", "ordinary")
    statements = []
    def capture(_conn, _cursor, statement, parameters, _context, _many):
        if statement.startswith("SELECT") and "FROM compressed_context" in statement:
            statements.append((statement, parameters))
    engine = store.connection.engine.sync_engine
    event.listen(engine, "before_cursor_execute", capture)
    try:
        assert (await store.context.list_compressed_contexts({**SCOPE, "node_ids": []}))["messages"] == []
        assert statements == []
        assert (await store.context.list_messages(SCOPE))["code"] == 0
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(statements) == 1
    own = await store.context.list_compressed_contexts({**SCOPE, "node_ids": ["summary"]})
    assert [row["node_id"] for row in own["messages"]] == ["summary"]
    assert (await store.context.list_compressed_contexts({**SCOPE, "node_ids": ["ordinary"]}))["messages"] == []

async def test_summary_deletion_is_scoped_and_empty_input_is_a_noop(store):
    await append(store, "anchor")
    first, _ = await compress(store, "first", "anchor")
    second, _ = await compress(store, "second", "anchor")
    assert (await store.context.list_messages({**SCOPE, "current_node_id": "first"}))[
        "messages"
    ]["current_chain"] == ["anchor", "first"]

    assert (await store.context.delete_compressed_contexts({"message_uids": []}))[
        "code"
    ] == 0
    assert (
        await store.context.delete_compressed_contexts(
            {
                **SCOPE,
                "user_uid": "other-user",
                "message_uids": [first.message_uid],
            }
        )
    )["code"] == 0
    assert len((await store.context.list_compressed_contexts(SCOPE))["messages"]) == 2

    assert (
        await store.context.delete_compressed_contexts(
            {
                **SCOPE,
                "message_uids": [first.message_uid],
            }
        )
    )["code"] == 0
    records = (await store.context.list_compressed_contexts(SCOPE))["messages"]
    assert [record["message_uid"] for record in records] == [second.message_uid]
    output = await store.context.list_messages({**SCOPE, "current_node_id": "first"})
    assert output["messages"]["current_chain"] == ["anchor"]
