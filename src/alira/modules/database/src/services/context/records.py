"""Atomic cursor allocation shared by ordinary and compressed message writes."""

from my_llm.middleware.validation import validate_messages
from sqlalchemy import Table, func, insert, update
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from alira.modules.agent.src.shared.model.message import message_wire_from_record
from alira.modules.database.src.helper.sqlite import database_io
from alira.modules.database.src.schema.tables import (
    conversations,
    message_nodes,
    messages,
)
from alira.modules.database.src.services.context.embedding import (
    _MessageEmbeddings,
)
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.errors import StoreCode, business_error_result
from alira.modules.database.src.utils.serialization import (
    encode_json,
    encode_optional_json,
    normalize_row,
)


class MessageRecordWriter:
    """Borrow validated record inputs and atomically store their encoded values.

    The writer does not mutate its payload or record. Both message tables share
    conversation cursor allocation; only ordinary messages trigger indexing.
    """

    def __init__(
        self, connection: DatabaseConnection, embeddings: _MessageEmbeddings
    ) -> None:
        self.connection = connection
        self.embeddings = embeddings

    async def append(self, payload: dict, table: Table) -> dict:
        """Allocate a cursor and store a message atomically in its owning table."""
        user_uid = payload["user_uid"]
        conversation_uid = payload["conversation_uid"]
        message = payload["message"]
        if not message:
            return business_error_result(StoreCode.INVALID_PAYLOAD)
        for field in ("metadata", "extensions", "usage"):
            if message.get(field) is not None and not isinstance(message[field], dict):
                return business_error_result(StoreCode.INVALID_PAYLOAD)
        validate_messages([message_wire_from_record(message)])
        values = {
            "message_uid": message["message_uid"],
            "user_uid": user_uid,
            "conversation_uid": conversation_uid,
            "generation_id": message.get("generation_id", ""),
            "node_id": message.get("node_id", ""),
            "parent_id": message.get("parent_id", ""),
            "role": message["role"],
            "name": message.get("name"),
            "content": encode_json(message["content"]),
            "protocol": message.get("protocol"),
            "item": encode_optional_json(message.get("item")),
            "usage": encode_optional_json(message.get("usage")),
            "call_id": message.get("call_id"),
            "metadata": encode_json(message.get("metadata"), default={}),
            "extensions": encode_json(message.get("extensions"), default={}),
        }
        activity = {
            "latest_cursor": conversations.c.latest_cursor + 1,
            "last_active_at": func.current_timestamp(),
        }
        if table is messages:
            activity["has_new_message"] = 0 if message["role"] == "user" else 1
        else:
            values["last_node_id"] = payload["last_node_id"]
        async with self.connection.transaction() as connection:
            # Allocate the cursor with the first write. SQLite serializes this
            # UPDATE across engines, avoiding a read-then-write race.
            result = await database_io(
                connection.execute(
                    update(conversations)
                    .where(
                        conversations.c.user_uid == user_uid,
                        conversations.c.conversation_uid == conversation_uid,
                        conversations.c.is_deleted == 0,
                    )
                    .values(**activity)
                    .returning(conversations.c.id, conversations.c.latest_cursor)
                )
            )
            conversation = result.mappings().one_or_none()
            if conversation is None:
                return business_error_result(StoreCode.CONVERSATION_NOT_FOUND)
            cursor = conversation["latest_cursor"]
            if table is messages:
                await database_io(
                    connection.execute(
                        sqlite_insert(message_nodes)
                        .values(
                            conversation_id=conversation["id"],
                            node_id=values["node_id"],
                        )
                        .on_conflict_do_nothing(
                            index_elements=["conversation_id", "node_id"],
                        )
                    )
                )
            result = await database_io(
                connection.execute(
                    insert(table)
                    .values(
                        **values,
                        msg_cursor=cursor,
                        conversation_id=conversation["id"],
                    )
                    .returning(table.c.id, table.c.timestamp)
                )
            )
            inserted = result.mappings().one()
            timestamp = inserted["timestamp"]
        if (
            table is messages
            and self.embeddings.model is not None
            and message["role"] in {"user", "assistant"}
        ):
            self.embeddings.schedule(inserted["id"])
        return {
            "success": True,
            "messages": normalize_row(
                {
                    "msg_cursor": cursor,
                    "timestamp": timestamp,
                }
            ),
        }
