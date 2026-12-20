"""Soft deletion, explicit physical cascades and non-revoking account renames."""

import pytest
from sqlalchemy import select

from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraUserMessage,
    TextContent,
)
from alira.modules.database.src.schema.tables import (
    compressed_context,
    conversations,
    cron_task,
    llm_provider,
    mcp_server,
    messages,
    users,
)
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)


@pytest.fixture
async def records(tmp_path, monkeypatch):
    db = ServiceBundle(tmp_path / "deletions.sqlite3")
    await db.start()
    try:
        await create_user_and_conversation(db, monkeypatch)
        scope = {"user_uid": "user-1", "conversation_uid": "conv-1"}
        for node, parent in (
            ("node-1", "-"),
            ("node-2", "node-1"),
        ):
            result = await db.context.append_message(
                {
                    **scope,
                    "message": AliraUserMessage(
                        message_uid=node,
                        node_id=node,
                        parent_id=parent,
                        content=[TextContent("needle")],
                    ),
                }
            )
            assert result["code"] == 0
        summary = AliraCompressedMessage(
            message_uid="summary",
            node_id="summary",
            parent_id="node-2",
            content=[TextContent("summary")],
        )
        assert (
            await db.context.create_compressed_context(
                {**scope, "message": summary}
            )
        )["code"] == 0
        assert (
            await db.context.append_message(
                {
                    **scope,
                    "message": AliraUserMessage(
                        message_uid="node-3",
                        node_id="node-3",
                        parent_id="summary",
                        content=[TextContent("needle")],
                    ),
                }
            )
        )["code"] == 0
        task = await db.schedule.create_cron_task(
            {**scope, "task_name": "task", "exec_time": "2026-12-20T12:00:00"}
        )
        provider = await db.integration.create_llm_provider(
            {
                "provider_name": "provider",
                "endpoint": "https://unused.invalid",
                "model_list": ["model"],
            }
        )
        mcp = await db.integration.create_mcp_server(
            {
                "mcp_name": "server",
                "transport": "http",
                "endpoint": "https://unused.invalid",
                "config": {},
            }
        )
        assert all(result["code"] == 0 for result in (task, provider, mcp))
        yield (
            db,
            {**scope, **task["messages"], **provider["messages"], **mcp["messages"]},
        )
    finally:
        await db.stop()


@pytest.mark.parametrize(
    "action,table", [("delete_account", users), ("delete_conversation", conversations)]
)
async def test_parent_soft_deletion_hides_owned_records_and_forever_cascades_them(
    records, token_settings, action, table
):
    db, payload = records
    login = await db.account.verify_user(
        {"user_uid": "user-1", "password": "test-password"}
    )
    token = login["messages"]["token"]
    assert (await db.context.list_messages(payload))["messages"]["messages"]
    assert (await getattr(db.account, action)(payload))["code"] == 0
    rows = await db.connection.fetch_all(select(table))
    assert len(rows) == 1 and rows[0]["is_deleted"] == 1
    assert len(await db.connection.fetch_all(select(messages))) == 3
    assert (await db.context.list_messages(payload))["messages"]["messages"] == []
    assert (await db.context.search_messages({**payload, "keyword": "needle"}))[
        "messages"
    ]["messages"] == []
    assert (await db.context.list_compressed_contexts(payload))["messages"] == []
    assert (await db.account.list_conversations(payload))["messages"] == []
    assert (await db.account.get_conversation(payload))["messages"] == []
    assert (await db.schedule.list_cron_tasks(payload))["messages"] == []
    assert (await db.schedule.get_cron_task(payload))["messages"] == []
    assert (await db.schedule.list_enabled_cron_tasks({}))["messages"] == []
    if action == "delete_account":
        assert (await db.account.get_user({"user_uid": "user-1"}))["code"] == 2001
        assert (await db.account.list_all_user({}))["messages"] == []
        assert (await db.account.verify_token({"token": token}))["code"] == 2006
        assert (
            await db.account.verify_user(
                {"user_uid": "user-1", "password": "test-password"}
            )
        )["code"] == 2006
        assert (
            await db.account.update_account(
                {"user_uid": "user-1", "user_name": "renamed"}
            )
        )["code"] == 2001
        assert (
            await db.account.update_password(
                {"user_uid": "user-1", "new_password": "new"}
            )
        )["code"] == 2001
    else:
        assert (await db.account.verify_token({"token": token}))["code"] == 0
    assert (await getattr(db.account, action)({**payload, "forever": True}))[
        "code"
    ] == 0
    for child in (
        conversations,
        messages,
        compressed_context,
        cron_task,
    ):
        assert await db.connection.fetch_all(select(child)) == []
    assert await db.connection.fetch_all(select(table)) == []


