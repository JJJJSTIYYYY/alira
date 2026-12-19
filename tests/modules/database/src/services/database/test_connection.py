"""Shared SQLite lifecycle, cancellation and transaction isolation."""

import asyncio
import sqlite3
import threading
from contextlib import closing

import pytest
from sqlalchemy import text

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
                        "INSERT INTO users (user_uid, user_name) "
                        "VALUES (:user_uid, :user_name)"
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
async def test_legacy_users_gain_an_unset_password_without_losing_identity(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TABLE users (id INTEGER PRIMARY KEY, user_uid TEXT NOT NULL UNIQUE, "
            "user_name TEXT NOT NULL UNIQUE, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
        connection.execute(
            "INSERT INTO users (user_uid, user_name) VALUES ('legacy-id', 'legacy')"
        )
        connection.commit()
    bundles = [ServiceBundle(path), ServiceBundle(path)]
    try:
        await asyncio.gather(*(bundle.start() for bundle in bundles))
        for bundle in bundles:
            assert (await bundle.account.get_user({"user_name": "legacy"}))[
                "messages"
            ] == {
                "user_uid": "legacy-id",
                "user_name": "legacy",
            }
            assert (
                await bundle.account.verify_user(
                    {"user_name": "legacy", "password": "anything"}
                )
            )["code"] == 2006
        rows = await bundles[0].connection.fetch_all(text("SELECT password FROM users"))
        assert rows == [{"password": None}]
        await bundles[0].connection.stop()
        await bundles[0].connection.start()
        assert (
            await bundles[0].connection.fetch_all(text("SELECT password FROM users"))
            == rows
        )
    finally:
        await asyncio.gather(*(bundle.stop() for bundle in bundles))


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
                    "INSERT INTO users (user_uid, user_name) "
                    "VALUES (:user_uid, :user_name)"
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
                    "INSERT INTO users (user_uid, user_name) "
                    "VALUES ('cancelled', slow_sql())"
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
