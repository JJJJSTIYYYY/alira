"""Account registration and conversation metadata with owned cache invalidation."""

import asyncio
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from alira.modules.database.src.helper.cache_keys import build_conversation_key
from alira.modules.database.src.helper.password import hash_password, verify_password
from alira.modules.database.src.helper.token import issue_token
from alira.modules.database.src.schema.tables import (
    conversations,
    users,
)
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.errors import StoreCode, business_error_result


@service(name="account")
class AccountService:
    """Own account identities, conversation metadata and deletion invalidation.

    Uses the database module's shared connection and memory cache. Account
    creation always generates a fresh UID; callers retain their input payloads.
    """

    def __init__(self, connection: DatabaseConnection, cache: CacheService) -> None:
        self.connection = connection
        self.cache = cache

    def _new_user_id(self) -> str:
        return uuid4().hex

    @query
    async def create_user(self, payload: dict) -> dict:
        """Register a name and password with an automatically generated UID.

        Args:
            payload: ``{"user_name": str, "password": str}``. The name must be
                nonempty after stripping; the password must contain 1–1024
                characters and is not stripped. Any supplied user_uid is replaced
                by a new UUID; the input is not mutated. Only a salted PBKDF2
                hash is persisted, using a worker thread for password derivation.

        Returns:
            ``{"success": True, "code": 0, "messages": {"user_uid": str,
            "user_name": str}}``. Duplicate names return code 2002; invalid
            payloads return code 1001. Business rejections return success=True
            and standardized messages; unexpected exceptions return success=False.
        """
        user_name = payload.get("user_name")
        password = payload.get("password")
        if (
            not isinstance(user_name, str)
            or not user_name.strip()
            or not isinstance(password, str)
            or not 1 <= len(password) <= 1024
        ):
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        encoded = await asyncio.to_thread(hash_password, password)
        user_uid = self._new_user_id()
        statement = (
            sqlite_insert(users)
            .values(user_uid=user_uid, user_name=user_name, password=encoded)
            .on_conflict_do_nothing(index_elements=[users.c.user_name])
            .returning(users.c.user_uid, users.c.user_name)
        )
        rows = await self.connection.fetch_all(statement)
        if not rows:
            return business_error_result(StoreCode.USER_ALREADY_EXISTS)
        return {"success": True, "messages": rows[0]}

    @query
    async def verify_user(self, payload: dict) -> dict:
        """Authenticate an account password and issue an expiring JWT.

        Args:
            payload: A nonempty user_uid or user_name plus a password of 1–1024
                characters. If both identifiers are supplied, both must match.
                Whitespace in the password is preserved. Inputs are not mutated.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"token": str}}``.
            Missing users, unset passwords and wrong passwords all return code
            2006 with the same message. Malformed payloads return code 1001.
            Signing configuration or unexpected failures use success=False.

        This method only authenticates and signs tokens. Database services do
        not require tokens; callers opt in to shared.verify_token or require_token.
        """
        password = payload.get("password")
        if not isinstance(password, str) or not 1 <= len(password) <= 1024:
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        result = await self._find_user(payload, include_password=True)
        if result.get("code") == StoreCode.INVALID_PAYLOAD:
            return result
        record = result["messages"] if result.get("code", 0) == 0 else None
        valid = await asyncio.to_thread(
            verify_password,
            password,
            record["password"] if record is not None else None,
        )
        if not valid:
            return business_error_result(StoreCode.AUTHENTICATION_FAILED)
        token = issue_token(record["user_uid"], record["user_name"])
        return {"success": True, "messages": {"token": token}}

    @query
    async def get_user(self, payload: dict) -> dict:
        """Resolve an existing identity without authenticating it.

        Args:
            payload: ``{"user_uid": str}`` or ``{"user_name": str}``. Each
                supplied identifier must be nonempty. When both are supplied,
                both must match the same account.

        Returns:
            ``{"success": True, "code": 0, "messages": {"user_uid": str,
            "user_name": str}}``. Missing users return code 2001; invalid
            identifiers return code 1001. Business rejections return success=True
            with a standard message string; unexpected exceptions use success=False.

        This explicit lookup never reads or returns the password and never
        generates a token. Other database operations do not call it for access
        checks; authentication and access control belong to the caller.
        """
        return await self._find_user(payload)

    async def _find_user(
        self, payload: dict, *, include_password: bool = False
    ) -> dict:
        criteria = []
        for name in ("user_uid", "user_name"):
            if name in payload:
                value = payload[name]
                if not isinstance(value, str) or not value.strip():
                    return business_error_result(StoreCode.INVALID_PAYLOAD)
                criteria.append(users.c[name] == value)
        if not criteria:
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        columns = [users.c.user_uid, users.c.user_name]
        if include_password:
            columns.append(users.c.password)
        rows = await self.connection.fetch_all(select(*columns).where(*criteria))
        if not rows:
            return business_error_result(StoreCode.USER_NOT_FOUND)
        return {"success": True, "messages": rows[0]}

    @query
    async def list_all_user(self, payload: dict) -> dict:
        """List all registered user identities in registration order.

        Args:
            payload: Unused dictionary; pass ``{}``.

        Returns:
            ``{"success": True, "code": 0, "messages": [{"user_uid": str,
            "user_name": str}, ...]}``, including an empty list if none exist.
            Failures use a nonzero code and a standard message string.
        """
        rows = await self.connection.fetch_all(
            select(users.c.user_uid, users.c.user_name).order_by(users.c.id)
        )
        return {"success": True, "messages": rows}

    def _new_conversation_id(self) -> str:
        return str(uuid4())

    @query
    async def list_conversations(self, payload: dict) -> dict:
        """Fetch the user's conversation list.

        Args:
            payload: Required ``user_uid``. Excludes rows with ``is_deleted = 1``.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Each row has ``conversation_uid``, ``title``, ``work_space``,
                ``last_active_at``, ``created_at``, ``latest_cursor``, ``is_pinned``,
                ``has_new_message`` and ``is_cron``. Flags are SQLite integers.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self.connection.fetch_all(
            select(
                conversations.c.conversation_uid,
                conversations.c.title,
                conversations.c.work_space,
                conversations.c.last_active_at,
                conversations.c.created_at,
                conversations.c.latest_cursor,
                conversations.c.is_pinned,
                conversations.c.has_new_message,
                conversations.c.is_cron,
            )
            .where(
                conversations.c.user_uid == str(payload["user_uid"]),
                conversations.c.is_deleted != 1,
            )
            .order_by(
                conversations.c.is_pinned.desc(), conversations.c.last_active_at.desc()
            )
        )
        return {"success": True, "messages": rows}

    @query
    async def get_conversation(self, payload: dict) -> dict:
        """Fetch metadata for one conversation.

        Args:
            payload: Required ``conversation_uid``; no user filter is applied.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, with zero or one row.
                Each row has ``conversation_uid``, ``title``, ``work_space``,
                ``last_active_at``, ``created_at``, ``latest_cursor``, ``is_pinned``
                and ``has_new_message``. Flags are SQLite integers.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self.connection.fetch_all(
            select(
                conversations.c.conversation_uid,
                conversations.c.title,
                conversations.c.work_space,
                conversations.c.last_active_at,
                conversations.c.created_at,
                conversations.c.latest_cursor,
                conversations.c.is_pinned,
                conversations.c.has_new_message,
            )
            .where(
                conversations.c.conversation_uid == payload["conversation_uid"],
                conversations.c.is_deleted != 1,
            )
            .limit(1)
        )
        return {"success": True, "messages": rows}

    @query
    async def create_conversation(self, payload: dict) -> dict:
        """Persist a conversation without performing user access checks.

        Args:
            payload: Required ``user_uid``. The database foreign key requires a
                stored account; an unknown UID returns constraint error 3001.
                No identity lookup, password or token check is performed. Optional fields:
                ``platform`` defaults to ``"default"`` when absent; ``title``
                defaults to ``"New Conversation..."`` when absent or ``None``;
                falsey ``workspace`` becomes ``""``; ``is_cron`` defaults to
                ``False``. The initial cursor is zero.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"conversation_uid": str}}``.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        conversation_uid = self._new_conversation_id()
        await self.connection.execute(
            insert(conversations).values(
                user_uid=payload["user_uid"],
                platform=payload.get("platform", "default"),
                conversation_uid=conversation_uid,
                title="New Conversation..."
                if payload.get("title") is None
                else payload["title"],
                work_space=payload.get("workspace") or "",
                is_cron=payload.get("is_cron", False),
            )
        )
        return {"success": True, "messages": {"conversation_uid": conversation_uid}}

    @query
    async def update_conversation(self, payload: dict) -> dict:
        """Invalidate conversation messages only after its deletion succeeds.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``. Optional
                ``title``, ``workspace``, ``is_pinned``, ``is_deleted`` and
                ``has_new_message``; absent or ``None`` values leave fields unchanged.
                Deleted rows can also be updated or restored by this method.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {}}``, even if no
                conversation matches. Does not update activity timestamps.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        await self.connection.execute(
            update(conversations)
            .where(
                conversations.c.user_uid == payload["user_uid"],
                conversations.c.conversation_uid == payload["conversation_uid"],
            )
            .values(
                title=func.coalesce(payload.get("title"), conversations.c.title),
                work_space=func.coalesce(
                    payload.get("workspace"), conversations.c.work_space
                ),
                is_pinned=func.coalesce(
                    payload.get("is_pinned"), conversations.c.is_pinned
                ),
                is_deleted=func.coalesce(
                    payload.get("is_deleted"), conversations.c.is_deleted
                ),
                has_new_message=func.coalesce(
                    payload.get("has_new_message"), conversations.c.has_new_message
                ),
            )
        )
        if payload.get("is_deleted"):
            self.cache.delete(build_conversation_key(payload))
        return {"success": True, "messages": {}}
