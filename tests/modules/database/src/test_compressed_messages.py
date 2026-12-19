"""Compressed messages remain outside the main tree and join only their branch."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from my_llm import TextContent, Usage
from sqlalchemy import event, text

from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraCompressedMessage,
    AliraMessageExtension,
    AliraUserMessage,
)
from alira.modules.database.src.helper.cache_keys import build_conversation_key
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


async def compress(store, node, anchor, **fields):
    message = AliraCompressedMessage(
        **SCOPE,
        node_id=node,
        parent_id=anchor,
        **fields,
    )
    result = await store.context.create_compressed_context(
        {
            **SCOPE,
            "last_node_id": anchor,
            "message": message,
        }
    )
    assert result["code"] == 0
    return message, result["messages"]


@pytest.mark.parametrize("reader", ["list_messages", "list_user_face_messages"])
async def test_later_summary_is_inserted_before_retained_tail_in_warm_and_cold_reads(
    store, reader
):
    for index in range(1, 5):
        await append(store, f"msg_{index}", f"msg_{index - 1}" if index > 1 else "-")
    summary, created = await compress(
        store,
        "compressed_msg",
        "msg_2",
        content=[TextContent("summary")],
    )
    assert created["msg_cursor"] == 5
    main = (await store.context._read_messages(SCOPE))["messages"]
    assert [row["node_id"] for row in main] == ["msg_1", "msg_2", "msg_3", "msg_4"]
    assert main[2]["parent_id"] == "msg_2"
    expected = ["msg_1", "msg_2", "compressed_msg", "msg_3", "msg_4"]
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
        cached = await store.context.get_branch_chain(SCOPE)
        assert cached["messages"] == ["msg_1", "msg_2", "msg_3", "msg_4"]
        output["messages"][2].content[0].text = "changed"
        again = await getattr(store.context, reader)({**SCOPE, "current_node_id": "-"})
        assert [m.node_id for m in again["messages"]["messages"]] == expected
        assert again["messages"]["messages"][2].content[0].text == "summary"


async def test_branch_cutoff_and_multiple_summaries_use_only_main_node_anchors(store):
    await append(store, "a")
    await append(store, "b", "a")
    await append(store, "left", "b")
    await append(store, "right", "b")
    await compress(store, "summary-left", "left")
    await compress(store, "summary-right", "right")
    await compress(store, "summary-a", "a")
    await compress(store, "summary-b-1", "b")
    await compress(store, "summary-b-2", "b")
    for selection, expected in (
        ("a", ["a", "summary-a"]),
        ("b", ["a", "summary-a", "b", "summary-b-1", "summary-b-2"]),
        (
            "left",
            [
                "a",
                "summary-a",
                "b",
                "summary-b-1",
                "summary-b-2",
                "left",
                "summary-left",
            ],
        ),
        (
            "right",
            [
                "a",
                "summary-a",
                "b",
                "summary-b-1",
                "summary-b-2",
                "right",
                "summary-right",
            ],
        ),
    ):
        output = await store.context.list_messages(
            {**SCOPE, "current_node_id": selection}
        )
        assert output["code"] == 0
        assert output["messages"]["current_chain"] == expected
        assert [m.node_id for m in output["messages"]["messages"]] == expected
    user_face = await store.context.list_user_face_messages(
        {**SCOPE, "current_node_id": "b"}
    )
    assert user_face["messages"]["current_chain"][-2:] == ["right", "summary-right"]
    assert user_face["messages"]["branches"] == {
        "b": [{"node_id": "left", "cursor": 3}, {"node_id": "right", "cursor": 4}],
    }


async def test_summary_follows_all_rows_of_an_interleaved_node(store):
    await append(store, "parent")
    await append(store, "child", "parent")
    await append(store, "parent")
    await append(store, "child", "parent")
    await compress(store, "summary", "parent")
    output = await store.context.list_messages({**SCOPE, "current_node_id": "child"})
    assert output["messages"]["current_chain"] == [
        "parent",
        "child",
        "parent",
        "summary",
        "child",
    ]
    assert (
        len((await store.connection.fetch_all(text("SELECT * FROM message_nodes"))))
        == 2
    )


async def test_compressed_schema_and_record_fields_match_main_messages(store):
    db = store
    main = await db.connection.fetch_all(text("PRAGMA table_info(messages)"))
    compressed = await db.connection.fetch_all(
        text("PRAGMA table_info(compressed_context)")
    )
    assert [r for r in compressed if r["name"] != "last_node_id"] == main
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
        await store.context.list_compressed_contexts({**SCOPE, "node_ids": ["anchor"]})
    )["messages"][0]
    assert record["last_node_id"] == "anchor"
    assert "id" not in record and "conversation_id" not in record
    assert AliraMessageExtension.from_record(record).to_record() == summary.to_record()


async def test_anchor_foreign_key_rejects_missing_and_cross_conversation_nodes_and_rolls_back(
    store, monkeypatch
):
    db = store
    await append(store, "anchor")
    await create_user_and_conversation(
        db, monkeypatch, user_uid="other-user", conversation_uid="other-conv"
    )
    payload = {"user_uid": "other-user", "conversation_uid": "other-conv"}
    for scope, anchor in ((SCOPE, "missing"), (payload, "anchor")):
        result = await store.context.create_compressed_context(
            {
                **scope,
                "last_node_id": anchor,
                "message": AliraCompressedMessage(node_id="summary"),
            }
        )
        assert result["code"] == StoreCode.CONSTRAINT_VIOLATION
        assert result["success"] is False
    assert (await db.account.get_conversation(SCOPE))["messages"][0][
        "latest_cursor"
    ] == 1
    assert (await db.account.get_conversation(payload))["messages"][0][
        "latest_cursor"
    ] == 0
    assert (await db.context.list_compressed_contexts(SCOPE))["messages"] == []
    # Reusing a node ID in a different conversation gives that conversation its
    # own valid anchor, without making message node IDs globally unique.
    assert (
        await store.context.append_message(
            {**payload, "message": AliraUserMessage(node_id="anchor")}
        )
    )["code"] == 0
    assert (
        await store.context.create_compressed_context(
            {
                **payload,
                "last_node_id": "anchor",
                "message": AliraCompressedMessage(node_id="summary"),
            }
        )
    )["code"] == 0
    assert (await store.context.list_compressed_contexts(SCOPE))["messages"] == []


async def test_storage_tables_enforce_separate_message_kinds(store):
    await append(store, "anchor")
    assert (
        await store.context.append_message(
            {**SCOPE, "message": AliraCompressedMessage(node_id="invalid")}
        )
    )["code"] == StoreCode.CONSTRAINT_VIOLATION
    assert (
        await store.context.create_compressed_context(
            {
                **SCOPE,
                "last_node_id": "anchor",
                "message": AliraUserMessage(node_id="invalid"),
            }
        )
    )["code"] == StoreCode.CONSTRAINT_VIOLATION
    assert (await store.account.get_conversation(SCOPE))["messages"][0][
        "latest_cursor"
    ] == 1


async def test_deleting_anchor_removes_only_linked_summaries_and_preserves_descendants(
    store,
):
    await append(store, "a")
    await append(store, "b", "a")
    await append(store, "c", "b")
    await compress(store, "summary-b", "b")
    await compress(store, "summary-c", "c")
    assert (await store.context.delete_messages({**SCOPE, "messages": ["b"]}))[
        "code"
    ] == 0
    summaries = (await store.context.list_compressed_contexts(SCOPE))["messages"]
    assert [r["node_id"] for r in summaries] == ["summary-c"]
    output = await store.context.list_messages({**SCOPE, "current_node_id": "c"})
    assert output["messages"]["current_chain"] == ["a", "c", "summary-c"]
    async with store.connection.transaction() as connection:
        await connection.execute(text("DELETE FROM message_nodes WHERE node_id = 'c'"))
    assert (await store.context.list_compressed_contexts(SCOPE))["messages"] == []


async def test_failed_linked_summary_deletion_rolls_back_main_deletion(store):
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
    ] == StoreCode.CONSTRAINT_VIOLATION
    main = (await store.context._read_messages(SCOPE))["messages"]
    assert main[0]["is_deleted"] == 0
    assert len((await store.context.list_compressed_contexts(SCOPE))["messages"]) == 1
    output = await store.context.list_messages({**SCOPE, "current_node_id": "anchor"})
    assert output["messages"]["current_chain"] == ["anchor", "summary"]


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


async def test_summary_failure_is_propagated_and_empty_main_chain_does_not_query():
    from sqlalchemy.exc import SQLAlchemyError

    context = ContextService(SimpleNamespace(), CacheService())
    context._read_messages = AsyncMock(return_value={"success": True, "messages": []})
    context._read_compressed_contexts = AsyncMock(
        side_effect=SQLAlchemyError("query failed")
    )
    assert (await context.list_messages(SCOPE))["messages"]["messages"] == []
    context._read_compressed_contexts.assert_not_awaited()
    message = AliraUserMessage(node_id="anchor").to_record()
    message.update(msg_cursor=1, is_deleted=False)
    context.cache.set(build_conversation_key(SCOPE), [message])
    assert await context.list_messages(SCOPE) == {
        "code": 3002,
        "success": False,
        "messages": "Database operation failed.",
    }
    context._read_compressed_contexts.assert_awaited_once_with(
        {**SCOPE, "node_ids": ["anchor"]}
    )


async def test_summary_queries_use_one_scoped_index_query_and_skip_empty_filter(store):
    for index in range(20):
        await append(store, f"node-{index}", f"node-{index - 1}" if index else "-")
        await compress(store, f"summary-{index}", f"node-{index}")
    statements = []
    db = store

    def capture(_conn, _cursor, statement, parameters, _context, _many):
        if statement.startswith("SELECT") and "FROM compressed_context" in statement:
            statements.append((statement, parameters))

    event.listen(db.connection.engine.sync_engine, "before_cursor_execute", capture)
    try:
        assert (
            await store.context.list_compressed_contexts({**SCOPE, "node_ids": []})
        )["messages"] == []
        assert statements == []
        output = await store.context.list_messages(
            {**SCOPE, "current_node_id": "node-19"}
        )
        assert output["code"] == 0
    finally:
        event.remove(db.connection.engine.sync_engine, "before_cursor_execute", capture)
    assert len(statements) == 1
    async with db.connection.transaction() as connection:
        plan = await connection.exec_driver_sql(
            "EXPLAIN QUERY PLAN " + statements[0][0], statements[0][1]
        )
        details = " ".join(row[3] for row in plan)
    assert "idx_compressed_context_chain" in details
    assert "SCAN compressed_context" not in details
    assert "TEMP B-TREE" not in details
    cascade_plan = await db.connection.fetch_all(
        text(
            "EXPLAIN QUERY PLAN DELETE FROM message_nodes "
            "WHERE conversation_id = 1 AND node_id = 'node-0'"
        )
    )
    cascade_details = " ".join(row["detail"] for row in cascade_plan)
    assert "idx_compressed_context_anchor" in cascade_details
    assert "idx_messages_conversation_node" in cascade_details


async def test_summary_deletion_is_scoped_and_empty_input_is_a_noop(store):
    await append(store, "anchor")
    first, _ = await compress(store, "first", "anchor")
    second, _ = await compress(store, "second", "anchor")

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