@pytest.mark.parametrize(
    "service,delete_name,get_name,table,key",
    [
        (
            "integration",
            "delete_llm_provider",
            "get_llm_provider",
            llm_provider,
            "provider_id",
        ),
        ("integration", "delete_mcp_server", "list_mcp_servers", mcp_server, "mcp_id"),
        ("schedule", "delete_cron_task", "get_cron_task", cron_task, "task_id"),
    ],
)
async def test_resources_and_tasks_default_to_soft_deletion_and_can_be_purged(
    records, service, delete_name, get_name, table, key
):
    db, payload = records
    owner = getattr(db, service)
    target = {key: payload[key]}
    assert (await getattr(owner, get_name)(target))["messages"]
    assert (await getattr(owner, delete_name)(target))["code"] == 0
    assert (await getattr(owner, get_name)(target))["messages"] == []
    rows = await db.connection.fetch_all(select(table))
    assert len(rows) == 1 and rows[0]["is_deleted"] == 1
    assert (await getattr(owner, delete_name)({**target, "forever": True}))["code"] == 0
    assert await db.connection.fetch_all(select(table)) == []


async def test_message_deletion_retains_nodes_and_parent_links_for_live_descendants(
    records,
):
    db, payload = records
    assert (await db.context.delete_messages({**payload, "messages": ["node-2"]}))[
        "code"
    ] == 0
    result = await db.context.list_messages(payload)
    assert [message.node_id for message in result["messages"]["messages"]] == [
        "node-1",
        "summary",
        "node-3",
    ]
    assert [
        row["message_uid"]
        for row in (await db.context.list_compressed_contexts(payload))["messages"]
    ] == ["summary"]
    ordinary = await db.connection.fetch_all(
        select(messages).where(messages.c.node_id == "node-2")
    )
    summaries = await db.connection.fetch_all(select(compressed_context))
    assert ordinary[0]["is_deleted"] == 1
    assert summaries[0]["is_deleted"] == 0
    child = await db.connection.fetch_all(
        select(messages.c.parent_id).where(messages.c.node_id == "node-3")
    )
    assert child == [{"parent_id": "summary"}]


async def test_message_deletion_routes_compressed_names_without_touching_other_rows(records):
    db, payload = records
    assert (
        await db.context.delete_messages(
            {**payload, "name": "__COMPRESSOR__", "messages": ["summary"]}
        )
    )["code"] == 0
    assert await db.connection.fetch_all(select(messages.c.is_deleted)) == [
        {"is_deleted": 0}
    ] * 3
    assert await db.connection.fetch_all(select(compressed_context.c.is_deleted)) == [
        {"is_deleted": 1}
    ]
    result = await db.context.list_messages(payload)
    assert [message.node_id for message in result["messages"]["messages"]] == [
        "node-1", "node-2", "node-3"
    ]


async def test_message_endpoints_reject_physical_deletion_without_mutating_records(
    records,
):
    db, payload = records
    assert (
        await db.context.delete_messages(
            {**payload, "messages": ["node-2"], "forever": True}
        )
    )["code"] == 1001
    assert (
        await db.context.delete_compressed_contexts(
            {**payload, "message_uids": ["summary"], "forever": True}
        )
    )["code"] == 1001
    assert (
        await db.context.delete_compressed_contexts(
            {"message_uids": [], "forever": True}
        )
    )["code"] == 1001
    rows = await db.connection.fetch_all(select(messages.c.is_deleted))
    assert rows == [{"is_deleted": 0}] * 3
    assert (await db.context.list_compressed_contexts(payload))["messages"]


