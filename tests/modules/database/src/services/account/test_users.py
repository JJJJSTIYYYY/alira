"""User identities, validation and account lookup contracts."""

from copy import deepcopy
from unittest.mock import AsyncMock
from uuid import UUID

import pytest


async def test_create_user_generates_an_id_without_mutating_the_payload(bundle):
    payload = {"user_name": "demo", "user_uid": "ignored", "password": "test-password"}
    original = deepcopy(payload)
    result = await bundle.account.create_user(payload)

    assert result["code"] == 0
    identity = result["messages"]
    assert UUID(identity["user_uid"]).hex == identity["user_uid"]
    assert identity["user_uid"] != "ignored"
    assert identity["user_name"] == "demo"
    assert payload == original
    assert (await bundle.account.get_user(identity))["messages"] == identity


@pytest.mark.parametrize("payload", [{}, {"user_name": ""}, {"user_name": " "}])
async def test_invalid_user_name_does_not_create_an_account(bundle, payload):
    assert (await bundle.account.create_user({**payload, "password": "test-password"}))[
        "code"
    ] == 1001
    assert (await bundle.account.list_all_user({}))["messages"] == []


async def test_lookups_match_names_and_ids_and_preserve_registration_order(bundle):
    first = (
        await bundle.account.create_user(
            {"user_name": "alice", "password": "test-password"}
        )
    )["messages"]
    second = (
        await bundle.account.create_user(
            {"user_name": "bob", "password": "test-password"}
        )
    )["messages"]
    for query in [first, {"user_name": "alice"}, {"user_uid": first["user_uid"]}]:
        assert (await bundle.account.get_user(query))["messages"] == first
    assert (
        await bundle.account.get_user(
            {"user_uid": first["user_uid"], "user_name": "bob"}
        )
    )["code"] == 2001
    assert (await bundle.account.get_user({"user_uid": "missing"}))["code"] == 2001
    assert (
        await bundle.account.create_user(
            {"user_name": "alice", "password": "test-password"}
        )
    )["code"] == 2002
    assert (await bundle.account.list_all_user({}))["messages"] == [first, second]


@pytest.mark.parametrize("method", ["get_user", "list_all_user"])
async def test_identity_read_failures_use_the_standard_result(
    bundle, monkeypatch, method
):
    monkeypatch.setattr(
        bundle.connection,
        "fetch_all",
        AsyncMock(side_effect=RuntimeError("database down")),
    )
    assert await getattr(bundle.account, method)({"user_name": "demo"}) == {
        "code": 5000,
        "success": False,
        "messages": "Internal database service error.",
    }


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"user_uid": "user-1"},
        {"user_uid": "user-1", "user_name": " "},
        {"user_uid": 1, "user_name": "name"},
    ],
)
async def test_account_rename_rejects_invalid_identifiers(bundle, payload):
    assert (await bundle.account.update_account(payload))["code"] == 1001


async def test_account_rename_reports_missing_accounts_and_name_conflicts(bundle):
    first = (
        await bundle.account.create_user({"user_name": "alice", "password": "secret"})
    )["messages"]
    await bundle.account.create_user({"user_name": "bob", "password": "secret"})
    assert (
        await bundle.account.update_account(
            {"user_uid": first["user_uid"], "user_name": "bob"}
        )
    )["code"] == 2002
    assert (await bundle.account.get_user(first))["messages"] == first
    assert (
        await bundle.account.update_account(
            {"user_uid": "missing", "user_name": "free"}
        )
    )["code"] == 2001
