"""Public stateless token verification and optional function authentication."""

import inspect
import subprocess
import sys
from time import time

import jwt
import pytest

from alira.modules.database.src.helper.token import issue_token
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.shared import (
    TokenAuthenticationError,
    TokenConfigurationError,
    require_token,
    verify_token,
)


def test_active_and_previous_keys_allow_rotation_without_reissuing_tokens(
    token_settings, monkeypatch
):
    token_a = issue_token("user-1", "alice")
    old_key = token_settings.JWT_ACTIVE_SECRET
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_KEY_ID", "key-b")
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "test-current-key-b-" * 3)
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_KEY_ID", "key-a")
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_SECRET", old_key)
    token_b = issue_token("user-1", "alice")
    assert verify_token(token_a).user_uid == "user-1"
    assert verify_token(token_b).user_name == "alice"
    assert jwt.get_unverified_header(token_b)["kid"] == "key-b"
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_KEY_ID", "")
    monkeypatch.setattr(token_settings, "JWT_PREVIOUS_SECRET", "")
    with pytest.raises(TokenAuthenticationError):
        verify_token(token_a)
    assert verify_token(token_b).user_uid == "user-1"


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
    ],
)
def test_invalid_claims_are_rejected(token_settings, change):
    claims = {
        "sub": "user-1",
        "user_name": "alice",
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
        verify_token(token)


def test_missing_claim_unknown_key_and_wrong_signature_are_rejected(token_settings):
    claims = jwt.decode(
        issue_token("user-1", "alice"),
        token_settings.JWT_ACTIVE_SECRET,
        algorithms=["HS256"],
        audience="alira",
    )
    for field in ("sub", "user_name", "iat", "exp", "iss", "aud"):
        incomplete = {name: value for name, value in claims.items() if name != field}
        token = jwt.encode(
            incomplete,
            token_settings.JWT_ACTIVE_SECRET,
            algorithm="HS256",
            headers={"kid": "key-a"},
        )
        with pytest.raises(TokenAuthenticationError):
            verify_token(token)
    for key, headers in (
        (token_settings.JWT_ACTIVE_SECRET, {"kid": "unknown"}),
        ("different-test-signing-secret-" * 3, {"kid": "key-a"}),
        (token_settings.JWT_ACTIVE_SECRET, {}),
    ):
        token = jwt.encode(claims, key, algorithm="HS256", headers=headers)
        with pytest.raises(TokenAuthenticationError):
            verify_token(token)


@pytest.mark.parametrize("token", [None, "", "Bearer abc", "not-a-token", 123])
def test_missing_and_malformed_tokens_are_rejected(token_settings, token):
    with pytest.raises(TokenAuthenticationError):
        verify_token(token)


@pytest.mark.parametrize(
    "settings",
    [
        {"JWT_ACTIVE_SECRET": ""},
        {"JWT_ACTIVE_SECRET": "too short"},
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
        issue_token("user-1", "alice")


def test_synchronous_decorator_preserves_arguments_defaults_and_return_value(
    token_settings,
):
    token = issue_token("user-1", "alice")
    calls = []

    @require_token
    def operation(token=token, value=1):
        calls.append(value)
        return value

    assert operation(value=2) == 2
    assert operation(token, 3) == 3
    assert inspect.signature(operation) == inspect.signature(operation.__wrapped__)
    with pytest.raises(TokenAuthenticationError):
        operation("invalid", 4)
    assert calls == [2, 3]


async def test_payload_decorator_supports_async_methods_and_service_discovery(
    token_settings, monkeypatch
):
    from alira.modules.database.src.services import base

    monkeypatch.setattr(base, "_registry", {})

    @service(name="external")
    class ExternalService:
        @require_token(token_arg="payload", token_field="token")
        @query(name="run")
        async def operation(self, payload):
            return {"success": True, "messages": payload["value"]}

    assert base.get_service_definitions()[0].handlers == {"run": "operation"}
    assert inspect.iscoroutinefunction(ExternalService.operation)
    instance = ExternalService()
    payload = {"token": issue_token("user-1", "alice"), "value": {"result": 1}}
    assert (await instance.operation(payload))["messages"] is payload["value"]
    with pytest.raises(TokenAuthenticationError):
        await instance.operation({"value": {}})


async def test_query_maps_token_rejections_to_authentication_errors(token_settings):
    @query
    @require_token(token_arg="payload", token_field="token")
    async def operation(payload):
        raise AssertionError("Invalid tokens must not enter the handler")

    assert await operation({"token": "invalid"}) == {
        "success": False,
        "code": 2006,
        "messages": "Invalid user credentials.",
    }


def test_shared_auth_import_does_not_load_configuration_services_or_dependencies():
    script = """
import sys
from alira.modules.database.src.shared import verify_token, require_token
assert not any(name in sys.modules for name in ("jwt", "sqlalchemy", "my_llm", "pydantic"))
assert "alira.modules.database.config" not in sys.modules
assert not any(name.startswith("alira.modules.database.src.services") for name in sys.modules)
"""
    subprocess.run(
        [sys.executable, "-c", script], check=True, capture_output=True, text=True
    )
