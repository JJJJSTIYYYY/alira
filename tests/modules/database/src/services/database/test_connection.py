"""Shared SQLite lifecycle, cancellation and transaction isolation."""

import asyncio
import sqlite3
import threading
from contextlib import closing

import pytest
from sqlalchemy import delete, insert, select, text, update
from sqlalchemy.exc import IntegrityError

from alira.modules.database.src.schema.tables import (
    compressed_context,
    conversations,
    messages,
    users,
)
from alira.modules.database.src.services.database import DatabaseConnection
from tests.modules.database.service_support import (
    ServiceBundle,
)


@pytest.mark.asyncio
async def test_lifecycle_helpers_and_transaction_rollback(tmp_path):
    path = tmp_path / "deep" / "database.sqlite3"
    service = DatabaseConnection(path)

    with pytest.raises(RuntimeError, match="call start"):
        await service.fetch_all(text("SELECT 1"))

    try:
        await asyncio.gather(service.start(), service.start())
        assert path.exists()
        columns = await service.fetch_all(text("PRAGMA table_info(users)"))
        assert {column["name"] for column in columns} == {
            "id",
            "user_uid",
            "user_name",
            "password",
            "token_version",
            "is_deleted",
            "created_at",
        }
        tables = await service.fetch_all(
            text("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        )
        assert {row["name"] for row in tables} >= {
            "users",
            "conversations",
            "messages",
            "compressed_context",
            "llm_provider",
            "mcp_server",
            "cron_task",
        }
        assert {"longterm_memory", "agent_skills"}.isdisjoint(
            row["name"] for row in tables
        )
        message_columns = [
            row["name"]
            for row in await service.fetch_all(text("PRAGMA table_info(messages)"))
        ]
        assert message_columns == [
            "id",
            "message_uid",
            "msg_cursor",
            "user_uid",
            "conversation_id",
            "conversation_uid",
            "generation_id",
            "node_id",
            "parent_id",
            "role",
            "name",
            "content",
            "protocol",
            "item",
            "usage",
            "call_id",
            "metadata",
            "extensions",
            "timestamp",
            "is_deleted",
        ]

        with pytest.raises(RuntimeError, match="force rollback"):
            async with service.transaction() as connection:
                await connection.execute(
                    text(
                        "INSERT INTO users (user_uid, user_name, password) "
                        "VALUES (:user_uid, :user_name, 'test-only-hash')"
                    ),
                    {
                        "user_uid": "rolled-back",
                        "user_name": "rolled-back",
                    },
                )
                raise RuntimeError("force rollback")
        assert (
            await service.fetch_all(
                text("SELECT * FROM users WHERE user_uid = :user_uid"),
                {"user_uid": "rolled-back"},
            )
            == []
        )

    finally:
        await service.stop()
    await service.stop()
    with pytest.raises(RuntimeError, match="call start"):
        await service.execute(text("SELECT 1"))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO users (user_uid, user_name) VALUES ('user-1', 'alice')",
        "INSERT INTO users (user_uid, user_name, password) VALUES ('user-1', 'alice', NULL)",
    ],
)
async def test_users_require_a_stored_password(tmp_path, statement):
    service = DatabaseConnection(tmp_path / "accounts.sqlite3")
    try:
        await service.start()
        with pytest.raises(IntegrityError, match="users.password"):
            await service.execute(text(statement))
        assert await service.fetch_all(text("SELECT * FROM users")) == []
    finally:
        await service.stop()


