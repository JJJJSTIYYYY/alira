"""Account credentials, private password storage and login token contracts."""

from copy import deepcopy
from time import time

import jwt
import pytest
from sqlalchemy import insert, select

from alira.modules.database.src.schema.tables import users
from alira.modules.database.src.shared import verify_token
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
        claims = verify_token(token)
        assert (claims.user_uid, claims.user_name) == (identity["user_uid"], "alice")
        assert claims.issued_at <= time() < claims.expires_at
        assert claims.expires_at - claims.issued_at == 3600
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


async def test_missing_wrong_and_unset_credentials_share_one_rejection(
    bundle, token_settings
):
    created = await bundle.account.create_user(
        {"user_name": "alice", "password": "correct"}
    )
    await bundle.connection.execute(
        insert(users).values(user_uid="legacy", user_name="legacy")
    )
    for payload in (
        {"user_name": "alice", "password": "incorrect"},
        {"user_name": "missing", "password": "correct"},
        {"user_name": "legacy", "password": "correct"},
        {
            "user_uid": created["messages"]["user_uid"],
            "user_name": "other",
            "password": "correct",
        },
    ):
        assert await bundle.account.verify_user(payload) == business_error_result(
            StoreCode.AUTHENTICATION_FAILED
        )


async def test_login_does_not_create_users_and_reports_unconfigured_signing(
    bundle, token_settings, monkeypatch
):
    assert (
        await bundle.account.verify_user({"user_name": "missing", "password": "secret"})
    )["code"] == 2006
    assert (await bundle.account.list_all_user({}))["messages"] == []
    await bundle.account.create_user({"user_name": "alice", "password": "secret"})
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "")
    assert (
        await bundle.account.verify_user({"user_name": "alice", "password": "secret"})
    )["code"] == 5000
    # The database itself does not enforce token authentication.
    identity = (await bundle.account.get_user({"user_name": "alice"}))["messages"]
    assert (await bundle.account.create_conversation(identity))["code"] == 0
