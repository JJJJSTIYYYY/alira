"""Public token authentication uses live account state through real bus events."""

import subprocess
import sys
from time import time

import jwt
import pytest

from alira.kernel.comlink import bus
from alira.modules.database.src.database_host import DatabaseHost
from alira.modules.database.src.helper.token import issue_token
from alira.modules.database.src.manager import StoreManager
from alira.modules.database.src.shared import (
    StoreCode,
    StoreError,
    TokenAuthenticationError,
    TokenConfigurationError,
    verify_token,
)
from alira.shared.type import ModuleNotLoadedError


@pytest.fixture
async def auth_store(tmp_path):
    store = StoreManager(db_path=tmp_path / "auth.sqlite3", worker_count=4)
    host = DatabaseHost(store)
    await host.start()
    bus.handle(host)
    try:
        yield store
    finally:
        await bus.aunhandle(host)
        await host.stop()


@pytest.fixture
async def authenticated_account(auth_store, token_settings):
    created = await auth_store.query(
        "account.create_user", {"user_name": "alice", "password": "old password"}
    )
    identity = created["messages"]
    login = await auth_store.query(
        "account.verify_user", {**identity, "password": "old password"}
    )
    return identity, login["messages"]["token"]


async def test_active_and_previous_keys_allow_rotation_without_reissuing_tokens(
    token_settings, monkeypatch, authenticated_account
):
    identity, _ = authenticated_account
    token_a = issue_token(identity["user_uid"], "alice", 0)
    old_key = token_settings.JWT_ACTIVE_SECRET
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_KEY_ID", "key-b")
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "test-current-key-b-" * 3)
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_KEY_ID", "key-a")
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_SECRET", old_key)
    token_b = issue_token(identity["user_uid"], "alice", 0)
    assert (await verify_token(token_a)).user_uid == identity["user_uid"]
    assert (await verify_token(token_b)).user_name == "alice"
    assert jwt.get_unverified_header(token_b)["kid"] == "key-b"
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_KEY_ID", "")
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_SECRET", "")
    with pytest.raises(TokenAuthenticationError):
        await verify_token(token_a)
    assert (await verify_token(token_b)).user_uid == identity["user_uid"]


@pytest.mark.parametrize(
    "change",
    [
        {"exp": 1},
        {"iat": int(time()) + 86400},
        {"iss": "other"},
        {"aud": "other"},
        {"sub": ""},
        {"user_name": None},
        {"exp": None},
        {"token_version": 1},
        {"token_version": -1},
        {"token_version": True},
        {"token_version": "0"},
    ],
)
async def test_invalid_claims_are_rejected(
    token_settings, change, authenticated_account
):
    identity, _ = authenticated_account
    claims = {
        "sub": identity["user_uid"],
        "user_name": "alice",
        "token_version": 0,
        "iat": int(time()) - 5,
        "exp": int(time()) + 3600,
        "iss": "alira.database",
        "aud": "alira",
    }
    claims.update(change)
    token = jwt.encode(
        claims,
        token_settings.JWT_ACTIVE_SECRET,
        algorithm="HS256",
        headers={"kid": "key-a"},
    )
    with pytest.raises(TokenAuthenticationError):
        await verify_token(token)


async def test_missing_claim_unknown_key_and_wrong_signature_are_rejected(
    token_settings, authenticated_account
):
    identity, _ = authenticated_account
    claims = jwt.decode(
        issue_token(identity["user_uid"], "alice", 0),
        token_settings.JWT_ACTIVE_SECRET,
        algorithms=["HS256"],
        audience="alira",
    )
    for field in ("sub", "user_name", "iat", "exp", "iss", "aud", "token_version"):
        incomplete = {name: value for name, value in claims.items() if name != field}
        token = jwt.encode(
            incomplete,
            token_settings.JWT_ACTIVE_SECRET,
            algorithm="HS256",
            headers={"kid": "key-a"},
        )
        with pytest.raises(TokenAuthenticationError):
            await verify_token(token)
    for key, headers in (
        (token_settings.JWT_ACTIVE_SECRET, {"kid": "unknown"}),
        ("different-test-signing-secret-" * 3, {"kid": "key-a"}),
        (token_settings.JWT_ACTIVE_SECRET, {}),
    ):
        token = jwt.encode(claims, key, algorithm="HS256", headers=headers)
        with pytest.raises(TokenAuthenticationError):
            await verify_token(token)


@pytest.mark.parametrize("token", [None, "", "Bearer abc", "not-a-token", 123])
async def test_missing_and_malformed_tokens_are_rejected(
    token_settings, token, auth_store
):
    with pytest.raises(TokenAuthenticationError):
        await verify_token(token)


@pytest.mark.parametrize(
    "settings",
    [
        {"JWT_ACTIVE_SECRET": None},
        {"JWT_ACTIVE_SECRET": "too short"},
        {
            "JWT_ACTIVE_SECRET": "",
            "JWT_PREVIOUS_KEY_ID": "key-b",
            "JWT_PREVIOUS_SECRET": "other-test-secret-" * 3,
        },
        {
            "JWT_PREVIOUS_KEY_ID": "key-a",
            "JWT_PREVIOUS_SECRET": "other-test-secret-" * 3,
        },
        {"JWT_PREVIOUS_KEY_ID": "key-b"},
    ],
)
def test_invalid_key_configuration_has_no_fallback(
    token_settings, monkeypatch, settings
):
    for name, value in settings.items():
        monkeypatch.setattr(token_settings, name, value)
    with pytest.raises(TokenConfigurationError):
        issue_token("user-1", "alice", 0)
    assert not token_settings.JWT_KEY_FILE.exists()


