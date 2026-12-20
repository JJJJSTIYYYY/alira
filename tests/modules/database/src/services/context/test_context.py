"""Context entry-point snapshots, branch projections and cache ownership."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from alira.modules.agent.src.shared.model.message import AliraUserMessage
from alira.modules.database.src.helper.cache_keys import build_conversation_key
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.context import ContextService
from alira.modules.database.src.services.context import service as context_module


def context_service(cache):
    context = ContextService(SimpleNamespace(fetch_all=AsyncMock(return_value=[{"id": 1}])), cache)
    return context


@pytest.fixture
def payload():
    return {"user_uid": "user-1", "conversation_uid": "conversation-1"}


@pytest.mark.parametrize("as_object", [False, True])
async def test_append_persists_and_caches_a_private_snapshot(
    payload, message_row, as_object
):
    source = message_row("node-1", "-", 1, metadata={"nested": {"score": 1}})
    payload["message"] = AliraUserMessage.from_record(source) if as_object else source
    original = deepcopy(payload)
    persisted = []

    async def persist(request, table):
        persisted.append(deepcopy(request))
        return {
            "code": 0,
            "success": True,
            "messages": {"msg_cursor": 3, "timestamp": "2026-01-01T00:00:00"},
        }

    cache = CacheService()
    memo_key = build_conversation_key(payload)
    chain_key = build_conversation_key(payload, prefix="chain")
    cache.set(memo_key, [])
    cache.set(chain_key, ["-", "old-child"])
    writer = AsyncMock(side_effect=persist)
    context = context_service(cache)
    context.writer.append = writer
    result = await context.append_message(payload)

    assert result == {"code": 0, "success": True, "messages": {}}
    assert payload == original
    written = writer.await_args.args[0]
    assert written is not payload
    assert written["message"] is not payload["message"]
    expected_source = (
        original["message"].to_record() if as_object else original["message"]
    )
    assert persisted == [{**original, "message": expected_source}]
    cached = cache.get(memo_key)[0]
    assert cached == {
        **expected_source,
        "user_uid": payload["user_uid"],
        "conversation_uid": payload["conversation_uid"],
        "msg_cursor": 3,
        "timestamp": "2026-01-01T00:00:00",
        "is_deleted": False,
    }
    assert cache.get(chain_key) == ["-", "node-1"]
    cached["metadata"]["nested"]["score"] = 99
    assert payload == original


@pytest.mark.parametrize("as_object", [False, True])
async def test_append_snapshot_survives_mutation_while_persistence_is_awaited(
    payload, message_row, as_object
):
    source = message_row("node-1", "-", 1, metadata={"nested": {"score": 1}})
    payload["message"] = AliraUserMessage.from_record(source) if as_object else source
    entered = asyncio.Event()
    release = asyncio.Event()

    async def persist(request, table):
        snapshot = deepcopy(request["message"])
        entered.set()
        await release.wait()
        assert request["message"] == snapshot
        return {"code": 0, "success": True, "messages": {"msg_cursor": 1}}

    cache = CacheService()
    key = build_conversation_key(payload)
    cache.set(key, [])
    context = context_service(cache)
    context.writer.append = AsyncMock(side_effect=persist)
    task = asyncio.create_task(context.append_message(payload))
    await entered.wait()
    if as_object:
        payload["message"].content[0].text = "changed"
        payload["message"].metadata["nested"]["score"] = 2
    else:
        payload["message"]["content"][0]["text"] = "changed"
        payload["message"]["metadata"]["nested"]["score"] = 2
    release.set()

    assert (await task)["code"] == 0
    assert cache.get(key)[0]["content"] == [{"type": "text", "text": "node-1:1"}]
    assert cache.get(key)[0]["metadata"]["nested"]["score"] == 1


@pytest.mark.parametrize("code", [2001, 5000])
async def test_failed_append_preserves_cached_messages_and_chain(
    payload, message_row, code
):
    payload["message"] = message_row("node-1", "-", 1)
    cache = CacheService()
    memo_key = build_conversation_key(payload)
    chain_key = build_conversation_key(payload, prefix="chain")
    cache.set(memo_key, ["old-message"])
    cache.set(chain_key, ["old-node"])
    rejection = {"code": code, "success": code != 5000, "messages": "rejected"}

    context = context_service(cache)
    context.writer.append = AsyncMock(return_value=rejection)
    result = await context.append_message(payload)

    assert result == rejection
    assert cache.get(memo_key) == ["old-message"]
    assert cache.get(chain_key) == ["old-node"]


async def test_append_does_not_fill_a_missing_conversation_cache(payload, message_row):
    payload["message"] = message_row("node-1", "-", 1)
    cache = CacheService()
    context = context_service(cache)
    context.writer.append = AsyncMock(
        return_value={"success": True, "messages": {"msg_cursor": 1}}
    )
    result = await context.append_message(payload)

    assert result["code"] == 0
    assert len(cache) == 0


@pytest.mark.parametrize("code", [0, 2001, 5000])
async def test_delete_invalidates_messages_only_after_success(payload, code):
    payload["messages"] = ["node-1"]
    cache = CacheService()
    memo_key = build_conversation_key(payload)
    chain_key = build_conversation_key(payload, prefix="chain")
    cache.set(memo_key, ["message"])
    cache.set(chain_key, ["node-1"])
    expected = {"code": code, "success": code != 5000, "messages": {}}

    async def persist(request):
        assert request is payload
        assert cache.get(memo_key) == ["message"]
        assert cache.get(chain_key) == ["node-1"]
        return expected

    context = context_service(cache)
    context._delete_message_records = AsyncMock(side_effect=persist)
    result = await context.delete_messages(payload)

    assert result == expected
    assert (cache.get(memo_key) is None) == (code == 0)
    assert cache.get(chain_key) == ["node-1"]


async def test_cached_branch_returns_selected_records_and_isolates_nested_values(
    payload, message_row
):
    rows = [
        message_row(
            f"n{index}",
            f"n{index - 1}" if index else "-",
            index + 1,
            metadata={"nested": {"value": index}},
        )
        for index in range(200)
    ]
    cache = CacheService()
    cache.set(build_conversation_key(payload), rows)

    result = await context_service(cache).list_messages(
        {**payload, "current_node_id": "n2"}
    )

    assert result["code"] == 0
    assert len(result["messages"]["messages"]) == 3
    first = result["messages"]["messages"][0]
    first.metadata["nested"]["value"] = "changed"
    first.content[0].origin.value["text"] = "changed origin"
    assert rows[0]["metadata"]["nested"]["value"] == 0
    assert rows[0]["content"][0]["text"] == "n0:1"


async def test_projection_keeps_its_input_stable_while_waiting_for_computation(
    payload, message_row, database_computer, monkeypatch
):
    entered, release = asyncio.Event(), asyncio.Event()

    async def queued_compute(function, *args, **kwargs):
        entered.set()
        await release.wait()
        return await database_computer.compute(function, *args, **kwargs)

    monkeypatch.setattr(
        context_module, "computer", SimpleNamespace(compute=queued_compute)
    )
    rows = [message_row("first", "-", 1)]
    cache = CacheService()
    cache.set(build_conversation_key(payload), rows)
    operation = asyncio.create_task(context_service(cache).list_messages(payload))
    try:
        await entered.wait()
        # A concurrent append extends the shared cache list while this read waits.
        rows.append(message_row("later", "first", 2))
    finally:
        release.set()
    result = await operation
    assert [message.node_id for message in result["messages"]["messages"]] == ["first"]
    assert len(cache.get(build_conversation_key(payload))) == 2


async def test_projection_preserves_native_fields_and_cached_values(
    payload, message_row
):
    rows = [
        message_row(
            "node-a", "-", 1, metadata={"score": 1}, extensions={"source": "json"}
        ),
        message_row("node-b", "-", 2),
        message_row(
            "node-c",
            "node-a",
            3,
            "assistant",
            content=[{"type": "text", "text": "null"}],
            item={"id": "item-1"},
        ),
    ]
    original = deepcopy(rows)
    cache = CacheService()
    cache.set(build_conversation_key(payload), rows)

    result = await context_service(cache).list_user_face_messages(
        {**payload, "current_node_id": "node-a"}
    )

    messages = result["messages"]["messages"]
    assert [message.node_id for message in messages] == ["node-a", "node-c"]
    assert messages[0].metadata == {"score": 1}
    assert messages[0].extensions == {"source": "json"}
    assert messages[1].content[0].text == "null"
    assert messages[1].item.id == "item-1"
    assert result["messages"]["branches"]["-"] == [
        {"node_id": "node-a", "cursor": 1},
        {"node_id": "node-b", "cursor": 2},
    ]
    assert rows == original


@pytest.mark.parametrize(
    ("method", "expected_nodes"),
    [
        ("list_messages", ["parent", "child"]),
        ("list_user_face_messages", ["parent", "child", "leaf"]),
    ],
)
async def test_cached_chain_reselects_branch_and_readers_respect_their_endpoint(
    payload, message_row, method, expected_nodes
):
    cache = CacheService()
    cache.set(
        build_conversation_key(payload),
        [
            message_row("parent", "-", 1),
            message_row("other", "-", 2),
            message_row("child", "parent", 3),
            message_row("leaf", "child", 4),
        ],
    )
    cache.set(build_conversation_key(payload, prefix="chain"), ["parent", "child"])
    leaf_executor = context_service(cache)

    result = await getattr(leaf_executor, method)({**payload, "current_node_id": "-"})

    assert [
        message.node_id for message in result["messages"]["messages"]
    ] == expected_nodes
    assert result["messages"]["current_chain"] == expected_nodes
    result["messages"]["current_chain"].append("external-mutation")
    assert (await leaf_executor.get_branch_chain(payload))["messages"] == expected_nodes
    chain_response = await leaf_executor.get_branch_chain(payload)
    chain_response["messages"].append("another-mutation")
    assert (await leaf_executor.get_branch_chain(payload))["messages"] == expected_nodes


@pytest.mark.parametrize("method", ["list_messages", "list_user_face_messages"])
async def test_reads_fill_cache_from_database_with_forward_cursor(
    payload, message_row, method
):
    rows = [message_row("node-1", "-", 1)]
    reader = AsyncMock(
        return_value={"code": 0, "success": True, "messages": rows, "next_cursor": 2}
    )
    cache = CacheService()
    leaf_executor = context_service(cache)
    leaf_executor._read_messages = reader

    first = await getattr(leaf_executor, method)(payload)
    assert first["code"] == 0
    assert first["messages"]["next_cursor"] == 2
    second = await getattr(leaf_executor, method)(payload)

    assert second["messages"]["cache_hit"] is True
    assert [message.node_id for message in second["messages"]["messages"]] == ["node-1"]
    reader.assert_awaited_once_with({**payload, "cursor": 1})
    assert cache.get(build_conversation_key(payload)) is rows


@pytest.mark.parametrize("method", ["list_messages", "list_user_face_messages"])
async def test_empty_message_lists_are_misses_and_errors_are_propagated(
    payload, method
):
    cache = CacheService()
    cache.set(build_conversation_key(payload), [])
    reader = AsyncMock(
        side_effect=lambda request: {"code": 0, "success": True, "messages": []}
    )
    leaf_executor = context_service(cache)
    leaf_executor._read_messages = reader

    for _ in range(2):
        result = await getattr(leaf_executor, method)(payload)
        assert result["messages"] == {
            "messages": [],
            "branches": {},
            "current_chain": [],
        }
    assert reader.await_count == 2
    reader.side_effect = RuntimeError("database failed")
    assert (await getattr(leaf_executor, method)(payload))["code"] == 5000


@pytest.mark.parametrize("method", ["search_messages", "search_messages_vec"])
async def test_search_returns_typed_messages_and_separate_conversation_details(
    payload, message_row, method
):
    row = message_row(
        "node-1",
        "-",
        1,
        conversation_uid="conversation-1",
        title="Demo",
        last_active_at="2026-01-01T00:00:00",
    )
    reader = AsyncMock(
        return_value={
            "code": 0,
            "success": True,
            "messages": [row],
            "next_cursor": None,
        }
    )
    leaf_executor = context_service(CacheService())
    setattr(
        leaf_executor,
        "_search_records_vec" if method == "search_messages_vec" else "_search_records",
        reader,
    )

    result = await getattr(leaf_executor, method)(payload)

    reader.assert_awaited_once_with(payload)
    assert isinstance(result["messages"]["messages"][0], AliraUserMessage)
    assert result["messages"]["conversations"] == {
        "conversation-1": {"title": "Demo", "last_active_at": "2026-01-01T00:00:00"}
    }
    assert result["messages"]["next_cursor"] is None
    rejection = {"code": 2001, "success": True, "messages": "User not found."}
    reader.return_value = rejection
    assert await getattr(leaf_executor, method)(payload) == rejection


async def test_deleting_another_branch_preserves_selection_on_the_next_read(
    payload, message_row
):
    selected = message_row("selected", "-", 1)
    other = message_row("other", "-", 2)
    latest = message_row("latest", "-", 3)
    cache = CacheService()
    cache.set(build_conversation_key(payload), [selected, other, latest])
    cache.set(build_conversation_key(payload, prefix="chain"), ["selected"])
    leaf_executor = context_service(cache)
    leaf_executor._delete_message_records = AsyncMock(
        return_value={"success": True, "messages": []}
    )
    leaf_executor._read_messages = AsyncMock(
        return_value={"success": True, "messages": [selected, latest]}
    )

    assert (await leaf_executor.delete_messages({**payload, "messages": ["other"]}))[
        "code"
    ] == 0
    result = await leaf_executor.list_messages({**payload, "current_node_id": "-"})

    assert [message.node_id for message in result["messages"]["messages"]] == [
        "selected"
    ]
    assert result["messages"]["current_chain"] == ["selected"]
