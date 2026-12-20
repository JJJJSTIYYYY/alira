"""Scheduled task identities, native config and normalized storage failures."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import select

from alira.modules.database.src.schema.tables import cron_task
from alira.modules.database.src.services.schedule import ScheduleService
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)


async def test_create_generates_task_id_without_mutating_input():
    payload = {
        "user_uid": "user-1",
        "conversation_uid": "conv-1",
        "task_name": "demo",
        "exec_time": "2026-12-18T12:00:00",
        "extra_config": {"retry": 1},
    }
    original = deepcopy(payload)
    service = ScheduleService(SimpleNamespace(execute=AsyncMock(return_value=1)))
    result = await service.create_cron_task(payload)
    assert result["code"] == 0
    assert UUID(result["messages"]["task_id"]).hex == result["messages"]["task_id"]
    assert payload == original


@pytest.mark.parametrize(
    "method", ["list_enabled_cron_tasks", "list_cron_tasks", "get_cron_task"]
)
async def test_reads_return_native_configs_and_normalize_failures(method):
    rows = [
        {"extra_config": {"retry": 1}},
        {"extra_config": ["one"]},
        {"extra_config": None},
    ]
    reader = AsyncMock(return_value=rows)
    service = ScheduleService(SimpleNamespace(fetch_all=reader))
    payload = {"task_id": "task-1", "user_uid": "user-1"}
    assert (await getattr(service, method)(payload))["messages"] == rows
    reader.side_effect = RuntimeError("database down")
    assert (await getattr(service, method)(payload))["code"] == 5000


async def test_update_failures_are_normalized():
    service = ScheduleService(
        SimpleNamespace(execute=AsyncMock(side_effect=RuntimeError("write failed")))
    )
    assert (await service.update_cron_task({"task_id": "task-1"}))["code"] == 5000


@pytest.fixture
async def scheduled_store(tmp_path, monkeypatch):
    store = ServiceBundle(tmp_path / "schedule.sqlite3")
    await store.start()
    try:
        await create_user_and_conversation(store, monkeypatch)
        yield store
    finally:
        await store.stop()


def task_payload(**changes):
    return {
        "user_uid": "user-1",
        "conversation_uid": "conv-1",
        "task_name": "demo",
        "exec_time": "2026-12-20T12:00:00",
        **changes,
    }


async def test_task_creation_and_moves_require_the_same_conversation_owner(
    scheduled_store, monkeypatch
):
    store = scheduled_store
    await create_user_and_conversation(
        store, monkeypatch, user_uid="user-2", conversation_uid="conv-2"
    )
    rejected = await store.schedule.create_cron_task(
        task_payload(conversation_uid="conv-2")
    )
    assert rejected["code"] == 3001
    assert await store.connection.fetch_all(select(cron_task)) == []

    created = await store.schedule.create_cron_task(task_payload())
    identity = created["messages"]
    before = await store.connection.fetch_all(select(cron_task))
    rejected = await store.schedule.update_cron_task(
        {**identity, "conversation_uid": "conv-2"}
    )
    assert rejected["code"] == 3001
    assert await store.connection.fetch_all(select(cron_task)) == before

    with monkeypatch.context() as patch:
        patch.setattr(store.account, "_new_conversation_id", lambda: "conv-3")
        created = await store.account.create_conversation({"user_uid": "user-1"})
    assert created["code"] == 0
    moved = await store.schedule.update_cron_task(
        {**identity, "conversation_uid": "conv-3"}
    )
    assert moved["code"] == 0
    task = (await store.schedule.get_cron_task(identity))["messages"][0]
    assert (task["user_uid"], task["conversation_uid"]) == ("user-1", "conv-3")


async def test_update_cannot_delete_or_restore_a_task(scheduled_store):
    store = scheduled_store
    created = await store.schedule.create_cron_task(task_payload())
    identity = created["messages"]
    updated = await store.schedule.update_cron_task(
        {**identity, "is_deleted": 1, "task_name": "renamed"}
    )
    assert updated["code"] == 0
    task = (await store.schedule.get_cron_task(identity))["messages"][0]
    assert task["name"] == "renamed"
    assert (await store.connection.fetch_all(select(cron_task.c.is_deleted))) == [
        {"is_deleted": 0}
    ]

    assert (await store.schedule.delete_cron_task(identity))["code"] == 0
    deleted = await store.connection.fetch_all(select(cron_task))
    assert (
        await store.schedule.update_cron_task(
            {**identity, "is_deleted": 0, "task_name": "restored"}
        )
    )["code"] == 0
    assert await store.connection.fetch_all(select(cron_task)) == deleted
    assert (await store.schedule.get_cron_task(identity))["messages"] == []


@pytest.mark.parametrize("action", ["delete_account", "delete_conversation"])
async def test_parent_soft_deletion_hides_tasks_without_changing_them(
    scheduled_store, action
):
    store = scheduled_store
    created = await store.schedule.create_cron_task(task_payload())
    identity = created["messages"]
    before = await store.connection.fetch_all(select(cron_task))
    scope = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    deletion = getattr(store.account, action)
    assert (await deletion(scope))["code"] == 0
    assert await store.connection.fetch_all(select(cron_task)) == before
    assert (await store.schedule.get_cron_task(identity))["messages"] == []
    assert (await store.schedule.list_cron_tasks(scope))["messages"] == []
    assert (await store.schedule.list_enabled_cron_tasks({}))["messages"] == []

    assert (await deletion({**scope, "forever": True}))["code"] == 0
    assert await store.connection.fetch_all(select(cron_task)) == []
