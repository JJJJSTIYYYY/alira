"""Internal JWT issuance and signing-key configuration for account login."""

from time import time

from alira.modules.database.src.utils.errors import TokenConfigurationError


def load_token_keys() -> dict[str, str]:
    """Read and validate the active and optional previous signing keys.

    Configuration is imported on use. Return only the two locally configured
    keys; invalid configuration raises TokenConfigurationError without including
    secret values in the error. No configuration state is changed or cached.
    """
    from alira.modules.database import config

    configured = [(config.JWT_ACTIVE_KEY_ID, config.JWT_ACTIVE_SECRET)]
    if config.JWT_PREVIOUS_KEY_ID or config.JWT_PREVIOUS_SECRET:
        configured.append((config.JWT_PREVIOUS_KEY_ID, config.JWT_PREVIOUS_SECRET))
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


def issue_token(user_uid: str, user_name: str) -> str:
    """Sign an account token with the configured active key, after authentication.

    Only the account authentication service should call this for login. No
    resources or background tasks are created. Configuration errors propagate;
    an absent key never falls back to a built-in or randomly generated secret.
    """
    import jwt

    from alira.modules.database import config

    keys = load_token_keys()
    lifetime = config.JWT_TOKEN_TTL_SECONDS
    if type(lifetime) is not int or lifetime <= 0:
        raise TokenConfigurationError("JWT token lifetime must be a positive integer")
    now = int(time())
    return jwt.encode(
        {
            "sub": user_uid,
            "user_name": user_name,
            "iat": now,
            "exp": now + lifetime,
            "iss": config.JWT_ISSUER,
            "aud": config.JWT_AUDIENCE,
        },
        keys[config.JWT_ACTIVE_KEY_ID],
        algorithm="HS256",
        headers={"kid": config.JWT_ACTIVE_KEY_ID},
    )
