"""Provider and MCP cache snapshots, identifiers and commit-based invalidation."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest

from alira.modules.database.src.helper.cache_keys import build_resource_key
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.integration import IntegrationService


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
async def test_mutations_only_invalidate_after_committed_writes(
    method, payload, targets, fails
):
    cache = CacheService()
    keys = [
        build_resource_key({"cache_group": group, "cache_key": key})
        for group, key in targets
    ]
    for key in keys:
        cache.set(key, ["old"])
    other_key = build_resource_key({"cache_group": "unrelated", "cache_key": "all"})
    cache.set(other_key, ["preserved"])

    async def persist(statement):
        assert all(cache.get(key) == ["old"] for key in keys)
        if fails:
            raise RuntimeError("write failed")
        return 1

    service = IntegrationService(
        SimpleNamespace(execute=AsyncMock(side_effect=persist)), cache
    )
    result = await getattr(service, method)(payload)
    assert result["code"] == (5000 if fails else 0)
    assert all((cache.get(key) is None) == (not fails) for key in keys)
    assert cache.get(other_key) == ["preserved"]
