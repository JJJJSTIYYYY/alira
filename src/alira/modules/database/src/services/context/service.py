"""Message persistence, branch assembly, compression and vector maintenance."""

import copy
import re
from collections.abc import Awaitable, Callable

from sqlalchemy import (
    Table,
    case,
    event,
    func,
    select,
    tuple_,
    union_all,
)
from sqlalchemy.sql import ColumnElement

from alira.modules.agent.src.shared.model.message import AliraMessageExtension
from alira.modules.database.config import (
    HOT_CACHE_DEFAULT_EXPIRE_SECONDS,
    SQLITE_EMBEDDING_ENABLE,
    SQLITE_EMBEDDING_MODEL,
    SQLITE_EMBEDDING_OPTIONS,
    STATIC_CACHE_DEFAULT_EXPIRE_SECONDS,
    VECTOR_DIMENSION,
)
from alira.modules.database.src.helper.cache_keys import build_conversation_key
from alira.modules.database.src.helper.deletion import deletion_statement
from alira.modules.database.src.helper.message_embedding import MessageEmbedding
from alira.modules.database.src.helper.message_tree import (
    build_visible_messages,
)
from alira.modules.database.src.helper.sqlite import (
    configure_vector_engine,
    database_io,
    engine_transaction,
)
from alira.modules.database.src.helper.visibility import (
    active_account,
    active_conversation,
)
from alira.modules.database.src.schema.tables import (
    compressed_context,
    conversations,
    messages,
)
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.context.embedding import (
    _MessageEmbeddings,
)
from alira.modules.database.src.services.context.records import (
    MessageRecordWriter,
)
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.errors import StoreCode, business_error_result
from alira.modules.database.src.utils.serialization import decode_message_row
from alira.shared.computer import computer
from alira.shared.logger import logger

MESSAGE_RECORD_COLUMNS = tuple(
    column for column in messages.c if column.name not in {"id", "conversation_id"}
)
COMPRESSED_RECORD_COLUMNS = tuple(
    column
    for column in compressed_context.c
    if column.name not in {"id", "conversation_id"}
)


