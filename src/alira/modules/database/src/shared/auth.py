"""Public account token authentication through database query events."""

from dataclasses import dataclass

from alira.modules.database.src.utils.errors import StoreCode, StoreError


class TokenAuthenticationError(StoreError):
    """Reject missing, invalid, expired or revoked account tokens."""

    def __init__(self) -> None:
        super().__init__(StoreCode.AUTHENTICATION_FAILED)


@dataclass(frozen=True, slots=True)
class TokenClaims:
    """Signed identity, account token version and UTC Unix timestamps.

    Authentication establishes identity, not permission to access other users'
    data. The caller owns authorization and must use the verified user_uid.
    """

    user_uid: str
    user_name: str
    issued_at: int
    expires_at: int
    token_version: int


async def verify_token(token: str) -> TokenClaims:
    """Authenticate a raw JWT against the account's current stored version.

    Publishes account.verify_token through the database query event and awaits
    its result. The database module must be running. Each call checks signature,
    required claims, expiry, account existence and token_version without caching
    account state. Password updates and account deletion revoke older tokens
    when their database transaction commits. Already completed authentication
    does not cancel operations that are in progress.

    Args:
        token: Raw JWT without an HTTP Bearer prefix.

    Returns:
        Immutable claims for the authenticated account. Access permissions are
        the caller's responsibility; ordinary storage actions do not call this.

    Raises:
        TokenAuthenticationError: Token is absent, malformed, expired, revoked,
            or belongs to a deleted account.
        ModuleNotLoadedError: No database handler returns a result.
        StoreError: The database reports a configuration, storage or runtime
            failure. Infrastructure failure never counts as valid authentication.
        TimeoutError: The event does not complete within five seconds.
        RuntimeError: Foreground event processing fails.
        asyncio.CancelledError: The caller or event is cancelled. Admitted work
            may still finish; cancellation does not retract the query.

    Importing this interface does not load services or configuration. External
    modules should declare database as a required runtime module.
    """
    from alira.kernel.comlink import ReqRespDTO, bus, get_result
    from alira.modules.database.src.shared.events import (
        DATABASE_QUERY,
        DatabaseQueryRequest,
    )
    from alira.shared.type import ModuleNotLoadedError

    if not isinstance(token, str) or not token:
        raise TokenAuthenticationError()
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(
            request=DatabaseQueryRequest("account.verify_token", {"token": token})
        ),
        time_out=5,
    )
    result = get_result(event)
    if result is None:
        raise ModuleNotLoadedError("database")
    if result.code == StoreCode.AUTHENTICATION_FAILED:
        raise TokenAuthenticationError()
    if result.code != StoreCode.SUCCESS:
        raise StoreError(StoreCode(result.code))
    return TokenClaims(**result.messages)
