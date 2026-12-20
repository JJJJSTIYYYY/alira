"""Account credentials, private password storage and login token contracts."""

import asyncio
from copy import deepcopy
from time import time
from types import SimpleNamespace

import jwt
import pytest
from sqlalchemy import event, select

from alira.modules.database.src.schema.tables import users
from alira.modules.database.src.services.account import service as account_module
from alira.modules.database.src.utils.errors import StoreCode, business_error_result


async def test_login_returns_a_signed_identity_without_mutating_credentials(
    bundle, token_settings
):
    payload = {"user_name": "alice", "password": "  a secret 密码  "}
    original = deepcopy(payload)
    created = await bundle.account.create_user(payload)
    identity = created["messages"]
    for identifiers in (
        {"user_name": "alice"},
        {"user_uid": identity["user_uid"]},
        identity,
    ):
        result = await bundle.account.verify_user(
            {**identifiers, "password": payload["password"]}
        )
        assert result["code"] == 0
        assert set(result["messages"]) == {"token"}
        token = result["messages"]["token"]
        claims = (await bundle.account.verify_token({"token": token}))["messages"]
        assert (claims["user_uid"], claims["user_name"]) == (
            identity["user_uid"],
            "alice",
        )
        assert claims["issued_at"] <= time() < claims["expires_at"]
        assert claims["expires_at"] - claims["issued_at"] == 3600
        decoded = jwt.decode(
            token,
            token_settings.JWT_ACTIVE_SECRET,
            algorithms=["HS256"],
            issuer="alira.database",
            audience="alira",
        )
        assert decoded["sub"] == identity["user_uid"]
        assert jwt.get_unverified_header(token)["kid"] == "key-a"
    assert payload == original
    assert (await bundle.account.get_user(identity))["messages"] == identity
    assert (await bundle.account.list_all_user({}))["messages"] == [identity]


async def test_passwords_are_salted_and_never_returned_from_identity_reads(bundle):
    identities = []
    for name in ("alice", "bob"):
        result = await bundle.account.create_user(
            {"user_name": name, "password": "same password"}
        )
        identities.append(result["messages"])
    records = await bundle.connection.fetch_all(select(users.c.password))
    assert all(row["password"] != "same password" for row in records)
    assert records[0]["password"] != records[1]["password"]
    assert (await bundle.account.list_all_user({}))["messages"] == identities


@pytest.mark.parametrize("password", [None, "", 123, "x" * 1025])
async def test_registration_and_login_reject_invalid_passwords(bundle, password):
    payload = {"user_name": "alice", "password": password}
    assert await bundle.account.create_user(payload) == business_error_result(
        StoreCode.INVALID_PAYLOAD
    )
    assert await bundle.account.verify_user(payload) == business_error_result(
        StoreCode.INVALID_PAYLOAD
    )
    assert (await bundle.account.list_all_user({}))["messages"] == []


async def test_password_is_required_for_registration_and_login(bundle):
    assert (await bundle.account.create_user({"user_name": "alice"}))["code"] == 1001
    assert (await bundle.account.verify_user({"user_name": "alice"}))["code"] == 1001


async def test_missing_and_wrong_credentials_share_one_rejection(
    bundle, token_settings
):
    created = await bundle.account.create_user(
        {"user_name": "alice", "password": "correct"}
    )
    for payload in (
        {"user_name": "alice", "password": "incorrect"},
        {"user_name": "missing", "password": "correct"},
        {
            "user_uid": created["messages"]["user_uid"],
            "user_name": "other",
            "password": "correct",
        },
    ):
        assert await bundle.account.verify_user(payload) == business_error_result(
            StoreCode.AUTHENTICATION_FAILED
        )


async def test_login_generates_keys_only_for_valid_credentials_and_reports_invalid_config(
    bundle, token_settings, monkeypatch
):
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "")
    assert (
        await bundle.account.verify_user({"user_name": "missing", "password": "secret"})
    )["code"] == 2006
    assert (await bundle.account.list_all_user({}))["messages"] == []
    assert not token_settings.JWT_KEY_FILE.exists()
    await bundle.account.create_user({"user_name": "alice", "password": "secret"})
    result = await bundle.account.verify_user(
        {"user_name": "alice", "password": "secret"}
    )
    assert result["code"] == 0
    assert (await bundle.account.verify_token({"token": result["messages"]["token"]}))[
        "messages"
    ]["user_name"] == "alice"
    assert token_settings.JWT_KEY_FILE.exists()
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "too short")
    assert (
        await bundle.account.verify_user({"user_name": "alice", "password": "secret"})
    )["code"] == 5000
    # The database itself does not enforce token authentication.
    identity = (await bundle.account.get_user({"user_name": "alice"}))["messages"]
    assert (await bundle.account.create_conversation(identity))["code"] == 0


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"new_password": "new"},
        {"user_uid": " "},
        {"user_uid": 1, "new_password": "new"},
        {"user_uid": "user-1", "new_password": None},
        {"user_uid": "user-1", "new_password": ""},
        {"user_uid": "user-1", "new_password": "x" * 1025},
    ],
)
async def test_password_update_rejects_invalid_payloads(bundle, payload):
    original = deepcopy(payload)
    assert (await bundle.account.update_password(payload))["code"] == 1001
    assert payload == original


