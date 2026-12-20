"""Provider and MCP snapshots, committed cache updates and explicit deletion."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import update

from alira.modules.database.src.helper.cache_keys import build_resource_key
from alira.modules.database.src.schema.tables import mcp_server
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.integration import IntegrationService
from tests.modules.database.service_support import ServiceBundle


@pytest.fixture(
    params=[
        ("list_llm_providers", {}, "providers:list", "all", [{"model_list": ["m1"]}]),
        (
            "get_llm_provider",
            {"provider_id": "p1"},
            "providers:item",
            "p1",
            [{"model_list": []}],
        ),
        ("list_mcp_servers", {}, "mcp", "all", [{"config": {"args": ["one"]}}]),
        ("list_enabled_mcp_servers", {}, "mcp", "enabled", [{"config": ["native"]}]),
    ]
)
def resource_reader(request):
    return request.param


@pytest.mark.parametrize("empty", [False, True])
async def test_reads_cache_independent_native_values_including_empty_lists(
    resource_reader, empty
):
    method, payload, group, item, rows = resource_reader
    rows = [] if empty else deepcopy(rows)
    expected = deepcopy(rows)
    reader = AsyncMock(return_value=rows)
    cache = CacheService()
    service = IntegrationService(SimpleNamespace(fetch_all=reader), cache)
    key = build_resource_key({"cache_group": group, "cache_key": item})
    first = await getattr(service, method)(payload)
    assert first["messages"] == expected
    assert cache.get(key) == expected
    if rows:
        first["messages"][0].clear()
    second = await getattr(service, method)(payload)
    assert second["messages"] == expected
    if second["messages"]:
        second["messages"][0].clear()
    assert (await getattr(service, method)(payload))["messages"] == expected
    assert reader.await_count == 1


async def test_read_failures_are_never_cached(resource_reader):
    method, payload, *_ = resource_reader
    cache = CacheService()
    service = IntegrationService(
        SimpleNamespace(fetch_all=AsyncMock(side_effect=RuntimeError("read failed"))),
        cache,
    )
    assert await getattr(service, method)(payload) == {
        "code": 5000,
        "success": False,
        "messages": "Internal database service error.",
    }
    assert len(cache) == 0


@pytest.mark.parametrize(
    ("method", "id_key", "group", "payload"),
    [
        (
            "create_llm_provider",
            "provider_id",
            "providers:list",
            {
                "provider_name": "demo",
                "endpoint": "https://example.test",
                "model_list": ["m1"],
            },
        ),
        (
            "create_mcp_server",
            "mcp_id",
            "mcp",
            {"mcp_name": "demo", "transport": "stdio", "endpoint": None},
        ),
    ],
)
async def test_creates_generate_ids_and_invalidate_after_success(
    method, id_key, group, payload
):
    cache = CacheService()
    key = build_resource_key({"cache_group": group, "cache_key": "all"})
    cache.set(key, ["old"])
    original = deepcopy(payload)

    async def persist(statement):
        assert cache.get(key) == ["old"]
        return 1

    service = IntegrationService(
        SimpleNamespace(execute=AsyncMock(side_effect=persist)), cache
    )
    result = await getattr(service, method)(payload)
    assert result["code"] == 0
    assert UUID(result["messages"][id_key]).hex == result["messages"][id_key]
    assert payload == original
    assert cache.get(key) is None


@pytest.mark.parametrize(
    ("method", "payload", "targets"),
    [
        (
            "update_llm_provider",
            {"provider_id": "p1"},
            [("providers:list", "all"), ("providers:item", "p1")],
        ),
        ("update_mcp_server", {"mcp_id": "m1"}, [("mcp", "all"), ("mcp", "enabled")]),
    ],
)
@pytest.mark.parametrize("fails", [False, True])
async def test_updates_refresh_cached_snapshots_only_after_committed_writes(
    method, payload, targets, fails
):
    cache = CacheService()
    keys = [
        build_resource_key({"cache_group": group, "cache_key": key})
        for group, key in targets
    ]
    identity = "provider_id" if method == "update_llm_provider" else "mcp_id"
    before = {
        identity: payload[identity],
        "created_at": "2026-01-01",
        "config": {},
        "mcp_name": "server",
        "transport": "stdio",
        "endpoint": None,
        "name": "old",
    }
    after = {**before, "enabled": 1, "name": "new"}
    for key in keys:
        cache.set(key, [deepcopy(before)])
    other_key = build_resource_key({"cache_group": "unrelated", "cache_key": "all"})
    cache.set(other_key, ["preserved"])

    async def persist(statement, **kwargs):
        assert all(cache.get(key) == [before] for key in keys)
        if fails:
            raise RuntimeError("write failed")
        return [after]

    service = IntegrationService(
        SimpleNamespace(fetch_all=AsyncMock(side_effect=persist)), cache
    )
    result = await getattr(service, method)(payload)
    assert result["code"] == (5000 if fails else 0)
    assert all(cache.get(key) is not None for key in keys)
    if fails:
        assert all(cache.get(key) == [before] for key in keys)
    else:
        assert cache.get(keys[0]) == [after]
    assert cache.get(other_key) == ["preserved"]


@pytest.fixture
async def resources(tmp_path):
    db = ServiceBundle(tmp_path / "resources.sqlite3")
    await db.start()
    try:
        yield db
    finally:
        await db.stop()


async def test_provider_updates_keep_warm_snapshots_and_cannot_delete_or_restore(
    resources, monkeypatch
):
    db = resources
    created = await db.integration.create_llm_provider(
        {"provider_name": "before", "endpoint": "https://example.test", "model_list": ["old"]}
    )
    target = created["messages"]
    await db.integration.list_llm_providers({})
    await db.integration.get_llm_provider(target)
    reader = AsyncMock(wraps=db.connection.fetch_all)
    monkeypatch.setattr(db.connection, "fetch_all", reader)
    request = {
        **target,
        "provider_name": "after",
        "model_list": {"models": ["new"]},
        "is_deleted": True,
    }
    assert (await db.integration.update_llm_provider(request))["code"] == 0
    request["model_list"]["models"].append("caller mutation")
    listing = (await db.integration.list_llm_providers({}))["messages"]
    item = (await db.integration.get_llm_provider(target))["messages"]
    assert reader.await_count == 1
    assert item == listing
    assert item[0]["provider_name"] == "after"
    assert item[0]["model_list"] == {"models": ["new"]}
    item[0]["model_list"]["models"].append("result mutation")
    assert (await db.integration.list_llm_providers({}))["messages"] == listing
    assert (await db.integration.delete_llm_provider(target))["code"] == 0
    assert (await db.integration.update_llm_provider({**target, "is_deleted": False}))["code"] == 0
    assert (await db.integration.get_llm_provider(target))["messages"] == []


async def test_mcp_updates_preserve_cached_order_and_enabled_membership(
    resources, monkeypatch
):
    db = resources
    ids = []
    for index in range(3):
        result = await db.integration.create_mcp_server(
            {
                "mcp_name": f"server-{index}",
                "transport": "stdio",
                "endpoint": None,
                "config": {"args": [str(index)]},
            }
        )
        ids.append(result["messages"]["mcp_id"])
        await db.connection.execute(
            update(mcp_server)
            .where(mcp_server.c.mcp_id == ids[-1])
            .values(created_at=f"2026-01-0{index + 1}T00:00:00")
        )
    await db.integration.list_mcp_servers({})
    await db.integration.list_enabled_mcp_servers({})
    reader = AsyncMock(wraps=db.connection.fetch_all)
    monkeypatch.setattr(db.connection, "fetch_all", reader)
    target = {"mcp_id": ids[1]}
    assert (
        await db.integration.update_mcp_server(
            {
                **target,
                "config": {"args": ["updated"]},
                "enabled": False,
                "is_deleted": True,
            }
        )
    )["code"] == 0
    listing = (await db.integration.list_mcp_servers({}))["messages"]
    enabled = (await db.integration.list_enabled_mcp_servers({}))["messages"]
    assert reader.await_count == 1
    assert [row["mcp_id"] for row in listing] == list(reversed(ids))
    assert [row["mcp_id"] for row in enabled] == [ids[0], ids[2]]
    assert listing[1]["config"] == {"args": ["updated"]}
    assert (await db.integration.update_mcp_server({**target, "enabled": True}))["code"] == 0
    enabled = (await db.integration.list_enabled_mcp_servers({}))["messages"]
    assert [row["mcp_id"] for row in enabled] == ids
    assert enabled[1]["config"] == {"args": ["updated"]}
    enabled[1]["config"]["args"].append("caller mutation")
    assert (await db.integration.list_mcp_servers({}))["messages"][1]["config"] == {
        "args": ["updated"]
    }
    assert (await db.integration.delete_mcp_server(target))["code"] == 0
    assert (await db.integration.update_mcp_server({**target, "is_deleted": False}))["code"] == 0
    assert len((await db.integration.list_mcp_servers({}))["messages"]) == 2


async def test_updates_do_not_populate_cold_resource_caches(resources):
    db = resources
    provider = await db.integration.create_llm_provider(
        {"provider_name": "provider", "endpoint": "x", "model_list": []}
    )
    mcp = await db.integration.create_mcp_server(
        {"mcp_name": "server", "transport": "stdio", "endpoint": None}
    )
    assert (
        await db.integration.update_llm_provider(
            {**provider["messages"], "provider_name": "updated"}
        )
    )["code"] == 0
    assert (
        await db.integration.update_mcp_server(
            {**mcp["messages"], "mcp_name": "updated"}
        )
    )["code"] == 0
    assert len(db.cache) == 0


async def test_old_resource_read_cannot_overwrite_a_committed_update(resources, monkeypatch):
    db = resources
    created = await db.integration.create_llm_provider(
        {"provider_name": "old", "endpoint": "x", "model_list": []}
    )
    entered, release = asyncio.Event(), asyncio.Event()
    fetch_all = db.connection.fetch_all

    async def gated_read(statement, **kwargs):
        rows = await fetch_all(statement, **kwargs)
        if statement.is_select and not entered.is_set():
            entered.set()
            await release.wait()
        return rows

    monkeypatch.setattr(db.connection, "fetch_all", gated_read)
    pending = asyncio.create_task(db.integration.list_llm_providers({}))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        assert (
            await db.integration.update_llm_provider(
                {**created["messages"], "provider_name": "new"}
            )
        )["code"] == 0
        release.set()
        assert (await pending)["messages"][0]["provider_name"] == "old"
        current = (await db.integration.list_llm_providers({}))["messages"]
        assert current[0]["provider_name"] == "new"
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)
