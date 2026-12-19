"""One engine and serialized transaction boundary shared by all database services."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine
from sqlalchemy.sql import Executable

from alira.modules.database.config import SQLITE_DATABASE
from alira.modules.database.src.helper.sqlite import (
    create_engine,
    database_io,
    engine_transaction,
    initialize_schema,
)
from alira.modules.database.src.services.base import service
from alira.modules.database.src.utils.serialization import (
    decode_json_fields,
    normalize_row,
)


@service(name="database")
class DatabaseConnection:
    """Own engine access and serialize transactions, including in-memory SQLite.

    Runtime opens and releases this service. Every business service borrows the
    same object; cancellation finishes driver I/O before rollback or reuse.
    """

    def __init__(self, db_path: str | Path | None = None) -> None:
        selected = str(SQLITE_DATABASE if db_path is None else db_path)
        self._db_path = (
            selected if selected == ":memory:" else str(Path(selected).expanduser())
        )
        self.engine: AsyncEngine | None = None
        self.lock = asyncio.Lock()

    async def start(self) -> None:
        """Open the shared engine and initialize current tables once.

        The runtime calls this before dependent services start. Initialization
        failures dispose the partial engine; a later start may retry. Existing
        users tables gain a nullable password column; other existing table
        structures are not migrated. Repeated starts preserve the current engine.
        """
        async with self.lock:
            if self.engine is not None:
                return
            if self._db_path != ":memory:":
                Path(self._db_path).resolve().parent.mkdir(parents=True, exist_ok=True)
            engine = create_engine(self._db_path)
            try:
                await initialize_schema(engine)
            except BaseException:
                await database_io(engine.dispose())
                raise
            self.engine = engine

    async def stop(self) -> None:
        """Dispose the engine after dependent services finish cleanup; restartable."""
        async with self.lock:
            if self.engine is not None:
                try:
                    await database_io(self.engine.dispose())
                finally:
                    self.engine = None

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        """Commit one serialized unit of work, or roll it back on any failure.

        Raises RuntimeError before startup or after shutdown. Cancellation waits
        for current driver I/O before rollback so in-memory databases survive.
        """
        async with self.lock:
            if self.engine is None:
                raise RuntimeError(
                    "SQLite database is not initialized, call start() first"
                )
            async with engine_transaction(self.engine) as connection:
                yield connection

    async def execute(
        self,
        statement: Executable,
        params: dict[str, Any] | list[dict[str, Any]] | None = None,
    ) -> int:
        """Execute a statement or parameter batch and return its affected row count."""
        async with self.transaction() as connection:
            result = await database_io(connection.execute(statement, params))
            return result.rowcount

    async def fetch_all(
        self,
        statement: Executable,
        params: dict[str, Any] | None = None,
        *,
        json_fields: tuple[str, ...] = (),
        row_decoder: Callable[[dict], dict] | None = None,
    ) -> list[dict[str, Any]]:
        """Materialize, normalize and decode each row in one pass."""
        async with self.transaction() as connection:
            result = await database_io(connection.execute(statement, params))
            rows = []
            for row in result.mappings():
                record = decode_json_fields(normalize_row(dict(row)), json_fields)
                if row_decoder is not None:
                    record = row_decoder(record)
                rows.append(record)
            return rows
