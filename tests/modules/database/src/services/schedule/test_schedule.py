"""Scheduled task identities, native config and normalized storage failures."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from alira.modules.database.src.services.schedule import ScheduleService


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