def test_shared_auth_import_does_not_load_configuration_services_or_dependencies():
    script = """
import sys
import inspect
from alira.modules.database.src import shared
from alira.modules.database.src.shared import verify_token
assert inspect.iscoroutinefunction(verify_token)
assert not hasattr(shared, "require_token")
assert not any(name in sys.modules for name in ("jwt", "sqlalchemy", "my_llm", "pydantic"))
assert "alira.modules.database.config" not in sys.modules
assert not any(name.startswith("alira.modules.database.src.services") for name in sys.modules)
"""
    subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )


async def test_password_updates_revoke_only_the_account_tokens_without_waiting_for_expiry(
    auth_store, authenticated_account, token_settings, monkeypatch
):
    from alira.modules.database.src.helper import token as token_module

    timestamp = int(time())
    monkeypatch.setattr(token_module, "time", lambda: timestamp)
    identity, old_token = authenticated_account
    await auth_store.query(
        "account.create_user", {"user_name": "bob", "password": "bob password"}
    )
    bob_login = await auth_store.query(
        "account.verify_user", {"user_name": "bob", "password": "bob password"}
    )
    bob_token = bob_login["messages"]["token"]
    payload = {"user_uid": identity["user_uid"], "new_password": "new password"}
    assert (await auth_store.query("account.update_password", payload))["code"] == 0
    assert payload["new_password"] == "new password"
    with pytest.raises(TokenAuthenticationError):
        await verify_token(old_token)
    assert (await verify_token(bob_token)).user_name == "bob"
    assert (
        await auth_store.query(
            "account.verify_user", {**identity, "password": "old password"}
        )
    )["code"] == 2006
    login = await auth_store.query(
        "account.verify_user", {**identity, "password": "new password"}
    )
    new_token = login["messages"]["token"]
    claims = await verify_token(new_token)
    assert (claims.user_uid, claims.token_version) == (identity["user_uid"], 1)
    assert claims.issued_at == timestamp
    # Reusing the same password still revokes the preceding account version.
    assert (await auth_store.query("account.update_password", payload))["code"] == 0
    with pytest.raises(TokenAuthenticationError):
        await verify_token(new_token)


async def test_revocation_is_visible_to_other_connections_and_survives_restart(
    auth_store, authenticated_account, token_settings, tmp_path
):
    identity, old_token = authenticated_account
    second_store = StoreManager(db_path=tmp_path / "auth.sqlite3")
    try:
        assert (
            await second_store.query(
                "account.update_password",
                {"user_uid": identity["user_uid"], "new_password": "new password"},
            )
        )["code"] == 0
        with pytest.raises(TokenAuthenticationError):
            await verify_token(old_token)
        await auth_store.stop()
        await auth_store.start()
        with pytest.raises(TokenAuthenticationError):
            await verify_token(old_token)
        login = await auth_store.query(
            "account.verify_user", {**identity, "password": "new password"}
        )
        assert (await verify_token(login["messages"]["token"])).token_version == 1
    finally:
        await second_store.stop()


async def test_public_token_verification_still_accepts_tokens_after_account_rename(
    auth_store, authenticated_account
):
    identity, token = authenticated_account
    assert (
        await auth_store.query(
            "account.update_account",
            {"user_uid": identity["user_uid"], "user_name": "renamed"},
        )
    )["code"] == 0
    claims = await verify_token(token)
    assert claims.user_uid == identity["user_uid"]
    assert claims.user_name == "alice"
    assert claims.token_version == 0


async def test_deleting_an_account_revokes_its_tokens_and_reusing_the_name_does_not_restore_them(
    auth_store, authenticated_account, token_settings
):
    identity, old_token = authenticated_account
    assert (
        await auth_store.query(
            "account.delete_account",
            {"user_uid": identity["user_uid"], "forever": True},
        )
    )["code"] == 0
    with pytest.raises(TokenAuthenticationError):
        await verify_token(old_token)
    recreated = await auth_store.query(
        "account.create_user", {"user_name": "alice", "password": "fresh password"}
    )
    assert recreated["messages"]["user_uid"] != identity["user_uid"]
    with pytest.raises(TokenAuthenticationError):
        await verify_token(old_token)
    login = await auth_store.query(
        "account.verify_user", {"user_name": "alice", "password": "fresh password"}
    )
    assert (await verify_token(login["messages"]["token"])).user_uid == recreated[
        "messages"
    ]["user_uid"]


async def test_verification_requires_a_running_database(token_settings):
    token = issue_token("user-1", "alice", 0)
    with pytest.raises(ModuleNotLoadedError):
        await verify_token(token)


async def test_database_configuration_fault_is_not_an_authentication_rejection(
    authenticated_account, token_settings, monkeypatch
):
    _, token = authenticated_account
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "short")
    with pytest.raises(StoreError) as error:
        await verify_token(token)
    assert not isinstance(error.value, TokenAuthenticationError)
    assert error.value.code == StoreCode.INTERNAL_ERROR