async def test_compressed_context_deletion_retains_soft_deleted_records(records):
    db, payload = records
    target = {**payload, "message_uids": ["summary"]}
    assert (await db.context.delete_compressed_contexts(target))["code"] == 0
    rows = await db.connection.fetch_all(select(compressed_context))
    assert rows[0]["is_deleted"] == 1
    assert (await db.context.list_compressed_contexts(payload))["messages"] == []
    assert (await db.context.delete_compressed_contexts({**target, "forever": True}))[
        "code"
    ] == 1001
    assert await db.connection.fetch_all(select(compressed_context)) == rows


@pytest.mark.parametrize("forever", [1, "true", None])
async def test_nonboolean_forever_never_triggers_physical_deletion(records, forever):
    db, payload = records
    calls = [
        (db.account.delete_account, payload),
        (db.account.delete_conversation, payload),
        (db.context.delete_messages, {**payload, "messages": ["node-2"]}),
        (
            db.context.delete_compressed_contexts,
            {**payload, "message_uids": ["summary"]},
        ),
        (db.integration.delete_llm_provider, payload),
        (db.integration.delete_mcp_server, payload),
        (db.schedule.delete_cron_task, payload),
    ]
    for operation, target in calls:
        assert (await operation({**target, "forever": forever}))["code"] == 1001
    assert (
        await db.context.delete_compressed_contexts(
            {"message_uids": [], "forever": forever}
        )
    )["code"] == 1001
    assert (await db.account.get_user({"user_uid": "user-1"}))["code"] == 0
    assert len(await db.connection.fetch_all(select(messages))) == 3


async def test_account_rename_preserves_tokens_and_changes_only_the_name(
    records, token_settings
):
    db, payload = records
    login = await db.account.verify_user(
        {"user_uid": "user-1", "password": "test-password"}
    )
    token = login["messages"]["token"]
    before = await db.connection.fetch_all(select(users))
    request = {
        "user_uid": "user-1",
        "user_name": "renamed",
        "password": "ignored",
        "token_version": 123,
        "is_deleted": 1,
    }
    assert (await db.account.update_account(request))["code"] == 0
    after = await db.connection.fetch_all(select(users))
    assert after == [{**before[0], "user_name": "renamed"}]
    assert (await db.account.verify_token({"token": token}))["code"] == 0
    assert (await db.account.get_user({"user_name": before[0]["user_name"]}))[
        "code"
    ] == 2001
    assert (await db.account.get_user({"user_name": "renamed"}))["messages"][
        "user_uid"
    ] == "user-1"
    new_login = await db.account.verify_user(
        {"user_name": "renamed", "password": "test-password"}
    )
    assert (await db.account.verify_token({"token": new_login["messages"]["token"]}))[
        "messages"
    ]["user_name"] == "renamed"
    assert request["user_name"] == "renamed" and request["password"] == "ignored"


@pytest.mark.parametrize("action", ["delete_account", "delete_conversation"])
@pytest.mark.parametrize("forever", [False, True])
async def test_deleted_parent_visibility_is_checked_even_with_another_runtimes_message_cache(
    records, tmp_path, action, forever
):
    first, payload = records
    assert (await first.context.list_messages(payload))["messages"]["messages"]
    second = ServiceBundle(tmp_path / "deletions.sqlite3")
    await second.start()
    try:
        assert (await getattr(second.account, action)({**payload, "forever": forever}))[
            "code"
        ] == 0
        assert (await first.context.list_messages(payload))["messages"][
            "messages"
        ] == []
        assert (await first.context.list_compressed_contexts(payload))["messages"] == []
        assert (await first.context.get_branch_chain(payload))["messages"] == []
    finally:
        await second.stop()
