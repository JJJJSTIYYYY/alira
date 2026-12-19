"""Module-local service declarations and coded asynchronous business handlers."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import wraps
from inspect import iscoroutinefunction
from typing import cast, overload

from alira.modules.database.src.utils.errors import (
    StoreCode,
    exception_code,
    failure_result,
)
from alira.shared.logger import logger

type TaskHandler = Callable[..., Awaitable[dict]]


@dataclass(frozen=True, slots=True)
class ServiceDefinition:
    """A service class and its declared action aliases, without runtime instances.

    ``handlers`` maps external handler names to Python method attribute names.
    Only ``query`` methods are callable through the query dispatcher.
    """

    name: str
    cls: type
    handlers: dict[str, str]


_registry: dict[str, ServiceDefinition] = {}


def _validate_name(name: str) -> None:
    if not name or not name.isidentifier():
        raise ValueError(f"Service and handler names must be identifiers: {name!r}")


def service(*, name: str):
    """Register a service class without constructing it or opening resources.

    Args:
        name: Unique service name used as the first segment of an action.

    Returns:
        A decorator preserving the class and recording its effective handlers,
        including inherited declarations. An undecorated override hides the
        inherited declaration. Runtime instances belong to each store thread.

    Raises:
        ValueError: A name is invalid, a service name is already registered, or
            two effective methods declare the same handler alias.
    """
    _validate_name(name)

    def decorate[T: type](cls: T) -> T:
        if name in _registry:
            raise ValueError(f"Duplicate service name: {name}")
        handlers = {}
        for attribute in dir(cls):
            handler_name = getattr(getattr(cls, attribute), "_handler_name", None)
            if handler_name is not None:
                if handler_name in handlers:
                    raise ValueError(
                        f"Duplicate service handler: {name}.{handler_name}"
                    )
                handlers[handler_name] = attribute
        _registry[name] = ServiceDefinition(name, cls, handlers)
        return cls

    return decorate


def get_service_definitions() -> tuple[ServiceDefinition, ...]:
    """Snapshot declarations after the runtime imports its built-in services."""
    return tuple(_registry.values())


@overload
def query[Handler: TaskHandler](handler: Handler) -> Handler: ...


@overload
def query(
    *, name: str | None = None
) -> Callable[[TaskHandler], TaskHandler]: ...


def query(handler=None, *, name: str | None = None):
    """Declare an async business entry point with sanitized, coded results.

    Supports ``@query`` and ``@query(name="alias")``. The
    default alias is the method name. Successful results gain code 0 if absent;
    explicit nonzero business codes are preserved. Exceptions become standard
    failures, while cancellation propagates. Lifecycle and private SQL helpers
    remain undecorated. This decorator does not instantiate or register a service.

    Raises:
        TypeError: The decorated function is not async.
        ValueError: The selected handler name is not an identifier.
    """

    def decorate[Handler: TaskHandler](operation: Handler) -> Handler:
        if not iscoroutinefunction(operation):
            raise TypeError(
                f"Service handler '{operation.__name__}' must be async function"
            )
        handler_name = operation.__name__ if name is None else name
        _validate_name(handler_name)

        @wraps(operation)
        async def wrapper(*args, **kwargs) -> dict:
            try:
                result = await operation(*args, **kwargs)
                if result["success"]:
                    result.setdefault("code", int(StoreCode.SUCCESS))
                return result
            except Exception as exc:
                code = exception_code(exc)
                if code == StoreCode.INTERNAL_ERROR:
                    logger.exception("Store operation %s failed", operation.__name__)
                else:
                    logger.warning(
                        "Store operation %s failed: %s", operation.__name__, code.name
                    )
                return failure_result(code)

        wrapper._handler_name = handler_name
        return cast(Handler, wrapper)

    return decorate if handler is None else decorate(handler)
