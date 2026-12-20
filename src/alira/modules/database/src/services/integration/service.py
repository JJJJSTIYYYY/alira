"""LLM providers and MCP server configuration with read-through caching."""

from collections.abc import Callable
from copy import deepcopy
from operator import itemgetter
from uuid import uuid4

from sqlalchemy import func, insert, select, update
from sqlalchemy.sql import Executable

from alira.modules.database.config import STATIC_CACHE_DEFAULT_EXPIRE_SECONDS
from alira.modules.database.src.helper.cache_keys import (
    build_resource_key,
    build_resource_prefix,
)
from alira.modules.database.src.helper.deletion import deletion_statement
from alira.modules.database.src.schema.tables import (
    llm_provider,
    mcp_server,
)
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.serialization import (
    decode_provider_row,
    encode_json,
    encode_optional_json,
)

PROVIDER_COLUMNS = tuple(
    column for column in llm_provider.c if column.name not in {"id", "is_deleted"}
)
MCP_COLUMNS = tuple(
    column for column in mcp_server.c if column.name not in {"id", "is_deleted"}
)
ENABLED_MCP_COLUMNS = tuple(
    mcp_server.c[name]
    for name in ("mcp_id", "mcp_name", "transport", "endpoint", "config")
)


@service(name="integration")
class IntegrationService:
    """Own provider and MCP metadata and independently mutable read snapshots.

    Returned values are independently mutable. Empty resource lists are cached;
    committed updates refresh existing cache entries. Creation and deletion
    invalidate affected snapshots after their transaction commits.
    """

    def __init__(self, connection: DatabaseConnection, cache: CacheService) -> None:
        self.connection = connection
        self.cache = cache

    async def _read_resource(
        self,
        statement: Executable,
        *,
        cache_group: str,
        cache_key: str,
        json_fields: tuple[str, ...] = (),
        row_decoder: Callable[[dict], dict] | None = None,
    ) -> list[dict]:
        """Read a disposable snapshot, populating only successful database reads."""
        key = build_resource_key({"cache_group": cache_group, "cache_key": cache_key})
        cached = self.cache.get(key)
        if cached is not None:
            return deepcopy(cached)
        with self.cache.optimistic(key) as unchanged:
            rows = await self.connection.fetch_all(
                statement, json_fields=json_fields, row_decoder=row_decoder
            )
            if unchanged():
                self.cache.set(key, deepcopy(rows), STATIC_CACHE_DEFAULT_EXPIRE_SECONDS)
        return rows

    def _update_resource(
        self, cache_group: str, cache_key: str, identity: str, row: dict
    ) -> None:
        """Update a warm snapshot and invalidate older in-flight cache fills."""
        key = build_resource_key({"cache_group": cache_group, "cache_key": cache_key})
        cached = self.cache.get(key)
        if cached is None:
            self.cache.touch(key)
            return
        for index, item in enumerate(cached):
            if item[identity] == row[identity]:
                cached[index] = row
                break
        else:
            cached.append(row)
            cached.sort(key=itemgetter("created_at"), reverse=True)
        self.cache.set(key, cached, STATIC_CACHE_DEFAULT_EXPIRE_SECONDS)

    def _invalidate_resource(
        self, cache_group: str, cache_key: str | None = None
    ) -> None:
        """Drop one resource or a whole group after its committed write."""
        target = {"cache_group": cache_group}
        if cache_key is None:
            self.cache.delete_prefix(build_resource_prefix(target))
        else:
            self.cache.delete(build_resource_key({**target, "cache_key": cache_key}))

    async def _update_enabled_mcp(self, row: dict) -> None:
        """Patch enabled membership, preserving the list's creation-time order."""
        key = build_resource_key({"cache_group": "mcp", "cache_key": "enabled"})
        cached = self.cache.get(key)
        if cached is None:
            self.cache.touch(key)
            return
        for index, item in enumerate(cached):
            if item["mcp_id"] == row["mcp_id"]:
                if row["enabled"]:
                    cached[index] = {
                        column.name: row[column.name] for column in ENABLED_MCP_COLUMNS
                    }
                else:
                    del cached[index]
                self.cache.set(key, cached, STATIC_CACHE_DEFAULT_EXPIRE_SECONDS)
                return
        if not row["enabled"]:
            self.cache.touch(key)
            return
        self.cache.touch(key)
        # The enabled projection omits creation times. Fetch its canonical
        # order only when a server joins this cached list.
        with self.cache.optimistic(key) as unchanged:
            enabled = await self.connection.fetch_all(
                select(*ENABLED_MCP_COLUMNS)
                .where(mcp_server.c.is_deleted == 0, mcp_server.c.enabled == 1)
                .order_by(mcp_server.c.created_at.asc()),
                json_fields=("config",),
            )
            if unchanged():
                self.cache.set(key, enabled, STATIC_CACHE_DEFAULT_EXPIRE_SECONDS)

    @query
    async def create_llm_provider(self, payload: dict) -> dict:
        """Create a provider and invalidate its list and item caches.

        Args:
            payload: Required ``provider_name`` and a my-llm ``ProviderProfile``
                instance as ``profile``. Optional ``description`` defaults to None.
                Calls profile.to_dict() and stores the complete JSON object,
                including nested models and parameter declarations. Profile
                values must be JSON-serializable after export.
                Generates a fresh provider_id without mutating the payload.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"provider_id": provider_id}}``.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        provider_id = uuid4().hex
        await self.connection.execute(
            insert(llm_provider).values(
                provider_id=provider_id,
                provider_name=payload["provider_name"],
                profile=encode_json(payload["profile"].to_dict()),
                description=payload.get("description"),
            )
        )
        self._invalidate_resource("providers:list", "all")
        self._invalidate_resource("providers:item", provider_id)
        return {"success": True, "messages": {"provider_id": provider_id}}

    @query
    async def list_llm_providers(self, payload: dict) -> dict:
        """List all providers.

        Args:
            payload: No required keys; use an empty dictionary.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Rows have ``provider_id``, ``provider_name``, a ``ProviderProfile``
                instance as ``profile``, nullable ``description`` and string
                ``created_at``. Profiles are reconstructed using from_dict()
                before caching; returned profiles and nested models are
                independently mutable, including on cache hits.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self._read_resource(
            select(*PROVIDER_COLUMNS)
            .where(llm_provider.c.is_deleted == 0)
            .order_by(llm_provider.c.created_at.desc()),
            cache_group="providers:list",
            cache_key="all",
            row_decoder=decode_provider_row,
        )
        return {"success": True, "messages": rows}

    @query
    async def get_llm_provider(self, payload: dict) -> dict:
        """Get one provider by id.

        Args:
            payload: Required ``provider_id``.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, with zero or one row
                shaped as in ``list_llm_providers``, including a ProviderProfile.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self._read_resource(
            select(*PROVIDER_COLUMNS)
            .where(
                llm_provider.c.provider_id == payload["provider_id"],
                llm_provider.c.is_deleted == 0,
            )
            .limit(1),
            cache_group="providers:item",
            cache_key=payload["provider_id"],
            row_decoder=decode_provider_row,
        )
        return {"success": True, "messages": rows}

    @query
    async def update_llm_provider(self, payload: dict) -> dict:
        """Update a live provider and refresh its existing list and item caches.

        Args:
            payload: Required ``provider_id``. Optional
                ``provider_name``, ``description`` and a ``ProviderProfile`` as
                ``profile``. Missing or None values leave their fields unchanged.
                Calls to_dict() on a supplied profile and replaces the complete
                saved configuration. Use ProviderProfile() to clear declarations.
                The committed row is reconstructed using from_dict() before
                refreshing existing cache entries.
                Deletion is available only through delete_llm_provider;
                is_deleted is ignored.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {}}``, even if no
                undeleted provider matches. Deleted providers cannot be restored.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        profile = payload.get("profile")
        rows = await self.connection.fetch_all(
            update(llm_provider)
            .where(
                llm_provider.c.provider_id == payload["provider_id"],
                llm_provider.c.is_deleted == 0,
            )
            .values(
                provider_name=func.coalesce(
                    payload.get("provider_name"), llm_provider.c.provider_name
                ),
                profile=func.coalesce(
                    encode_json(profile.to_dict()) if profile is not None else None,
                    llm_provider.c.profile,
                ),
                description=func.coalesce(
                    payload.get("description"), llm_provider.c.description
                ),
            )
            .returning(*PROVIDER_COLUMNS),
            row_decoder=decode_provider_row,
        )
        if rows:
            row = rows[0]
            self._update_resource("providers:list", "all", "provider_id", row)
            self._update_resource(
                "providers:item", payload["provider_id"], "provider_id", row
            )
        return {"success": True, "messages": {}}

    @query
    async def create_mcp_server(self, payload: dict) -> dict:
        """Create an MCP server and invalidate the shared server lists.

        Args:
            payload: Required ``mcp_name``, ``transport``
                and ``endpoint`` (which may be ``None``). Transport must be
                ``stdio``, ``http``, ``streamable_http``, ``websocket`` or ``sse``.
                Optional JSON-serializable ``config`` defaults to an empty object
                when absent; ``description`` defaults to ``None``. Generates a fresh mcp_id.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {"mcp_id": mcp_id}}``.
                New servers are enabled with a tool count of zero.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        mcp_id = uuid4().hex
        await self.connection.execute(
            insert(mcp_server).values(
                mcp_id=mcp_id,
                mcp_name=payload["mcp_name"],
                transport=payload["transport"],
                endpoint=payload["endpoint"],
                config=encode_json(payload.get("config", {})),
                description=payload.get("description"),
            )
        )
        self._invalidate_resource("mcp")
        return {"success": True, "messages": {"mcp_id": mcp_id}}

    @query
    async def list_mcp_servers(self, payload: dict) -> dict:
        """List all MCP servers.

        Args:
            payload: No required keys; use an empty dictionary.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Rows have ``mcp_id``, ``mcp_name``, ``transport``, nullable
                ``endpoint``, decoded ``config``, nullable ``description``,
                integer ``enabled`` and ``tool_count``, and string ``created_at``.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self._read_resource(
            select(*MCP_COLUMNS)
            .where(mcp_server.c.is_deleted == 0)
            .order_by(mcp_server.c.created_at.desc()),
            cache_group="mcp",
            cache_key="all",
            json_fields=("config",),
        )
        return {"success": True, "messages": rows}

    @query
    async def list_enabled_mcp_servers(self, payload: dict) -> dict:
        """List all enabled MCP servers.

        Args:
            payload: No required keys; use an empty dictionary.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": rows}``, possibly empty.
                Rows have ``mcp_id``, ``mcp_name``, ``transport``, nullable
                ``endpoint`` and decoded ``config``.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        rows = await self._read_resource(
            select(*ENABLED_MCP_COLUMNS)
            .where(
                mcp_server.c.enabled == 1,
                mcp_server.c.is_deleted == 0,
            )
            .order_by(mcp_server.c.created_at.asc()),
            cache_group="mcp",
            cache_key="enabled",
            json_fields=("config",),
        )
        return {"success": True, "messages": rows}

    @query
    async def update_mcp_server(self, payload: dict) -> dict:
        """Update a live MCP server and refresh its existing cached lists.

        Args:
            payload: Required ``mcp_id``. Optional ``mcp_name``,
                ``transport``, ``endpoint``, ``config``, ``description``, ``enabled``,
                ``tool_count``; absent or ``None`` values leave
                fields unchanged. Config is encoded as a native JSON value.
                Transport retains its schema constraints. Deletion is available
                only through delete_mcp_server; is_deleted is ignored.

        Returns:
            Success: ``{"success": True, "code": 0, "messages": {}}``, even if no
                undeleted server matches. Deleted servers cannot be restored.
            Failure: ``{"success": False, "code": int, "messages": str}``
                using the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        config = encode_optional_json(payload.get("config"))
        rows = await self.connection.fetch_all(
            update(mcp_server)
            .where(
                mcp_server.c.mcp_id == payload["mcp_id"],
                mcp_server.c.is_deleted == 0,
            )
            .values(
                mcp_name=func.coalesce(payload.get("mcp_name"), mcp_server.c.mcp_name),
                transport=func.coalesce(
                    payload.get("transport"), mcp_server.c.transport
                ),
                endpoint=func.coalesce(payload.get("endpoint"), mcp_server.c.endpoint),
                config=func.coalesce(config, mcp_server.c.config),
                description=func.coalesce(
                    payload.get("description"), mcp_server.c.description
                ),
                enabled=func.coalesce(payload.get("enabled"), mcp_server.c.enabled),
                tool_count=func.coalesce(
                    payload.get("tool_count"), mcp_server.c.tool_count
                ),
            )
            .returning(*MCP_COLUMNS),
            json_fields=("config",),
        )
        if rows:
            row = rows[0]
            self._update_resource("mcp", "all", "mcp_id", row)
            await self._update_enabled_mcp(row)
        return {"success": True, "messages": {}}

    @query
    async def delete_llm_provider(self, payload: dict) -> dict:
        """Delete a provider softly, or physically for boolean forever=True.

        Requires provider_id. Success has empty messages even for no match.
        Invalidate provider item/list caches only after commit.
        """
        await self.connection.execute(
            deletion_statement(llm_provider, payload).where(
                llm_provider.c.provider_id == payload["provider_id"]
            )
        )
        self._invalidate_resource("providers:list", "all")
        self._invalidate_resource("providers:item", payload["provider_id"])
        return {"success": True, "messages": {}}

    @query
    async def delete_mcp_server(self, payload: dict) -> dict:
        """Delete an MCP server softly, or physically for boolean forever=True.

        Requires mcp_id. Success has empty messages even for no match.
        Invalidate MCP list/item caches only after commit.
        """
        await self.connection.execute(
            deletion_statement(mcp_server, payload).where(
                mcp_server.c.mcp_id == payload["mcp_id"]
            )
        )
        self._invalidate_resource("mcp")
        return {"success": True, "messages": {}}
