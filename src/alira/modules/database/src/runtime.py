"""Store services and request workers, accessed only on their owning thread."""

import asyncio
from concurrent.futures import CancelledError as QueryCancelledError
from concurrent.futures import Future
from inspect import Parameter, signature
from pathlib import Path
from typing import Any, get_type_hints

from alira.modules.database.src.services import load_builtin_services
from alira.modules.database.src.services.base import (
    ServiceDefinition,
    get_service_definitions,
)
from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.database import DatabaseConnection
from alira.modules.database.src.utils.errors import (
    StoreCode,
    exception_code,
    failure_result,
)
from alira.shared.logger import logger

load_builtin_services()


class _StoreRuntime:
    def __init__(
        self,
        *,
        db_path: str | Path | None,
        cache_max_size: int,
        worker_count: int,
        definitions: tuple[ServiceDefinition, ...] | None = None,
    ):
        self._definitions = {
            item.name: item
            for item in (
                get_service_definitions() if definitions is None else definitions
            )
        }
        self._services: dict[str, Any] = {}
        self._types: dict[type, Any] = {}
        self._order: list[Any] = []
        self._started_services: list[Any] = []
        self._build_services(
            {
                CacheService: CacheService(cache_max_size),
                DatabaseConnection: DatabaseConnection(db_path),
            }
        )
        self._worker_count = worker_count
        self._workers: list[asyncio.Task[None]] = []
        self._queue: asyncio.Queue[tuple[Future[dict], str, dict]] = asyncio.Queue()

    async def start(self) -> None:
        for instance in self._order:
            start = getattr(instance, "start", None)
            if start is not None:
                self._started_services.append(instance)
                await start()
        self._workers = [
            asyncio.create_task(self._worker_loop(), name=f"store-worker-{index}")
            for index in range(self._worker_count)
        ]

    async def stop(self) -> None:
        for worker in self._workers:
            worker.cancel()
        if self._workers:
            await asyncio.gather(*self._workers, return_exceptions=True)
        self._workers.clear()
        while True:
            try:
                future, _, _ = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            future.cancel()
            self._queue.task_done()

        errors = []
        cancellation = None
        while self._started_services:
            instance = self._started_services.pop()
            try:
                await instance.stop()
            except asyncio.CancelledError as exc:
                cancellation = exc
            except Exception as exc:
                logger.exception(
                    "Store shutdown failed for %s", type(instance).__name__
                )
                errors.append(exc)
        cache = self._types.get(CacheService)
        if cache is not None:
            cache.clear()
        if errors:
            if cancellation is not None:
                errors.append(cancellation)
            raise BaseExceptionGroup("Store shutdown failed", errors)
        if cancellation is not None:
            raise cancellation

    def _build_services(self, provided: dict[type, Any]) -> None:
        """Resolve constructor types once, ordering dependencies before consumers."""
        by_type = {}
        for definition in self._definitions.values():
            if definition.cls in by_type:
                raise ValueError(
                    f"Service type registered more than once: {definition.cls.__name__}"
                )
            by_type[definition.cls] = definition
        constructing: list[type] = []

        def build(cls: type):
            if cls in self._types:
                return self._types[cls]
            if cls in constructing:
                chain = " -> ".join(item.__name__ for item in (*constructing, cls))
                raise ValueError(f"Circular service dependency: {chain}")
            definition = by_type[cls]
            constructing.append(cls)
            if cls in provided:
                instance = provided[cls]
            else:
                arguments = {}
                constructor = cls.__init__
                if constructor is not object.__init__:
                    hints = get_type_hints(constructor)
                    for name, parameter in signature(constructor).parameters.items():
                        if name == "self":
                            continue
                        dependency = hints.get(name)
                        if dependency in by_type:
                            arguments[name] = build(dependency)
                        elif parameter.default is Parameter.empty:
                            raise ValueError(
                                f"Unregistered dependency {cls.__name__}.{name}: {dependency}"
                            )
                instance = cls(**arguments)
            constructing.pop()
            self._types[cls] = instance
            self._services[definition.name] = instance
            self._order.append(instance)
            return instance

        for cls in by_type:
            build(cls)

    def get_service(self, name: str) -> Any:
        """Return this runtime's owned service instance; unknown names raise KeyError."""
        return self._services[name]

    def _resolve_action(self, action: str):
        service_name, separator, handler_name = action.partition(".")
        definition = self._definitions.get(service_name)
        if not separator or definition is None:
            return None
        attribute = definition.handlers.get(handler_name)
        if attribute is None:
            return None
        return getattr(self._services[service_name], attribute)

    def submit(self, future: Future[dict], action: str, payload: dict) -> None:
        """Enqueue a thread-safe result handle on the store's event loop."""
        self._queue.put_nowait((future, action, payload))

    async def _worker_loop(self) -> None:
        while True:
            future, action, payload = await self._queue.get()
            try:
                # Claiming the result and cancelling queued work are atomic
                # across threads. Once claimed, an action runs to completion
                # unless the store itself shuts down.
                if not future.set_running_or_notify_cancel():
                    continue
                handler = self._resolve_action(action)
                result = (
                    failure_result(StoreCode.UNKNOWN_ACTION)
                    if handler is None
                    else await handler(payload)
                )
                future.set_result(result)
            except asyncio.CancelledError:
                future.set_exception(QueryCancelledError())
                if asyncio.current_task().cancelling():
                    raise
            except Exception as exc:  # noqa: BLE001 - isolate action failures
                code = exception_code(exc)
                if code == StoreCode.INTERNAL_ERROR:
                    logger.exception("Store action %s failed", action)
                else:
                    logger.warning("Store action %s failed: %s", action, code.name)
                future.set_result(failure_result(code))
            finally:
                self._queue.task_done()