@service(name="context")
class ContextService:
    """Own conversation context storage and its in-memory projections.

    All public handlers accept action payload dictionaries and return coded
    results. Message reads return independent Alira messages; writes snapshot
    caller-owned messages before their first await. The shared connection owns
    SQLite transactions and the cache stores service-owned records by reference.
    Branch projections require the shared Computer to be running.

    Start after the connection; stop before closing it. Startup creates only the
    optional model-specific vector table, and never backfills historical vectors.
    Shutdown drains committed indexing and sync work before releasing the model.
    """

    def __init__(self, connection: DatabaseConnection, cache: CacheService):
        self.connection = connection
        self.cache = cache
        self.embeddings = _MessageEmbeddings(connection)
        self.writer = MessageRecordWriter(connection, self.embeddings)
        self._started = False
        self._vector_hook = None

    async def start(self) -> None:
        """Initialize optional vectors after the shared connection is ready.

        Repeated calls are safe. Lifecycle failures propagate without replacing
        the existing connection or discarding an in-memory database.
        """
        async with self.connection.lock:
            if self._started:
                return
            model = None
            try:
                if SQLITE_EMBEDDING_ENABLE:
                    model = MessageEmbedding(
                        SQLITE_EMBEDDING_MODEL,
                        VECTOR_DIMENSION,
                        **SQLITE_EMBEDDING_OPTIONS,
                    )
                    self._vector_hook = await configure_vector_engine(
                        self.connection.engine
                    )
                    async with engine_transaction(self.connection.engine) as connection:
                        await database_io(
                            connection.run_sync(model.table.create, checkfirst=True)
                        )
                self.embeddings.initialize(model)
                self._started = True
            except BaseException:
                if self._vector_hook is not None:
                    event.remove(
                        self.connection.engine.sync_engine, "connect", self._vector_hook
                    )
                    self._vector_hook = None
                if model is not None:
                    await model.close()
                raise

    async def stop(self) -> None:
        """Drain background vector work and release the model before SQLite closes.

        Cancellation propagates after committed vector work drains and the model
        and connection hook are released. Repeated calls are safe.
        """
        if not self._started:
            return
        try:
            await self.embeddings.drain()
        finally:
            async with self.connection.lock:
                try:
                    await self.embeddings.close()
                finally:
                    if self._vector_hook is not None:
                        event.remove(
                            self.connection.engine.sync_engine,
                            "connect",
                            self._vector_hook,
                        )
                        self._vector_hook = None
                    self._started = False

    @query
    async def append_message(self, payload: dict) -> dict:
        """Snapshot an Alira message or record for persistence and caching.

        Args:
            payload: Required ``user_uid``, ``conversation_uid`` and ``message`` (an
                AliraMessage or flat record). The message requires ``role`` and
                ``content``; ``message_uid`` is required; optional ``generation_id``, ``node_id``
                and ``parent_id`` default to empty strings. ``metadata`` and
                ``extensions`` default to objects. ``name``, ``protocol``, ``item``
                and flat ``usage`` fields follow the Alira message record contract.
                Tool messages require ``call_id``. A name of ``__COMPRESSOR__``
                routes to compressed_context; other names route to messages.
                node_id and parent_id are logical topology without node foreign
                keys. Source provenance is not persisted. The caller retains ownership.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{}`` after persistence and cache updates.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        message = payload["message"]
        name = (
            message.name
            if isinstance(message, AliraMessageExtension)
            else message.get("name")
        )
        table = compressed_context if name == "__COMPRESSOR__" else messages
        result = await self._append_message(payload, table)
        if result.get("code", StoreCode.SUCCESS) != StoreCode.SUCCESS:
            return result
        return {"success": True, "messages": {}}

    async def _append_message(self, payload: dict, table: Table) -> dict:
        """Snapshot, persist and cache either message subtype with its topology."""
        message = payload["message"]
        if isinstance(message, AliraMessageExtension):
            message = message.to_record()
        message = copy.deepcopy(message)
        write_payload = {**payload, "message": message}
        result = await self.writer.append(write_payload, table)
        if result.get("code", StoreCode.SUCCESS) != StoreCode.SUCCESS:
            return result

        message.update(result["messages"])
        message["user_uid"] = write_payload["user_uid"]
        message["conversation_uid"] = write_payload["conversation_uid"]
        message["is_deleted"] = False
        decode_message_row(message)
        key = build_conversation_key(payload)
        cached = self.cache.get(key)
        if cached is not None:
            cached.append(message)
            self.cache.set(key, cached, HOT_CACHE_DEFAULT_EXPIRE_SECONDS)
        else:
            self.cache.touch(key)
        chain_key = build_conversation_key(payload, prefix="chain")
        chain = self.cache.get(chain_key)
        parent_id = message.get("parent_id", "")
        if chain is not None:
            try:
                parent_index = chain.index(parent_id)
            except ValueError:
                pass
            else:
                node_id = message.get("node_id", "")
                if parent_index != len(chain) - 2 or chain[-1] != node_id:
                    self.cache.set(
                        chain_key,
                        chain[: parent_index + 1] + [node_id],
                        STATIC_CACHE_DEFAULT_EXPIRE_SECONDS,
                    )
        return result

    @query
    async def delete_messages(self, payload: dict) -> dict:
        """Invalidate cached messages and delete persisted messages.

        Args:
            payload: Required ``user_uid``, ``conversation_uid`` and nonempty
                ``messages`` list of node IDs. Marks matching messages deleted;
                optional ``name="__COMPRESSOR__"`` routes to compressed_context,
                otherwise messages are selected from the ordinary table.
                Other messages and vectors retain their records. Only soft deletion is supported so the
                message-chain topology remains available. forever=True is invalid.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{}`` after deletion and cache invalidation.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        res = await self._delete_message_records(payload)
        if res.get("code", StoreCode.SUCCESS) != StoreCode.SUCCESS:
            return res
        self.cache.delete(build_conversation_key(payload))

        return {
            "success": True,
            "messages": {},
        }

    async def _list_messages(
        self,
        payload: dict,
        *,
        allow_roles: tuple[str, ...],
        guess_children: bool,
    ) -> dict:
        """Build one branch from both message tables before filtering deleted rows."""
        key = build_conversation_key(payload)
        cached = self.cache.get(key)
        with self.cache.optimistic(key) as unchanged:
            visible = await self.connection.fetch_all(
                select(conversations.c.id).where(
                    conversations.c.user_uid == payload["user_uid"],
                    conversations.c.conversation_uid == payload["conversation_uid"],
                    conversations.c.is_deleted == 0,
                    active_account(conversations.c.user_uid),
                )
            )
            if not visible:
                return {
                    "success": True,
                    "messages": {"messages": [], "branches": {}, "current_chain": []},
                }
            current_node_id = payload.get("current_node_id")
            if current_node_id == "-":
                chain = self.cache.get(build_conversation_key(payload, prefix="chain"))
                current_node_id = chain[-1] if chain else None

            if cached:
                result = {"messages": cached, "cache_hit": True}
            else:
                result = await self._read_messages({**payload, "cursor": 1})
                result = {
                    name: value
                    for name, value in result.items()
                    if name not in {"success", "code"}
                }

            records, branches, chain = await computer.compute(
                build_visible_messages,
                # Appends may extend the cached list while the job is queued. Stored
                # records are immutable here; only list membership needs a snapshot.
                result["messages"].copy(),
                current_node_id,
                allow_roles=allow_roles,
                guess_children=guess_children,
            )
            messages = [AliraMessageExtension.from_record(record) for record in records]
            logger.info("Current node_id_chain: %s", chain)
            if unchanged():
                if not cached and result["messages"]:
                    self.cache.set(
                        key, result["messages"], HOT_CACHE_DEFAULT_EXPIRE_SECONDS
                    )
                else:
                    self.cache.touch(key)
                self.cache.set(
                    build_conversation_key(payload, prefix="chain"),
                    chain.copy(),
                    STATIC_CACHE_DEFAULT_EXPIRE_SECONDS,
                )
            result.update(messages=messages, branches=branches, current_chain=chain)
            return {"success": True, "messages": result}

    @query
    async def list_messages(self, payload: dict) -> dict:
        """Return model-visible Alira messages through the selected node.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``. Optional
                ``current_node_id`` selects the final node; ``"-"`` reuses the cached
                branch when available, otherwise selects the default branch.
                Omitting it also selects the default branch.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{"messages": list[AliraMessage], "branches": dict, "current_chain":
            list[str]}``. Messages contain only the selected branch through the
            requested node. Ordinary and compressed records, including deleted
            rows, form one message tree; deleted content is filtered after branch
            selection. ``current_chain``, cached selection and ``branches`` use
            node IDs from both message types. Optional next_cursor and cache_hit
            describe the combined history read.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._list_messages(
            payload,
            allow_roles=("user", "assistant", "tool"),
            guess_children=False,
        )

    @query
    async def list_user_face_messages(self, payload: dict) -> dict:
        """Return user-visible Alira messages through the selected branch's leaf.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``. Optional
                ``current_node_id`` selects a branch; ``"-"`` reuses the cached branch.
                Descendants are followed to its leaf.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{"messages": list[AliraMessage], "branches": dict, "current_chain":
            list[str]}``. Messages include the selected branch through its leaf.
            Both ordinary and compressed records participate in the same tree,
            including deleted rows used to connect live descendants. Returned
            content excludes deleted rows. Chains and branch metadata can contain
            compressed node IDs. Optional next_cursor and cache_hit describe the
            combined history read.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._list_messages(
            payload,
            allow_roles=("user", "assistant", "tool"),
            guess_children=True,
        )

    async def _search_messages(
        self, payload: dict, reader: Callable[[dict], Awaitable[dict]]
    ) -> dict:
        """Return business messages with conversation details kept separately."""
        result = await reader(payload)
        if result.get("code", StoreCode.SUCCESS) != StoreCode.SUCCESS:
            return result
        conversations = {}
        messages = []
        for row in result["messages"]:
            conversations[row["conversation_uid"]] = {
                "title": row["title"],
                "last_active_at": row["last_active_at"],
            }
            messages.append(AliraMessageExtension.from_record(row))
        return {
            "success": True,
            "messages": {
                "messages": messages,
                "conversations": conversations,
                "next_cursor": result["next_cursor"],
            },
        }

    @query
    async def search_messages(self, payload: dict) -> dict:
        """Search message nodes by keyword with a chronological cursor.

        Args:
            payload: Required ``user_uid`` and ``keyword`` strings. Optional
                ``conversation_uid`` scopes the query; ``cursor`` is the previous
                next_cursor dictionary containing timestamp, msg_cursor and
                conversation_uid.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{"messages": list[AliraMessage], "conversations": dict, "next_cursor":
            dict | None}``. At most 20 nodes in reverse chronological order.
            Conversation details are keyed by UID with title and last_active_at; None
            ends pagination.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._search_messages(payload, self._search_records)

    @query
    async def search_messages_vec(self, payload: dict) -> dict:
        """Search message nodes by embedding, falling back to keyword search.

        Args:
            payload: Required ``user_uid`` and ``keyword`` strings. Optional
                ``conversation_uid``, ``cursor`` (timestamp, msg_cursor,
                conversation_uid) and ``min_similarity`` in [-1, 1], default 0.5.
                Disabled embeddings use keyword search.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            ``{"messages": list[AliraMessage], "conversations": dict, "next_cursor":
            dict | None}``, with the same pagination and conversation metadata as
            search_messages.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._search_messages(payload, self._search_records_vec)

    @query
    async def sync_messages_embedding(self, payload: dict | None = None) -> dict:
        """Submit or reuse the current model's background embedding sync.

        Args:
            payload: Optional unused dictionary; pass ``{}`` through the store
                action. Requires an initialized service with embedding enabled.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"task_id": str}}``.
                Returns immediately. While a sync is active, repeated calls
                return the same task ID without starting or queuing another sync.
                Caller cancellation does not cancel the submitted task. Use
                ``get_messages_embedding_sync_status`` to query its progress.
                After completion or failure, another call starts a new task.
            Disabled embedding: ``{"success": True, "code": 2004,
            "messages": "Message embedding is disabled."}``, returned directly.
            Unexpected exceptions use success=False and a standard error code
                and message. Background failures are recorded in task status.
        """
        return await self.embeddings.sync_messages_embedding(payload)

    @query
    async def get_messages_embedding_sync_status(
        self, payload: dict | None = None
    ) -> dict:
        """Read the current model's latest sync status.

        Args:
            payload: Optional dictionary with ``task_id`` to identify the task.
                Omit it or pass ``{}`` to query the most recent task.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": status}``. Status contains
                ``task_id``, ``status`` (running/completed/failed), ``inserted``
                committed record count, ``deleted`` (always zero because indexes
                are retained), and nullable ``error``.
                Only the most recent task is retained; restarting the service
                clears this in-memory status.
            Missing or mismatched task: ``{"success": True, "code": 2005,
            "messages": "Message embedding sync task not found."}``, returned directly.
            Unexpected exceptions use success=False and a standard error code
                and message.
        """
        return await self.embeddings.get_messages_embedding_sync_status(payload)

    @query
    async def get_branch_chain(self, payload: dict) -> dict:
        """Get the cached branch only while its owning conversation is visible.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid`` strings.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            A list of node ID strings; missing/expired entries or deleted parent
            accounts/conversations return an empty list, including when deletion
            was committed by another storage runtime.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        visible = await self.connection.fetch_all(
            select(conversations.c.id).where(
                conversations.c.user_uid == payload["user_uid"],
                conversations.c.conversation_uid == payload["conversation_uid"],
                conversations.c.is_deleted == 0,
                active_account(conversations.c.user_uid),
            )
        )
        if not visible:
            return {"success": True, "messages": []}
        chain = self.cache.get(build_conversation_key(payload, prefix="chain"), [])
        return {"success": True, "messages": chain.copy()}

    @query
    async def list_compressed_contexts(self, payload: dict) -> dict:
        """List independently stored compressed-message records.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``. Optional
                ``node_ids`` selects compressed messages' own node IDs; an empty
                list returns no rows. No ordinary-message parent is required.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``.
                Rows contain decoded message-record fields ordered by creation
                cursor. Deleted records and invisible parent accounts/conversations
                are excluded. This subtype listing reads directly from SQLite;
                list_messages constructs branches from both subtypes.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._read_compressed_contexts(payload)

    @query
    async def create_compressed_context(self, payload: dict) -> dict:
        """Persist an independent compressed message and update conversation caches.

        Args:
            payload: Required ``user_uid``, ``conversation_uid`` and ``message``
                (AliraCompressedMessage or flat record). Its node_id/parent_id
                describe logical topology without node foreign keys. The caller retains
                ownership. The message role must be ``user`` and its name must be
                ``__COMPRESSOR__``; other fields follow ``append_message``.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"msg_cursor": int, "timestamp": str}}``.
                Writes only compressed_context. Existing cached history and
                branch selections are updated just as for append_message.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return await self._append_message(payload, compressed_context)

    @query
    async def delete_compressed_contexts(self, payload: dict) -> dict:
        """Soft-delete matching compressed contexts while retaining their records.

        Args:
            payload: Required ``message_uids`` list. When nonempty, also requires
                ``user_uid`` and ``conversation_uid``. Physical message deletion
                is unsupported; forever=True returns invalid payload code 1001.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {}}``, including
                empty input or no matching rows.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table.
        """
        message_uids = payload["message_uids"]
        statement = deletion_statement(compressed_context, payload, allow_forever=False)
        if message_uids:
            await self.connection.execute(
                statement.where(
                    compressed_context.c.user_uid == payload["user_uid"],
                    compressed_context.c.conversation_uid
                    == payload["conversation_uid"],
                    compressed_context.c.message_uid.in_(message_uids),
                )
            )
            self.cache.delete(build_conversation_key(payload))
        return {"success": True, "messages": {}}

    async def _delete_message_records(self, payload: dict) -> dict:
        """Soft-delete selected message nodes, retaining chain construction data.

        Args:
            payload: Required ``user_uid``, ``conversation_uid`` and nonempty
                ``messages`` (a list of node IDs, not message IDs). Matches are
                scoped to the user and conversation. Physical deletion is not
                supported; forever=True returns invalid payload code 1001.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": [{"message_uid": str}, ...]}``.
                Only truthy stored message IDs are returned. Unmatched node IDs
                contribute no rows; empty input is a failure.
                The name field selects the table, as in append_message.
                Deleted rows and parent links remain available for chain
                construction. Other messages and vectors are not changed.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table.
            Business rejection: ``{"success": True, "code": int, "messages": str}``,
                with a nonzero code and standard message, returned directly.
        """
        node_ids = payload["messages"]
        if not node_ids:
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        user_uid = payload["user_uid"]
        conversation_uid = payload["conversation_uid"]
        table = (
            compressed_context if payload.get("name") == "__COMPRESSOR__" else messages
        )
        deleted_rows = await self.connection.fetch_all(
            deletion_statement(table, payload, allow_forever=False)
            .where(
                table.c.user_uid == user_uid,
                table.c.conversation_uid == conversation_uid,
                table.c.node_id.in_(node_ids),
            )
            .returning(table.c.message_uid)
        )
        deleted = [row for row in deleted_rows if row["message_uid"]]
        return {"success": True, "messages": deleted}

    async def _read_messages(self, payload: dict) -> dict:
        """Fetch both message subtypes after a cursor, including deleted topology.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``. ``cursor``
                defaults to zero, is converted to ``int`` and clamped to zero.
                ``limit`` defaults to 65535 and is converted to ``int``; SQLite
                treats a negative limit as unlimited.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows, "next_cursor": int}``.
                Rows follow ascending ``msg_cursor`` order and contain
                ``message_uid``, ``msg_cursor``, ``role``, ``name``, ``content``,
                ``protocol``, ``item``, ``usage``, ``call_id``, ``metadata``,
                ``extensions``, ``timestamp``, ``generation_id``, ``node_id``,
                ``parent_id``, ``user_uid``, ``conversation_uid`` and integer
                ``is_deleted``. JSON columns are decoded; internal ``id`` and
                ``conversation_id`` are never returned.
                ``next_cursor`` is the last row's cursor plus one, or the clamped
                input cursor if no rows match.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table, with
                no ``next_cursor`` key.
        """
        after_cursor = max(int(payload.get("cursor", 0)), 0)
        history = union_all(
            *(
                select(*(table.c[column.name] for column in MESSAGE_RECORD_COLUMNS)).where(
                    table.c.user_uid == payload["user_uid"],
                    table.c.conversation_uid == payload["conversation_uid"],
                    table.c.msg_cursor >= after_cursor,
                    active_conversation(table.c.conversation_uid),
                )
                for table in (messages, compressed_context)
            )
        ).subquery()
        rows = await self.connection.fetch_all(
            select(history)
            .order_by(history.c.msg_cursor)
            .limit(int(payload.get("limit", 65535))),
            json_fields=("content",),
            row_decoder=decode_message_row,
        )
        return {
            "success": True,
            "messages": rows,
            "next_cursor": rows[-1]["msg_cursor"] + 1 if rows else after_cursor,
        }

    async def _search_records(self, payload: dict) -> dict:
        """Search undeleted user/assistant messages in undeleted conversations.

        Args:
            payload: Required string ``keyword`` and ``user_uid`` for the search.
                Whitespace, underscores and backslashes become LIKE wildcards;
                percent signs remain wildcards. A keyword containing only those
                characters returns an empty success without querying the database.
                Optional ``conversation_uid`` scopes the search. Pass the previous
                ``next_cursor`` as ``cursor`` to fetch the next page.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows, "next_cursor": dict | None}``.
                At most 20 nodes, newest matching message per conversation/node,
                ordered by timestamp, msg_cursor and conversation_uid descending.
                Empty node IDs are treated as separate messages. Rows contain the
                complete flat message record plus title and last_active_at.
                The cursor contains timestamp, msg_cursor and conversation_uid;
                fewer than 20 rows returns None. A full final page may be followed
                by an empty page. Internal database IDs are not returned.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table.
        """
        keyword = payload["keyword"]
        if not re.sub(r"[%_\\\s]+", "", keyword):
            return {"success": True, "messages": [], "next_cursor": None}
        keyword = re.sub(r"[_\\\s]+", "%", keyword)
        keyword = re.sub(r"%+", "%", keyword).strip("%")
        return await self._search_messages_page(
            payload, messages.c.content.like(f"%{keyword}%")
        )

    async def _search_records_vec(self, payload: dict) -> dict:
        """Search message bodies by cosine similarity, then paginate by time.

        Args:
            payload: Required ``user_uid`` and ``keyword`` strings. Optional
                ``conversation_uid`` scopes the search. Pass the previous
                ``next_cursor`` as ``cursor`` (timestamp, msg_cursor and
                conversation_uid). ``min_similarity`` defaults to 0.5 and must
                be between -1 and 1. Disabled embedding uses keyword search.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows,
            "next_cursor": dict | None}``. Uses the node grouping, message
            records and reverse chronological order of ``search_messages``;
            vector results additionally contain ``similarity``. Excludes stale
            vectors before the 20-node page limit. Empty keywords return no
            matches. A None cursor ends pagination.
            Failure: ``{"success": False, "code": int, "messages": str}``,
                using the standard database.utils.errors table.
            Business rejection: ``{"success": True, "code": int, "messages": str}``,
                with a nonzero code and standard message, returned directly.
        """
        if self.embeddings.model is None:
            return await self._search_records(payload)
        keyword = payload["keyword"].strip()
        if not keyword:
            return {"success": True, "messages": [], "next_cursor": None}
        minimum = float(payload.get("min_similarity", 0.5))
        if not -1 <= minimum <= 1:
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        vector = (await self.embeddings.model.encode([keyword], query=True))[0]
        table = self.embeddings.model.table
        similarity = 1 - func.vec_distance_cosine(table.c.embedding, vector)
        return await self._search_messages_page(
            payload, similarity >= minimum, similarity=similarity
        )

    async def _search_messages_page(
        self,
        payload: dict,
        predicate: ColumnElement[bool],
        *,
        similarity: ColumnElement[float] | None = None,
    ) -> dict:
        source = messages.join(
            conversations, conversations.c.id == messages.c.conversation_id
        )
        extra_columns = []
        if similarity is not None:
            table = self.embeddings.model.table
            source = source.join(table, table.c.message_id == messages.c.id)
            extra_columns.append(similarity.label("similarity"))
        matches = (
            select(
                *MESSAGE_RECORD_COLUMNS,
                conversations.c.title,
                conversations.c.last_active_at,
                *extra_columns,
                func.row_number()
                .over(
                    partition_by=(
                        messages.c.conversation_id,
                        messages.c.node_id,
                        case(
                            (messages.c.node_id == "", messages.c.message_uid),
                            else_="",
                        ),
                    ),
                    order_by=(
                        messages.c.timestamp.desc(),
                        messages.c.msg_cursor.desc(),
                    ),
                )
                .label("node_rank"),
            )
            .select_from(source)
            .where(
                conversations.c.user_uid == payload["user_uid"],
                conversations.c.is_deleted == 0,
                active_account(conversations.c.user_uid),
                messages.c.is_deleted == 0,
                messages.c.role.in_(["user", "assistant"]),
                predicate,
            )
        )
        if payload.get("conversation_uid") is not None:
            matches = matches.where(
                conversations.c.conversation_uid == payload["conversation_uid"]
            )
        grouped = matches.subquery()
        page = select(*(c for c in grouped.c if c.name != "node_rank")).where(
            grouped.c.node_rank == 1
        )
        if cursor := payload.get("cursor"):
            page = page.where(
                tuple_(
                    grouped.c.timestamp,
                    grouped.c.msg_cursor,
                    grouped.c.conversation_uid,
                )
                < tuple_(
                    cursor["timestamp"].replace("T", " "),
                    int(cursor["msg_cursor"]),
                    cursor["conversation_uid"],
                )
            )
        rows = await self.connection.fetch_all(
            page.order_by(
                grouped.c.timestamp.desc(),
                grouped.c.msg_cursor.desc(),
                grouped.c.conversation_uid.desc(),
            ).limit(20),
            json_fields=("content",),
            row_decoder=decode_message_row,
        )
        return {
            "success": True,
            "messages": rows,
            "next_cursor": {
                key: rows[-1][key]
                for key in ("timestamp", "msg_cursor", "conversation_uid")
            }
            if len(rows) == 20
            else None,
        }

    async def _read_compressed_contexts(self, payload: dict) -> dict:
        """Read live compressed messages, optionally selecting their own node IDs.

        Args:
            payload: Required ``user_uid`` and ``conversation_uid``.
                Optional ``node_ids`` limits the compressed records' node_id;
                an empty list returns no rows without querying SQLite.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``.
                Rows have the same decoded message fields as ``list_messages``,
                without internal IDs. Rows follow ascending creation cursor.
                Ordinary parents are not queried; branch construction uses the
                complete combined history through _read_messages.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table.
        """
        node_ids = payload.get("node_ids")
        if node_ids is not None and not node_ids:
            return {"success": True, "messages": []}
        statement = select(*COMPRESSED_RECORD_COLUMNS).where(
            compressed_context.c.user_uid == payload["user_uid"],
            compressed_context.c.conversation_uid == payload["conversation_uid"],
            compressed_context.c.is_deleted == 0,
            active_conversation(compressed_context.c.conversation_uid),
        )
        if node_ids is not None:
            statement = statement.where(compressed_context.c.node_id.in_(node_ids))
        rows = await self.connection.fetch_all(
            statement.order_by(compressed_context.c.msg_cursor),
            json_fields=("content",),
            row_decoder=decode_message_row,
        )
        return {"success": True, "messages": rows}
