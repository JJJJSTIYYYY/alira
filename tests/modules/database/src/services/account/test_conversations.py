"""Conversation ownership, metadata updates and committed deletion cleanup."""

from copy import deepcopy
from unittest.mock import AsyncMock

import pytest

from alira.modules.database.src.helper.cache_keys import build_conversation_key
from tests.modules.database.service_support import create_user_and_conversation


async def test_conversation_foreign_key_rejects_unknown_user(bundle):
    assert await bundle.account.create_conversation({"user_uid": "missing"}) == {
        "success": False,
        "code": 3001,
        "messages": "Database constraint violation.",
    }
    assert (await bundle.account.list_conversations({"user_uid": "missing"}))[
        "messages"
    ] == []


@pytest.mark.parametrize("fails", [False, True])
async def test_deletion_invalidates_messages_only_after_persistence(
    bundle, monkeypatch, fails
):
    await create_user_and_conversation(bundle, monkeypatch)
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    original = deepcopy(payload)
    memo_key = build_conversation_key(payload)
    chain_key = build_conversation_key(payload, prefix="chain")
    bundle.cache.set(memo_key, ["cached-message"])
    bundle.cache.set(chain_key, ["cached-node"])
    execute = bundle.connection.execute

    async def persist(statement):
        assert bundle.cache.get(memo_key) == ["cached-message"]
        assert bundle.cache.get(chain_key) == ["cached-node"]
        if fails:
            raise RuntimeError("write failed")
        return await execute(statement)

    monkeypatch.setattr(bundle.connection, "execute", persist)
    result = await bundle.account.delete_conversation(payload)
    assert result["code"] == (5000 if fails else 0)
    assert (bundle.cache.get(memo_key) is None) == (not fails)
    assert (bundle.cache.get(chain_key) is None) == (not fails)
    assert payload == original
    rows = (await bundle.account.list_conversations(payload))["messages"]
    assert bool(rows) == fails


async def test_nondeletion_updates_preserve_cache(bundle, monkeypatch):
    await create_user_and_conversation(bundle, monkeypatch)
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1", "title": "Updated"}
    key = build_conversation_key(payload)
    bundle.cache.set(key, ["message"])
    assert (await bundle.account.update_conversation(payload))["code"] == 0
    assert bundle.cache.get(key) == ["message"]
    assert (await bundle.account.get_conversation(payload))["messages"][0][
        "title"
    ] == "Updated"


async def test_updates_do_not_delete_or_restore_conversations(bundle, monkeypatch):
    await create_user_and_conversation(bundle, monkeypatch)
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    key = build_conversation_key(payload)
    cached = ["message"]
    bundle.cache.set(key, cached)
    assert (await bundle.account.update_conversation({**payload, "is_deleted": True}))[
        "code"
    ] == 0
    assert (await bundle.account.get_conversation(payload))["messages"]
    assert bundle.cache.get(key) is cached
    assert (await bundle.account.delete_conversation(payload))["code"] == 0
    assert (await bundle.account.update_conversation({**payload, "is_deleted": False}))[
        "code"
    ] == 0
    assert (await bundle.account.get_conversation(payload))["messages"] == []


@pytest.mark.parametrize("method", ["list_conversations", "get_conversation"])
async def test_reader_failures_are_normalized(bundle, monkeypatch, method):
    monkeypatch.setattr(
        bundle.connection,
        "fetch_all",
        AsyncMock(side_effect=RuntimeError("read failed")),
    )
    assert (
        await getattr(bundle.account, method)(
            {"user_uid": "user-1", "conversation_uid": "conv-1"}
        )
    )["code"] == 5000