@pytest.mark.parametrize(
    "payload", [{}, {"user_uid": ""}, {"user_uid": None}, {"user_uid": 1}]
)
async def test_account_deletion_rejects_invalid_payloads(bundle, payload):
    assert (await bundle.account.delete_account(payload))["code"] == 1001


async def test_account_mutations_report_missing_targets(bundle):
    assert (
        await bundle.account.update_password(
            {"user_uid": "missing", "new_password": "new"}
        )
    )["code"] == 2001
    assert (await bundle.account.delete_account({"user_uid": "missing"}))[
        "code"
    ] == 2001


async def test_account_soft_deletion_revokes_tokens_and_invalidates_owned_cache(
    bundle, token_settings
):
    created = await bundle.account.create_user(
        {"user_name": "alice", "password": "old"}
    )
    identity = created["messages"]
    login = await bundle.account.verify_user({**identity, "password": "old"})
    before = await bundle.connection.fetch_all(select(users))
    memo_key = f"memo:{identity['user_uid']}:conversation"
    chain_key = f"chain:{identity['user_uid']}:conversation"
    bundle.cache.set(memo_key, ["message"])
    bundle.cache.set(chain_key, ["node"])

    assert (await bundle.account.delete_account(identity))["code"] == 0

    after = await bundle.connection.fetch_all(select(users))
    assert after == [
        {**before[0], "is_deleted": 1, "token_version": before[0]["token_version"] + 1}
    ]
    assert bundle.cache.get(memo_key) is None
    assert bundle.cache.get(chain_key) is None
    assert (
        await bundle.account.verify_token({"token": login["messages"]["token"]})
    )["code"] == StoreCode.AUTHENTICATION_FAILED


@pytest.mark.parametrize("action", ["update_password", "delete_account"])
async def test_login_rechecks_credentials_after_concurrent_account_mutation(
    bundle, token_settings, monkeypatch, action
):
    created = await bundle.account.create_user(
        {"user_name": "alice", "password": "old"}
    )
    identity = created["messages"]
    started, release = asyncio.Event(), asyncio.Event()
    compute = account_module.computer.compute

    async def blocked_verification(function, *args):
        result = await compute(function, *args)
        if function is account_module.verify_password:
            started.set()
            await release.wait()
        return result

    monkeypatch.setattr(
        account_module, "computer", SimpleNamespace(compute=blocked_verification)
    )
    pending = asyncio.create_task(
        bundle.account.verify_user({**identity, "password": "old"})
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
        result = await getattr(bundle.account, action)(
            {"user_uid": identity["user_uid"], "new_password": "new"}
        )
        assert result["code"] == 0
        release.set()
        assert (await asyncio.wait_for(pending, timeout=5))["code"] == 2006
    finally:
        release.set()
        await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.parametrize(
    "action, sql",
    [
        ("update_password", "UPDATE users"),
        ("delete_account", "UPDATE users"),
        ("delete_account", "DELETE FROM users"),
    ],
)
async def test_failed_account_mutation_preserves_credentials_tokens_and_cache(
    bundle, token_settings, action, sql
):
    created = await bundle.account.create_user(
        {"user_name": "alice", "password": "old"}
    )
    identity = created["messages"]
    login = await bundle.account.verify_user({**identity, "password": "old"})
    token = login["messages"]["token"]
    cache_key = f"memo:{identity['user_uid']}:conversation"
    cached = {"unchanged": True}
    bundle.cache.set(cache_key, cached)

    def fail_after_write(_conn, _cursor, statement, _params, _context, _many):
        if statement.startswith(sql):
            raise RuntimeError("force account transaction rollback")

    engine = bundle.connection.engine.sync_engine
    event.listen(engine, "after_cursor_execute", fail_after_write)
    try:
        result = await getattr(bundle.account, action)(
            {
                "user_uid": identity["user_uid"],
                "new_password": "new",
                "forever": sql.startswith("DELETE"),
            }
        )
        assert result["code"] == 5000
    finally:
        event.remove(engine, "after_cursor_execute", fail_after_write)
    assert (await bundle.account.verify_token({"token": token}))["code"] == 0
    assert (await bundle.account.verify_user({**identity, "password": "old"}))[
        "code"
    ] == 0
    assert bundle.cache.get(cache_key) is cached
