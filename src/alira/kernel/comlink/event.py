"""Common payloads and accessors for Alira request/response and notifications."""

import asyncio
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

from apixis import ApixEvent


@dataclass(slots=True)
class Request:
    """Base for mutable, module-owned request dataclasses shared with handlers."""


@dataclass(slots=True)
class Response:
    """Base for module-owned response dataclasses assigned by request handlers."""


@dataclass(frozen=True, slots=True)
class Notification:
    """Base for read-only module notifications copied by the bus on publication."""


@dataclass(slots=True)
class ReqRespDTO[RequestT, ResponseT]:
    """Keep a request payload and its response in the same event.

    request holds the published module Request or extension arguments.
    Handlers and plugins may edit it and its nested values in place, or replace the payload with
    set_request. Values are shared, not copied or frozen: later handlers read
    the current payload, and in-place edits are visible through existing
    references. Assigning result does not replace request.

    result defaults to None, which is also a valid response. Foreground event
    completion and errors determine processing status, not result truthiness.
    """

    request: RequestT
    result: ResponseT | None = None


@dataclass(frozen=True, slots=True)
class NotificationDTO[DataT]:
    """Read-only notification payload without a request/response channel.

    data may hold any deepcopy-compatible business type, including None. The
    bus deep-copies the DTO and nested data when its publication method is
    called, isolating the publisher and separate publications. Handlers and
    waiters share the event's snapshot and must treat it as read-only.
    """

    data: DataT | None = None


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


def get_request(event: ApixEvent) -> Any:
    """Return a request payload without copying or checking processing errors.

    Handlers and plugins can inspect or modify the current payload, including
    nested values, before or after other handlers run. It remains accessible
    when processing fails. Notification events raise TypeError.
    """
    return _request_response(event).request


def set_request(event: ApixEvent, request: Any) -> None:
    """Replace a request payload while preserving its result and DTO identity.

    Handlers and plugins may replace the payload. Subsequent request reads use
    this payload; references to the previous payload remain unchanged. This
    does not copy values, restart processing, or replay earlier handlers.
    Notification events raise TypeError.
    """
    _request_response(event).request = request


def check_event(
    event: ApixEvent | None,
    *,
    error_message: str = "Event handler execution failed",
    cancelled_message: str = "Event processing was cancelled or the event core closed",
) -> ApixEvent:
    """Return the same event after checking cancellation and foreground errors.

    Call after post_and_wait or a processed waiter. This does not wait, read the
    response, modify the event or check whether any handler ran. It accepts both
    request/response and notification events. accepted is a dispatch signal and
    does not determine success.

    Args:
        event: Completed event, or None when no event was returned after cancellation.
        error_message: Text for a foreground execution error. Event diagnostics
            are appended; the recorded errors remain unchanged.
        cancelled_message: Text for cancellation or a missing cancelled event.
            Diagnostics are appended when an event is available.

    Raises:
        asyncio.CancelledError: The event is marked cancelled, or post_and_wait
            returned None for cancelled work or core closure.
        RuntimeError: Foreground processing failed. Diagnostics include the
            event name, seen handlers, complete error_stack and cancelled flag.

    TimeoutError from publication or waiting propagates before this is called.
    """
    if event is None:
        raise asyncio.CancelledError(cancelled_message)
    if event.cancelled or event.has_error:
        details = (
            f"{event.event_name}: seen={event.seen}, "
            f"error_stack={event.error_stack}, cancelled={event.cancelled}"
        )
        if event.cancelled:
            raise asyncio.CancelledError(f"{cancelled_message}: {details}")
        raise RuntimeError(f"{error_message}: {details}")
    return event


def get_result(event: ApixEvent | None) -> Any:
    """Read a completed response, propagating cancellation and handler failures.

    Returns the stored result unchanged, including empty values and None.
    Call after post_and_wait or a processed waiter; this does not wait itself.
    Execution status is checked by check_event, independently of response data.

    Raises:
        asyncio.CancelledError: The event or admitted work was cancelled.
        RuntimeError: Foreground processing failed; event diagnostics are retained.
        TypeError: The event does not carry ReqRespDTO.
    """
    return _request_response(check_event(event)).result


def set_result(event: ApixEvent, result: Any) -> None:
    """Assign a response without replacing its request or event context.

    Called by the request's owning handler, including for a valid None result.
    Observers and waiters do not assign responses. Notification events raise
    TypeError. This does not clear errors, accept the event or acknowledge work.
    """
    _request_response(event).result = result


__all__ = [
    "EventDTO",
    "NotificationDTO",
    "ReqRespDTO",
    "Request",
    "Response",
    "Notification",
    "check_event",
    "get_request",
    "get_result",
    "set_request",
    "set_result",
]
