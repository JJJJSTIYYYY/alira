"""Adapt async module methods to the Apixis request/result contract."""

import asyncio
from collections.abc import Awaitable, Callable
from functools import wraps
from typing import Any

from apixis import ApixEvent, EventHandlerFunc


def as_event_handler[Result](
    method: Callable[..., Awaitable[Result]],
) -> EventHandlerFunc:
    """Adapt an async callable accepting keyword arguments to an event handler.

    Args:
        method: Async function or already bound instance method. Its keyword
            arguments are supplied by the request event's context mapping.

    Returns:
        An async handler accepting one ApixEvent. After the call succeeds, it
        replaces event.context with the return value, including None. The
        callable's name and documentation are preserved for registration.

    Exceptions and cancellation propagate to Apixis; a failed call leaves the
    request context unchanged. Python enforces the callable's argument contract.
    This adapter does not register subscriptions, choose event names, resolve
    module ownership, or create a core. Register its result with bus.subscribe
    during module startup and unregister during shutdown.
    """

    @wraps(method)
    async def handler(event: ApixEvent) -> None:
        event.context = await method(**event.context)

    return handler


def get_event_result(event: ApixEvent | None) -> Any:
    """Read a completed request's context, propagating cancellation and failure.

    Args:
        event: Result of awaiting post_and_wait. The caller owns publication,
            timeout configuration and the business payload's type contract.

    Returns:
        The completed event's context unchanged, including empty or None results.

    Raises:
        asyncio.CancelledError: The request returned None because admitted work
            was cancelled or the core closed.
        RuntimeError: Foreground processing failed. The message includes the
            original event name and complete Apixis error_stack.

    This function only reads the event. It does not retry requests, stop admitted
    handlers, or validate business data. TimeoutError from post_and_wait reaches
    the caller before this function is called.
    """
    if event is None:
        raise asyncio.CancelledError
    if event.has_error:
        raise RuntimeError(f"{event.event_name}: {event.error_stack}")
    return event.context


__all__ = ["as_event_handler", "get_event_result"]
