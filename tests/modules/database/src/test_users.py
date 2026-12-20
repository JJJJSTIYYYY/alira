"""Public local-user registration, lookup, and database response contracts."""

import asyncio
from uuid import UUID

import pytest

from alira.modules.database.src import StoreManager
from alira.modules.database.src.utils.errors import (
    StoreCode,
    business_error_result,
    failure_result,
)


@pytest.fixture
async def store(tmp_path):
    manager = StoreManager(
        db_path=tmp_path / "users.sqlite3",
        worker_count=2,
    )
    try:
        yield manager
    finally:
        await manager.stop()


async def test_registration_login_listing_and_restart(store, token_settings):
    assert await store.query("account.list_all_user", {}) == {
        "success": True,
        "code": 0,
        "messages": [],
    }
    payload = {
        "user_name": "alice",
        "user_uid": "caller-supplied",
        "password": "test-password",
    }
    created = await store.query("account.create_user", payload)
    identity = created["messages"]
    assert created == {"success": True, "code": 0, "messages": identity}
    assert set(identity) == {"user_uid", "user_name"}
    assert UUID(identity["user_uid"]).version == 4
    assert identity["user_name"] == "alice"
    assert payload == {
        "user_name": "alice",
        "user_uid": "caller-supplied",
        "password": "test-password",
    }
    for lookup in (
        {"user_uid": identity["user_uid"]},
        {"user_name": "alice"},
        identity,
    ):
        assert await store.query("account.get_user", lookup) == created
    assert await store.query(
        "account.get_user", {"user_uid": "missing", "user_name": "alice"}
    ) == business_error_result(StoreCode.USER_NOT_FOUND)
    second = await store.query(
        "account.create_user", {"user_name": "bob", "password": "test-password"}
    )
    assert second["messages"]["user_uid"] != identity["user_uid"]
    assert await store.query(
        "account.get_user", {"user_uid": identity["user_uid"], "user_name": "bob"}
    ) == business_error_result(StoreCode.USER_NOT_FOUND)
    await store.stop()
    assert await store.query("account.get_user", {"user_name": "alice"}) == created
    login = await store.query(
        "account.verify_user", {"user_name": "alice", "password": "test-password"}
    )
    token = login["messages"]["token"]
    assert (await store.query("account.verify_token", {"token": token}))["messages"][
        "user_uid"
    ] == identity["user_uid"]
    await store.stop()
    await store.start()
    assert (await store.query("account.verify_token", {"token": token}))["messages"][
        "user_uid"
    ] == identity["user_uid"]
    assert await store.query("account.list_all_user", {}) == {
        "success": True,
        "code": 0,
        "messages": [identity, second["messages"]],
    }
    assert await store.query("ensure_user_exists", identity) == failure_result(
        StoreCode.UNKNOWN_ACTION
    )


@pytest.mark.parametrize(
    "payload",
    [{}, {"user_name": ""}, {"user_name": "  "}, {"user_name": None}, {"user_name": 1}],
)
async def test_registration_rejects_invalid_names(store, payload):
    assert await store.query(
        "account.create_user", {**payload, "password": "test-password"}
    ) == business_error_result(StoreCode.INVALID_PAYLOAD)
    assert (await store.query("account.list_all_user", {}))["messages"] == []


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"user_uid": ""},
        {"user_name": " "},
        {"user_uid": None},
        {"user_name": 1},
        {"user_name": "alice", "user_uid": None},
    ],
)
async def test_identity_lookup_rejects_invalid_identifiers(store, payload):
    assert await store.query("account.get_user", payload) == business_error_result(
        StoreCode.INVALID_PAYLOAD
    )


@pytest.mark.parametrize("payload", [{"user_uid": "missing"}, {"user_name": "missing"}])
async def test_identity_lookup_fails_for_unknown_users(store, payload):
    assert await store.query("account.get_user", payload) == business_error_result(
        StoreCode.USER_NOT_FOUND
    )


async def test_concurrent_duplicate_registration_has_one_winner(store):
    results = await asyncio.gather(
        *(
            store.query(
                "account.create_user",
                {"user_name": "alice", "password": "test-password"},
            )
            for _ in range(8)
        )
    )
    assert sum(result["code"] == 0 for result in results) == 1
    assert all(
        result == business_error_result(StoreCode.USER_ALREADY_EXISTS)
        for result in results
        if result["code"] != 0
    )
    assert len((await store.query("account.list_all_user", {}))["messages"]) == 1


async def test_every_registered_action_uses_the_public_envelope(store):
    await store.start()
    actions = [
        f"{name}.{alias}"
        for name, definition in store._state.runtime._definitions.items()
        for alias in definition.handlers
    ]
    assert actions
    assert "account.ensure_user_exists" not in actions
    for action in actions:
        result = await store.query(action, {})
        assert set(result) == {"success", "code", "messages"}, (action, result)
        assert type(result["success"]) is bool
        assert type(result["code"]) is int
        if result["code"] == 0:
            assert result["success"] is True
            assert isinstance(result["messages"], (dict, list)), (action, result)
        elif result["success"]:
            assert result == business_error_result(StoreCode(result["code"])), (
                action,
                result,
            )
        else:
            assert result == failure_result(StoreCode(result["code"])), (action, result)


async def test_actions_require_the_registered_service_prefix(store):
    for action in (
        "create_user",
        "list_all_user",
        "missing.list_all_user",
        "account.start",
    ):
        assert await store.query(action, {}) == failure_result(StoreCode.UNKNOWN_ACTION)
