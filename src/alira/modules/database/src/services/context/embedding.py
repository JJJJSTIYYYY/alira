"""Background message vector maintenance."""

import asyncio
from typing import Any
from uuid import uuid4

from sqlalchemy import LargeBinary, bindparam, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.sql import Select

from alira.modules.database.src.helper.message_embedding import (
    MessageEmbedding,
)
from alira.modules.database.src.helper.sqlite import database_io
from alira.modules.database.src.helper.visibility import active_conversation
from alira.modules.database.src.schema.tables import messages
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.errors import (
    ERROR_MESSAGES,
    StoreCode,
    business_error_result,
    exception_code,
)
from alira.shared.logger import logger


class _MessageEmbeddings:
    """Own the local encoder and background indexing tasks."""

    def __init__(self, connection: DatabaseConnection) -> None:
        self.connection = connection
        self.model: MessageEmbedding | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._sync_task: asyncio.Task[None] | None = None
        self._sync_status: dict[str, Any] | None = None

    def initialize(self, model: MessageEmbedding | None) -> None:
        """Attach the initialized model and clear status from a previous run."""
        self.model = model
        self._sync_task = None
        self._sync_status = None

    async def drain(self) -> None:
        """Finish committed indexing and backfill work before engine disposal."""
        try:
            if self._sync_task is not None:
                await database_io(self._sync_task)
        finally:
            await self._wait_for_embedding_tasks()

    async def close(self) -> None:
        """Release the model after draining indexing."""
        if self.model is not None:
            try:
                await self.model.close()
            finally:
                self.model = None

    async def _wait_for_embedding_tasks(self) -> None:
        if self._tasks:
            await database_io(asyncio.gather(*self._tasks, return_exceptions=True))

    def schedule(self, message_id: int) -> None:
        """Index an already committed ordinary message in the background."""
        task = asyncio.create_task(self._index_message(message_id))
        self._tasks.add(task)
        task.add_done_callback(self._embedding_done)

    def _embedding_done(self, task: asyncio.Task[None]) -> None:
        self._tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error("Message embedding failed: %s", error)

    def _unindexed_messages(self) -> Select:
        table = self.model.table
        return select(messages.c.id, messages.c.message_uid, messages.c.content).where(
            messages.c.is_deleted == 0,
            active_conversation(messages.c.conversation_uid),
            messages.c.role.in_(["user", "assistant"]),
            ~select(table.c.message_id)
            .where(table.c.message_id == messages.c.id)
            .exists(),
        )

    async def _embed_message_rows(self, rows: list[dict]) -> int:
        bodies = []
        for row in rows:
            body = "\n".join(
                block["text"] for block in row["content"] if block["type"] == "text"
            )
            if body.strip():
                bodies.append((row["id"], row["message_uid"], body))
        if not bodies:
            return 0
        vectors = await self.model.encode([body for _, _, body in bodies])
        # Encoding yields to account/message deletion. Insert only if the same
        # visible message still exists; SQLite may reuse a deleted numeric ID.
        return await self.connection.execute(
            sqlite_insert(self.model.table)
            .from_select(
                ["message_id", "embedding"],
                select(messages.c.id, bindparam("vector", type_=LargeBinary)).where(
                    messages.c.id == bindparam("source_id"),
                    messages.c.message_uid == bindparam("source_uid"),
                    messages.c.is_deleted == 0,
                    active_conversation(messages.c.conversation_uid),
                ),
            )
            .on_conflict_do_nothing(index_elements=["message_id"]),
            [
                {"source_id": message_id, "source_uid": message_uid, "vector": vector}
                for (message_id, message_uid, _), vector in zip(
                    bodies, vectors, strict=True
                )
            ],
        )

    async def _index_message(self, message_id: int) -> None:
        rows = await self.connection.fetch_all(
            self._unindexed_messages().where(messages.c.id == message_id),
            json_fields=("content",),
        )
        await self._embed_message_rows(rows)

    async def sync_messages_embedding(self, payload: dict | None = None) -> dict:
        """Backfill missing visible messages in the current model's index.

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
                Soft-deleted records retain existing vectors; physical deletion
                removes vectors only through the message foreign key.
            Disabled embedding: ``{"success": True, "code": 2004,
            "messages": "Message embedding is disabled."}``, returned directly.
            Unexpected exceptions use success=False and a standard error code
                and message. Background failures are recorded in task status.
            Business rejection: ``{"success": True, "code": int, "messages": str}``,
                with a nonzero code and standard message, returned directly.
        """
        if self.model is None:
            return business_error_result(StoreCode.EMBEDDING_DISABLED)
        # Admission has no await: calls on the store loop share one active task.
        if self._sync_task is None or self._sync_task.done():
            self._sync_status = {
                "task_id": str(uuid4()),
                "status": "running",
                "inserted": 0,
                "deleted": 0,
                "error": None,
            }
            self._sync_task = asyncio.create_task(
                self._sync_messages_embedding(self._sync_status)
            )
        return {
            "success": True,
            "messages": {"task_id": self._sync_status["task_id"]},
        }

    async def get_messages_embedding_sync_status(
        self, payload: dict | None = None
    ) -> dict:
        """Get a snapshot of the current model's most recent sync task.

        Args:
            payload: Optional dictionary with ``task_id`` to identify the task.
                Omit it or pass ``{}`` to query the most recent task.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": status}``. Status contains
                ``task_id``, ``status`` (running/completed/failed), ``inserted``
                committed record count, ``deleted`` (always zero because sync
                retains existing vectors), and nullable ``error``.
                Only the most recent task is retained; restarting the service
                clears this in-memory status.
            Missing or mismatched task: ``{"success": True, "code": 2005,
            "messages": "Message embedding sync task not found."}``, returned directly.
            Unexpected exceptions use success=False and a standard error code
                and message.
            Business rejection: ``{"success": True, "code": int, "messages": str}``,
                with a nonzero code and standard message, returned directly.
        """
        status = self._sync_status
        if status is None:
            return business_error_result(StoreCode.SYNC_TASK_NOT_FOUND)
        if payload and payload.get("task_id", status["task_id"]) != status["task_id"]:
            return business_error_result(StoreCode.SYNC_TASK_NOT_FOUND)
        return {"success": True, "messages": dict(status)}

    async def _sync_messages_embedding(self, status: dict[str, Any]) -> None:
        """Backfill visible missing vectors, recording committed progress."""
        try:
            await self._wait_for_embedding_tasks()
            last_id = 0
            while rows := await self.connection.fetch_all(
                self._unindexed_messages()
                .where(messages.c.id > last_id)
                .order_by(messages.c.id)
                .limit(64),
                json_fields=("content",),
            ):
                status["inserted"] += await self._embed_message_rows(rows)
                last_id = rows[-1]["id"]
            status["status"] = "completed"
        except Exception as exc:  # noqa: BLE001 - background task failure boundary
            status["status"] = "failed"
            status["error"] = ERROR_MESSAGES[exception_code(exc)]
            logger.exception("Message embedding sync failed: %s", exc)
