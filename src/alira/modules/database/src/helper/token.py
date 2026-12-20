"""Internal JWT issuance and persisted signing keys for account login."""

import json
import os
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from secrets import token_urlsafe
from tempfile import NamedTemporaryFile
from time import time

from alira.modules.database.src.shared.auth import TokenAuthenticationError, TokenClaims
from alira.modules.database.src.utils.errors import TokenConfigurationError


def _validate_keys(configured: Iterable[tuple[str, str]]) -> dict[str, str]:
    keys = {}
    for kid, secret in configured:
        if (
            not isinstance(kid, str)
            or not kid
            or not isinstance(secret, str)
            or len(secret.encode()) < 32
        ):
            raise TokenConfigurationError(
                "JWT keys require an id and at least 32 secret bytes"
            )
        if kid in keys or secret in keys.values():
            raise TokenConfigurationError(
                "JWT rotation keys must have distinct ids and secrets"
            )
        keys[kid] = secret
    return keys


@cache
def _load_generated_keys(path: Path) -> dict[str, str]:
    """Load or atomically create one deployment's keys, once per process.

    The file lock serializes first use across processes and threads. Temporary
    files have owner-only permissions; replacement publishes complete contents.
    Existing invalid files are never replaced. Editing the file requires restart.
    """
    from filelock import FileLock, Timeout

    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with FileLock(path.with_suffix(".lock"), timeout=10, mode=0o600):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                data = {
                    "active_key": {"id": "primary", "secret": token_urlsafe(32)},
                    "previous_key": {"id": "secondary", "secret": token_urlsafe(32)},
                }
                with NamedTemporaryFile(
                    "w", encoding="utf-8", dir=path.parent, delete=False
                ) as stream:
                    temporary = Path(stream.name)
                    try:
                        json.dump(data, stream, indent=2)
                        stream.flush()
                        os.fsync(stream.fileno())
                        stream.close()
                        os.replace(temporary, path)
                    finally:
                        temporary.unlink(missing_ok=True)
            active = data["active_key"]
            configured = [(active["id"], active["secret"])]
            if "previous_key" in data:
                previous = data["previous_key"]
                configured.append((previous["id"], previous["secret"]))
            return _validate_keys(configured)
    except (OSError, ValueError, KeyError, TypeError, Timeout) as exc:
        raise TokenConfigurationError("Cannot load or create JWT key file") from exc


def load_token_keys() -> dict[str, str]:
    """Return signing keys to borrow read-only, with the active key first.

    Explicit configuration takes precedence. When neither secret nor a previous
    key id is configured, load or create two random 256-bit secrets in JWT_KEY_FILE.
    Generated keys are persisted and cached until process restart. Invalid explicit
    configuration or an unreadable/invalid file raises TokenConfigurationError;
    failures never fall back to replacement keys. Secret values are not logged.
    """
    from alira.modules.database import config

    if (
        config.JWT_ACTIVE_SECRET == ""
        and config.JWT_PREVIOUS_KEY_ID == ""
        and config.JWT_PREVIOUS_SECRET == ""
    ):
        return _load_generated_keys(config.JWT_KEY_FILE)
    configured = [(config.JWT_ACTIVE_KEY_ID, config.JWT_ACTIVE_SECRET)]
    if config.JWT_PREVIOUS_KEY_ID or config.JWT_PREVIOUS_SECRET:
        configured.append((config.JWT_PREVIOUS_KEY_ID, config.JWT_PREVIOUS_SECRET))
    return _validate_keys(configured)


def issue_token(user_uid: str, user_name: str, token_version: int) -> str:
    """Sign an account token with the configured active key, after authentication.

    Only the account authentication service should call this for login. No
    background tasks are created. Missing configuration loads or creates the
    deployment's persistent random keys. Configuration and file errors propagate.
    """
    import jwt

    from alira.modules.database import config

    keys = load_token_keys()
    active_key_id = next(iter(keys))
    lifetime = config.JWT_TOKEN_TTL_SECONDS
    if type(lifetime) is not int or lifetime <= 0:
        raise TokenConfigurationError("JWT token lifetime must be a positive integer")
    now = int(time())
    return jwt.encode(
        {
            "sub": user_uid,
            "user_name": user_name,
            "token_version": token_version,
            "iat": now,
            "exp": now + lifetime,
            "iss": config.JWT_ISSUER,
            "aud": config.JWT_AUDIENCE,
        },
        keys[active_key_id],
        algorithm="HS256",
        headers={"kid": active_key_id},
    )


def decode_token(token: str) -> TokenClaims:
    """Check JWT signatures and claims before AccountService checks revocation.

    This internal step does not authenticate an account by itself. Consumers use
    shared.verify_token, which also verifies the stored account token_version.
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
            options={
                "require": [
                    "sub",
                    "user_name",
                    "iat",
                    "exp",
                    "iss",
                    "aud",
                    "token_version",
                ]
            },
        )
        if (
            not isinstance(claims["sub"], str)
            or not claims["sub"]
            or not isinstance(claims["user_name"], str)
            or not claims["user_name"]
            or type(claims["iat"]) is not int
            or type(claims["exp"]) is not int
            or type(claims["token_version"]) is not int
            or claims["token_version"] < 0
        ):
            raise TokenAuthenticationError()
    except jwt.InvalidTokenError as exc:
        raise TokenAuthenticationError() from exc
    return TokenClaims(
        claims["sub"],
        claims["user_name"],
        claims["iat"],
        claims["exp"],
        claims["token_version"],
    )
