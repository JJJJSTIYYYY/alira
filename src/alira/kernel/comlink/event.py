"""Common payloads and accessors for Alira request/response and notifications."""

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from functools import wraps
from typing import Any

from apixis import ApixEvent, EventHandlerFunc


@dataclass(slots=True)
class ReqRespDTO:
    """Keep a request mapping and its response in the same event.

    request contains the published arguments and remains available after a
    handler assigns result. A handler may explicitly replace it with set_request
    when the business contract permits. Values are borrowed, not deep copies;
    plugins must treat the request and its nested objects as read-only unless
    the event contract grants permission to change them.

    result defaults to None, which is also a valid response. Foreground event
    completion and errors determine processing status, not result truthiness.
    """

    request: dict[str, Any]
    result: Any = None


@dataclass(frozen=True, slots=True)
class NotificationDTO:
    """Read-only notification payload without a request/response channel.

    data may hold any deepcopy-compatible business type, including None. The
    bus deep-copies the DTO and nested data when its publication method is
    called, isolating the publisher and separate publications. Handlers and
    waiters share the event's snapshot and must treat it as read-only.
    """

    data: Any = None


type EventDTO = ReqRespDTO | NotificationDTO


def _prepare_context(context: EventDTO) -> EventDTO:
    if not isinstance(context, (ReqRespDTO, NotificationDTO)):
        raise TypeError("Alira event context must be ReqRespDTO or NotificationDTO.")
    return deepcopy(context) if isinstance(context, NotificationDTO) else context


def _request_response(event: ApixEvent) -> ReqRespDTO:
    data = event.context
    if not isinstance(data, ReqRespDTO):
        raise TypeError("Request/response access requires ReqRespDTO in event.context.")
    return data


def get_request(event: ApixEvent) -> dict[str, Any]:
    """Return a request mapping without copying or checking processing errors.

    Plugins can inspect the request before, during or after processing, even
    when a handler failed. Notification events raise TypeError.
    """
    return _request_response(event).request


def set_request(event: ApixEvent, request: dict[str, Any]) -> None:
    """Replace a request mapping while preserving its result and DTO identity.

    Only handlers explicitly authorized by the business contract may replace
    requests. Waiters and observers only read them. Notification events raise
    TypeError. This does not copy the mapping or restart processing.
    """
    _request_response(event).request = request


def get_result(event: ApixEvent | None) -> Any:
    """Read a completed response, propagating cancellation and handler failures.

    Returns the stored result unchanged, including empty values and None.
    It never changes the request, retries a call, or stops admitted handlers.
    Call after post_and_wait or a processed waiter; this does not wait itself.

    Raises:
        asyncio.CancelledError: post_and_wait returned None for cancelled work
            or core closure.
        RuntimeError: Foreground processing failed; the message retains the
            event's original name and complete Apixis error_stack.
        TypeError: The event does not carry ReqRespDTO.

    TimeoutError from publication or waiting propagates before this is called.
    """
    if event is None:
        raise asyncio.CancelledError
    if event.has_error:
        raise RuntimeError(f"{event.event_name}: {event.error_stack}")
    return _request_response(event).result


def set_result(event: ApixEvent, result: Any) -> None:
    """Assign a response without replacing its request or event context.

    Called by the request's owning handler, including for a valid None result.
    Observers and waiters do not assign responses. Notification events raise
    TypeError. This does not clear errors, accept the event or acknowledge work.
    """
    _request_response(event).result = result


def as_event_handler[Result](
    method: Callable[..., Awaitable[Result]],
) -> EventHandlerFunc:
    """Adapt an async function or bound method to a request/response handler.

    Keyword arguments come from ReqRespDTO.request. A successful return is
    assigned to that DTO's result, including None, preserving the request and
    context identity for later plugins. Python validates method arguments.
    Exceptions and cancellation propagate to Apixis without assigning a result.

    The callable's name and documentation are preserved. This adapter chooses
    no event names and registers nothing. Register its result with bus.subscribe
    during startup and unregister during shutdown. Notifications require ordinary
    event handlers and cannot be passed to this request/response adapter.
    """

    @wraps(method)
    async def handler(event: ApixEvent) -> None:
        data = _request_response(event)
        data.result = await method(**data.request)

    return handler


__all__ = [
    "EventDTO",
    "NotificationDTO",
    "ReqRespDTO",
    "as_event_handler",
    "get_request",
    "get_result",
    "set_request",
    "set_result",
]