@pytest.mark.parametrize("parent", [users, conversations], ids=["account", "conversation"])
async def test_message_tables_have_independent_logical_nodes_and_parent_cascades(
    tmp_path, parent
):
    service = DatabaseConnection(tmp_path / "message-topology.sqlite3")
    await service.start()
    try:
        await service.execute(
            insert(users).values(user_uid="user", user_name="user", password="stored")
        )
        await service.execute(
            insert(conversations).values(user_uid="user", conversation_uid="conversation")
        )
        conversation_id = (
            await service.fetch_all(select(conversations.c.id))
        )[0]["id"]
        common = {
            "user_uid": "user",
            "conversation_uid": "conversation",
            "conversation_id": conversation_id,
            "role": "user",
            "content": "[]",
        }
        await service.execute(
            insert(messages),
            [
                {
                    **common,
                    "message_uid": "ordinary",
                    "node_id": "ordinary",
                    "parent_id": "-",
                    "msg_cursor": 1,
                },
                {
                    **common,
                    "message_uid": "later",
                    "node_id": "later",
                    "parent_id": "summary",
                    "msg_cursor": 3,
                },
            ],
        )
        await service.execute(
            insert(compressed_context).values(
                **common,
                message_uid="summary",
                node_id="summary",
                parent_id="ordinary",
                msg_cursor=2,
                name="__COMPRESSOR__",
            )
        )
        tables = await service.fetch_all(
            text("SELECT name FROM sqlite_master WHERE type = 'table'")
        )
        assert "message_nodes" not in {row["name"] for row in tables}
        for table in (messages, compressed_context):
            foreign_keys = await service.fetch_all(
                text(f"PRAGMA foreign_key_list({table.name})")
            )
            assert all(key["from"] not in {"node_id", "parent_id"} for key in foreign_keys)
            columns = await service.fetch_all(text(f"PRAGMA table_info({table.name})"))
            assert "last_node_id" not in {column["name"] for column in columns}

        # Logical parents can cross tables; deleting either message never
        # cascades through its node ID into independent messages.
        await service.execute(
            delete(messages).where(messages.c.message_uid == "ordinary")
        )
        assert len(await service.fetch_all(select(compressed_context))) == 1
        await service.execute(update(compressed_context).values(is_deleted=1))
        assert len(await service.fetch_all(select(messages))) == 1
        await service.execute(delete(parent))
        assert await service.fetch_all(select(messages)) == []
        assert await service.fetch_all(select(compressed_context)) == []
    finally:
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("db_name", ["store #1?.sqlite3", ":memory:"])
async def test_repeated_start_and_stop_preserve_expected_storage(
    tmp_path, db_name, monkeypatch
):
    path = db_name if db_name == ":memory:" else tmp_path / db_name
    service = ServiceBundle(path)
    monkeypatch.setattr(service.account, "_new_user_id", lambda: "user-1")
    user = {"user_uid": "user-1", "user_name": "alice"}
    try:
        await service.start()
        await asyncio.gather(service.connection.start(), service.connection.start())
        assert (
            await service.account.create_user({**user, "password": "test-password"})
        )["success"]
        await service.connection.start()
        assert (await service.account.get_user(user))["success"]

        await service.stop()
        await asyncio.gather(service.connection.stop(), service.connection.stop())
        await service.start()
        restored = await service.account.get_user(user)
        if db_name == ":memory:":
            assert restored["success"] is True
            assert restored["code"] == 2001
            assert (
                await service.account.create_user({**user, "password": "test-password"})
            )["success"]
        else:
            assert restored["messages"]["user_uid"] == "user-1"

        assert (await service.account.create_conversation({"user_uid": "missing"}))[
            "code"
        ] == 3001
    finally:
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("wal_enabled", [False, True])
async def test_multiple_services_can_initialize_the_same_database(
    tmp_path, wal_enabled, monkeypatch
):
    path = tmp_path / "shared.sqlite3"
    if wal_enabled:
        with closing(sqlite3.connect(path)) as connection:
            assert (
                connection.execute("PRAGMA journal_mode = WAL").fetchone()[0] == "wal"
            )
    services = [ServiceBundle(path) for _ in range(3)]
    try:
        results = await asyncio.wait_for(
            asyncio.gather(
                *(service.start() for service in services), return_exceptions=True
            ),
            timeout=10,
        )
        assert results == [None, None, None], results
        for index, service in enumerate(services):
            monkeypatch.setattr(
                service.account, "_new_user_id", lambda index=index: f"user-{index}"
            )
            assert (
                await service.account.create_user(
                    {
                        "user_uid": f"user-{index}",
                        "user_name": f"user-{index}",
                        "password": "test-password",
                    }
                )
            )["success"]
        assert await services[0].connection.fetch_all(
            text("SELECT user_uid FROM users ORDER BY user_uid")
        ) == [{"user_uid": f"user-{index}"} for index in range(3)]
    finally:
        await asyncio.gather(*(service.stop() for service in services))


