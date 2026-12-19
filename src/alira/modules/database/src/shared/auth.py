"""Stateless JWT authentication for callers that opt in to access checks."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import wraps
from inspect import iscoroutinefunction, signature
from typing import overload

from alira.modules.database.src.helper.token import load_token_keys
from alira.modules.database.src.utils.errors import (
    StoreCode,
    StoreError,
)


class TokenAuthenticationError(StoreError):
    """The supplied token is missing, invalid or expired; map to an access denial."""

    def __init__(self) -> None:
        super().__init__(StoreCode.AUTHENTICATION_FAILED)


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """Verified account identity and UTC Unix timestamps carried by a token.

    Verification does not query the user table, check account ownership, or
    revoke tokens. The caller decides which operations this identity may access.
    """

    user_uid: str
    user_name: str
    issued_at: int
    expires_at: int


def verify_token(token: str) -> TokenClaims:
    """Validate a raw JWT and return its authenticated account claims.

    Accepts tokens signed by the active or previous configured key. The header's
    kid only selects one of these local keys. HS256, issuer, audience, signature,
    expiry and required claims are checked; the caller cannot supply algorithms.
    Pass the token itself, without an HTTP Bearer prefix.

    Raises:
        TokenAuthenticationError: Token is absent, malformed, expired, has an
            unknown key id, or fails signature or claim validation.
        TokenConfigurationError: The deployment's configured keys are invalid.

    This function neither reads database state nor imports service implementations.
    Removing the previous key invalidates its tokens immediately. Account changes
    do not revoke already issued tokens; they remain valid until expiry.
    """
    import jwt

    from alira.modules.database import config

    if not isinstance(token, str) or not token:
        raise TokenAuthenticationError()
    keys = load_token_keys()
    try:
        kid = jwt.get_unverified_header(token).get("kid")
        if not isinstance(kid, str) or kid not in keys:
            raise TokenAuthenticationError()
        claims = jwt.decode(
            token,
            keys[kid],
            algorithms=["HS256"],
            issuer=config.JWT_ISSUER,
            audience=config.JWT_AUDIENCE,
            options={"require": ["sub", "user_name", "iat", "exp", "iss", "aud"]},
        )
        if (
            not isinstance(claims["sub"], str)
            or not claims["sub"]
            or not isinstance(claims["user_name"], str)
            or not claims["user_name"]
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
        ):
            raise TokenAuthenticationError()
    except jwt.InvalidTokenError as exc:
        raise TokenAuthenticationError() from exc
    return TokenClaims(claims["sub"], claims["user_name"], claims["iat"], claims["exp"])


@overload
def require_token[Handler: Callable](handler: Handler) -> Handler: ...


@overload
def require_token[Handler: Callable](
    *, token_arg: str = "token", token_field: str | None = None
) -> Callable[[Handler], Handler]: ...


def require_token(
    handler=None, *, token_arg: str = "token", token_field: str | None = None
):
    """Authenticate before calling a synchronous or asynchronous function/method.

    Args:
        handler: Decorated callable when used as ``@require_token``.
        token_arg: Name of the parameter containing the raw token, positional or
            keyword. Defaults declared by the decorated callable are supported.
        token_field: When supplied, token_arg must contain a dictionary and the
            token is read from this field, for example
            ``@require_token(token_arg="payload", token_field="token")``.

    Returns:
        A decorator or decorated callable preserving its signature, registration
        metadata, arguments, async-function identity and original return value.
        Callers needing identity claims can use verify_token directly instead.

    Raises:
        ValueError: token_arg is not declared in the decorated signature.
        TokenAuthenticationError: The extracted token is missing or invalid;
            the decorated function is not invoked.
        TokenConfigurationError: Deployment keys are invalid.

    Outside query, authentication failures propagate for the owning module to
    handle. Inside query, they become standard failures with code 2006. Exceptions
    and cancellation from the decorated function propagate unchanged.
    """

    def decorate(operation):
        parameters = signature(operation)
        if token_arg not in parameters.parameters:
            raise ValueError(f"Token argument does not exist: {token_arg}")

        def authenticate(args, kwargs):
            bound = parameters.bind(*args, **kwargs)
            bound.apply_defaults()
            token = bound.arguments.get(token_arg)
            if token_field is not None:
                token = token.get(token_field) if isinstance(token, dict) else None
            verify_token(token)

        if iscoroutinefunction(operation):

            @wraps(operation)
            async def asynchronous(*args, **kwargs):
                authenticate(args, kwargs)
                return await operation(*args, **kwargs)

            return asynchronous

        @wraps(operation)
        def synchronous(*args, **kwargs):
            authenticate(args, kwargs)
            return operation(*args, **kwargs)

        return synchronous

    return decorate if handler is None else decorate(handler)
