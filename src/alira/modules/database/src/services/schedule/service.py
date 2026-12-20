"""Scheduled task configuration and lookup."""

from uuid import uuid4

from sqlalchemy import func, insert, select, update

from alira.modules.database.src.helper.deletion import deletion_statement
from alira.modules.database.src.helper.visibility import active_conversation
from alira.modules.database.src.schema.tables import cron_task
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.serialization import (
    encode_json,
    encode_optional_json,
)


@service(name="schedule")
class ScheduleService:
    """Own scheduled task identities and persistence on the shared connection."""

    def __init__(self, connection: DatabaseConnection) -> None:
        self.connection = connection

    @query
    async def create_cron_task(self, payload: dict) -> dict:
        """Create a scheduled task with an application-level id.

        Args:
            payload: Required ``user_uid`` keys. The schema also
                requires non-None ``conversation_uid``, ``task_name`` and
                ``exec_time``; the service generates task IDs. The conversation
                must belong to user_uid, enforced by its composite foreign key.
                Falsey ``platform`` defaults to ``"default"``; falsey ``repeat``
                defaults to ``"once"``. Repeat permits ``once``, ``day``, ``week``,
                ``month``, ``year`` and ``cron``. ``prompt`` and ``execute`` default
                to ``None``; ``description`` defaults to ``""`` when absent.
                ``extra_config`` defaults to an empty object when absent or
                ``None``; otherwise it is encoded as a native JSON value.
                ``exec_time`` is stored as supplied without date-time validation.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"task_id": task_id}}``.
                New tasks are enabled by default.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        task_id = uuid4().hex
        await self.connection.execute(
            insert(cron_task).values(
                task_id=task_id,
                user_uid=payload["user_uid"],
                conversation_uid=payload.get("conversation_uid"),
                platform=payload.get("platform") or "default",
                name=payload.get("task_name"),
                prompt=payload.get("prompt"),
                execute=payload.get("execute"),
                exec_time=payload.get("exec_time"),
                repeat=payload.get("repeat") or "once",
                extra_config=encode_json(payload.get("extra_config"), default={}),
                description=payload.get("description", ""),
            )
        )
        return {"success": True, "messages": {"task_id": task_id}}

    @query
    async def list_enabled_cron_tasks(self, payload: dict) -> dict:
        """List enabled cron tasks.

        Args:
            payload: Ignored; callers may pass an empty dictionary.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Rows have ``task_id``, ``user_uid``, ``conversation_uid``,
                ``platform``, ``name``, ``prompt``, ``execute``, ``exec_time``,
                ``repeat``, decoded ``extra_config``, nullable ``description``,
                ``created_at`` and ``updated_at``. Time columns are strings.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self.connection.fetch_all(
            select(
                cron_task.c.task_id,
                cron_task.c.user_uid,
                cron_task.c.conversation_uid,
                cron_task.c.platform,
                cron_task.c.name,
                cron_task.c.prompt,
                cron_task.c.execute,
                cron_task.c.exec_time,
                cron_task.c.repeat,
                cron_task.c.extra_config,
                cron_task.c.description,
                cron_task.c.created_at,
                cron_task.c.updated_at,
            )
            .where(
                cron_task.c.enabled == 1,
                cron_task.c.is_deleted == 0,
                active_conversation(cron_task.c.conversation_uid),
            )
            .order_by(cron_task.c.exec_time.asc()),
            json_fields=("extra_config",),
        )
        return {"success": True, "messages": rows}

    @query
    async def list_cron_tasks(self, payload: dict) -> dict:
        """List cron tasks.

        Args:
            payload: Required ``user_uid``.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Rows have ``task_id``, ``conversation_uid``, ``platform``, ``name``,
                ``prompt``, ``execute``, ``exec_time``, ``repeat``, decoded
                ``extra_config``, nullable ``description``, integer ``enabled``,
                ``created_at`` and ``updated_at``. Time columns are strings.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self.connection.fetch_all(
            select(
                cron_task.c.task_id,
                cron_task.c.conversation_uid,
                cron_task.c.platform,
                cron_task.c.name,
                cron_task.c.prompt,
                cron_task.c.execute,
                cron_task.c.exec_time,
                cron_task.c.repeat,
                cron_task.c.extra_config,
                cron_task.c.description,
                cron_task.c.enabled,
                cron_task.c.created_at,
                cron_task.c.updated_at,
            )
            .where(
                cron_task.c.user_uid == payload["user_uid"],
                cron_task.c.is_deleted == 0,
                active_conversation(cron_task.c.conversation_uid),
            )
            .order_by(cron_task.c.exec_time.asc()),
            json_fields=("extra_config",),
        )
        return {"success": True, "messages": rows}

    @query
    async def get_cron_task(self, payload: dict) -> dict:
        """Get cron task.

        Args:
            payload: Required ``task_id``.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, with zero or one
                row shaped as in ``list_cron_tasks`` plus ``user_uid``.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self.connection.fetch_all(
            select(
                cron_task.c.task_id,
                cron_task.c.user_uid,
                cron_task.c.conversation_uid,
                cron_task.c.platform,
                cron_task.c.name,
                cron_task.c.prompt,
                cron_task.c.execute,
                cron_task.c.exec_time,
                cron_task.c.repeat,
                cron_task.c.extra_config,
                cron_task.c.description,
                cron_task.c.enabled,
                cron_task.c.created_at,
                cron_task.c.updated_at,
            )
            .where(
                cron_task.c.task_id == payload["task_id"],
                cron_task.c.is_deleted == 0,
                active_conversation(cron_task.c.conversation_uid),
            )
            .limit(1),
            json_fields=("extra_config",),
        )
        return {"success": True, "messages": rows}

    @query
    async def update_cron_task(self, payload: dict) -> dict:
        """Update a live scheduled task and its enabled status.

        Args:
            payload: Required ``task_id``. Optional ``conversation_uid``,
                ``platform``, ``task_name``, ``prompt``, ``execute``, ``exec_time``,
                ``repeat``, ``extra_config``, ``description`` and ``enabled``;
                absent or ``None`` values leave fields unchanged.
                Config is encoded as a native JSON value.
                A replacement conversation must belong to the task's existing
                account. The repeat/foreign-key constraints still apply. No
                user filter or date-time validation is applied. Deletion is
                available only through delete_cron_task; is_deleted is ignored.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {}}``, even if no
                undeleted task matches. Matching rows update ``updated_at``;
                deleted tasks cannot be restored by this method.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        extra_config = encode_optional_json(payload.get("extra_config"))
        await self.connection.execute(
            update(cron_task)
            .where(
                cron_task.c.task_id == payload["task_id"],
                cron_task.c.is_deleted == 0,
                active_conversation(cron_task.c.conversation_uid),
            )
            .values(
                conversation_uid=func.coalesce(
                    payload.get("conversation_uid"), cron_task.c.conversation_uid
                ),
                platform=func.coalesce(payload.get("platform"), cron_task.c.platform),
                name=func.coalesce(payload.get("task_name"), cron_task.c.name),
                prompt=func.coalesce(payload.get("prompt"), cron_task.c.prompt),
                execute=func.coalesce(payload.get("execute"), cron_task.c.execute),
                exec_time=func.coalesce(
                    payload.get("exec_time"), cron_task.c.exec_time
                ),
                repeat=func.coalesce(payload.get("repeat"), cron_task.c.repeat),
                extra_config=func.coalesce(extra_config, cron_task.c.extra_config),
                description=func.coalesce(
                    payload.get("description"), cron_task.c.description
                ),
                enabled=func.coalesce(payload.get("enabled"), cron_task.c.enabled),
                updated_at=func.current_timestamp(),
            )
        )
        return {"success": True, "messages": {}}

    @query
    async def delete_cron_task(self, payload: dict) -> dict:
        """Delete a task softly, or physically for boolean forever=True.

        Requires task_id; success has empty messages even if no row matches.
        Physical deletion includes previously soft-deleted tasks. No access
        checks are performed; callers own authorization.
        """
        await self.connection.execute(
            deletion_statement(cron_task, payload).where(
                cron_task.c.task_id == payload["task_id"]
            )
        )
        return {"success": True, "messages": {}}