@pytest.mark.asyncio
async def test_cancelled_transaction_rolls_back_and_allows_stop_and_restart(
    tmp_path, monkeypatch
):
    service = ServiceBundle(tmp_path / "cancelled.sqlite3")
    monkeypatch.setattr(service.account, "_new_user_id", lambda: "cancelled")
    entered = asyncio.Event()
    release = asyncio.Event()
    task = None

    async def pending_write():
        async with service.connection.transaction() as connection:
            await connection.execute(
                text(
                    "INSERT INTO users (user_uid, user_name, password) "
                    "VALUES (:user_uid, :user_name, 'test-only-hash')"
                ),
                {
                    "user_uid": "cancelled",
                    "user_name": "cancelled",
                },
            )
            entered.set()
            await release.wait()

    try:
        await service.start()
        task = asyncio.create_task(pending_write())
        await asyncio.wait_for(entered.wait(), timeout=2)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

        await asyncio.wait_for(service.stop(), timeout=2)
        await asyncio.wait_for(service.start(), timeout=2)
        assert (
            await service.connection.fetch_all(
                text("SELECT user_uid FROM users WHERE user_uid = :user_uid"),
                {"user_uid": "cancelled"},
            )
            == []
        )
        assert (
            await service.account.create_user(
                {
                    "user_uid": "cancelled",
                    "user_name": "cancelled",
                    "password": "test-password",
                }
            )
        )["success"]
        assert (await service.account.get_user({"user_name": "cancelled"}))["messages"][
            "user_uid"
        ] == "cancelled"
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("cancel_count", [1, 2])
async def test_cancelling_active_sql_keeps_the_in_memory_database(
    cancel_count, monkeypatch
):
    service = ServiceBundle(":memory:")
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    task = None
    user = {"user_uid": "existing", "user_name": "existing"}
    monkeypatch.setattr(service.account, "_new_user_id", lambda: "existing")

    def slow_sql():
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(timeout=5):
            raise RuntimeError("SQL query was not released")
        return "cancelled"

    try:
        await service.start()
        assert (
            await service.account.create_user({**user, "password": "test-password"})
        )["success"]
        async with service.connection.transaction() as connection:
            await connection.run_sync(
                lambda sync_connection: sync_connection.connection.create_function(
                    "slow_sql", 0, slow_sql
                )
            )
        task = asyncio.create_task(
            service.connection.execute(
                text(
                    "INSERT INTO users (user_uid, user_name, password) "
                    "VALUES ('cancelled', slow_sql(), 'test-only-hash')"
                )
            )
        )
        await asyncio.wait_for(entered.wait(), timeout=2)
        for _ in range(cancel_count):
            task.cancel()
            await asyncio.sleep(0)
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=2)

        assert (await service.account.get_user(user))["messages"][
            "user_uid"
        ] == "existing"
        monkeypatch.setattr(service.account, "_new_user_id", lambda: "new")
        assert (
            await service.account.create_user(
                {"user_uid": "new", "user_name": "new", "password": "test-password"}
            )
        )["success"]
        assert await service.connection.fetch_all(
            text("SELECT user_uid FROM users ORDER BY user_uid")
        ) == [{"user_uid": "existing"}, {"user_uid": "new"}]
    finally:
        release.set()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await service.stop()


async def test_business_services_share_in_memory_transactions(monkeypatch):
    service = ServiceBundle(":memory:")
    monkeypatch.setattr(service.account, "_new_user_id", lambda: "shared")
    pending = []
    await service.start()
    try:
        await service.account.create_user(
            {"user_uid": "shared", "user_name": "original", "password": "test-password"}
        )
        with pytest.raises(RuntimeError, match="rollback"):
            async with service.connection.transaction() as connection:
                await connection.execute(
                    text(
                        "UPDATE users SET user_name = 'uncommitted' WHERE user_uid = 'shared'"
                    )
                )
                pending = [
                    asyncio.create_task(
                        service.account.get_user({"user_uid": "shared"})
                    ),
                    asyncio.create_task(
                        service.account.create_conversation({"user_uid": "shared"})
                    ),
                ]
                await asyncio.sleep(0)
                assert all(not task.done() for task in pending)
                raise RuntimeError("rollback")

        user, conversation = await asyncio.gather(*pending)
        assert user["messages"]["user_name"] == "original"
        assert conversation["code"] == 0
        rows = await service.account.list_conversations({"user_uid": "shared"})
        assert [row["conversation_uid"] for row in rows["messages"]] == [
            conversation["messages"]["conversation_uid"]
        ]
    finally:
        await asyncio.gather(*pending, return_exceptions=True)
        await service.stop()
