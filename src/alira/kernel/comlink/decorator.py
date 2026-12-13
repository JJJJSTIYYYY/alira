"""Decorator-based extension points for asynchronous module callables.

Event ownership follows the source file that applies the decorator, matched
against source locations recorded by runtime module discovery.
"""

import asyncio
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from inspect import iscoroutinefunction
from pathlib import Path
from typing import Any, Literal

from apixis import ApixEvent, EventType

from alira.kernel.comlink.bus import bus
from alira.kernel.comlink.event import ReqRespDTO, check_event
from alira.kernel.module import module_manager
from alira.shared import logger

type ComlinkPoint = Literal["entry", "exit"]


@dataclass(slots=True)
class ComlinkData:
    """Mutable extension response stored in ReqRespDTO.result.

    Handlers replace ``args`` or ``kwargs`` at the entry point and ``returns``
    at the exit point. ReqRespDTO.request initially describes the point, args,
    kwargs and (at exit) returns; plugins may modify or replace it. This response
    controls invocation and the final return value. Its kwargs mapping is
    independent of the request's kwargs; nested business values are shared.

    Additionally, handlers can set ``refuse`` to ``True`` at the entry
    point to skip the decorated function and return ``returns`` instead.
    """

    point: ComlinkPoint
    args: tuple[Any, ...] = ()
    kwargs: dict[str, Any] = field(default_factory=dict)
    returns: Any = None
    refuse: bool = False


def _completed_data(
    event: ApixEvent | None,
    point: ComlinkPoint,
    fallback: ComlinkData,
) -> ComlinkData:
    """Return the processed payload, logging cancelled or failed events."""
    try:
        event = check_event(
            event,
            error_message=f"Comlink {point} extension point failed",
            cancelled_message=f"Comlink {point} extension point was cancelled or the event core closed",
        )
    except asyncio.CancelledError as error:
        logger.exception(RuntimeError(str(error)))
        return fallback
    except RuntimeError as error:
        logger.warning(error)
    else:
        logger.debug(f"Comlink {point} extension point completed by: {event.seen}")
    if not isinstance(event.context, ReqRespDTO):
        raise TypeError(f"Comlink {point} returned unexpected type: {type(event.context)}")
    return event.context.result


def method_comlink(
    extension_point: Literal["entry", "exit", "both"],
    extension_name: str | None = None,
    time_out: float | None = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Run extension events before and after an asynchronous function.

    Args:
        extension_point: Which sides of the call publish an event. ``"entry"``
            posts the entry event with the call arguments before invocation;
            ``"exit"`` posts the exit event with the return value afterwards;
            ``"both"`` does both.
        extension_name: Base name of the extension events within the module.
            The decorator posts ``<module>.<extension_name>.entry`` and
            ``<module>.<extension_name>.exit``; ``None`` uses the decorated
            function's ``__name__`` as the base name.
        time_out: Apixis deadline for each extension event, in seconds; None
            waits indefinitely. Timeout or cancellation does not retract an
            admitted event or cancel its handlers.

    Returns:
        A decorator wrapping the async function. Events carry ReqRespDTO:
        request initially describes the call and is mutable by plugins. result
        contains ComlinkData for adjusting arguments, refusal or the return value.
        Replacing request fields does not replace this execution response.

    Raises:
        ValueError: If ``extension_point`` is unsupported.
        TypeError: If the decorated object is not an async function.
        ModuleLoadError: On invocation, the decorator's source is not owned by a
            registered module. Discovery must complete before calling the function.

    Notes:
        The first invocation binds event names to the module owning the source
        file that applies this decorator, using runtime-registered repository
        locations. Ownership follows the ``@method_comlink`` line, not the
        decorated function's definition, so decorating a function imported from
        another repository binds the decorating module. Nested repositories use
        the innermost owner; later callers do not change ownership. No fixed
        source directory or Python package prefix is required. Binding is
        deferred so functions may be decorated in main.py before their module
        instance is registered and invoked during startup or shutdown.
        This decorator publishes events and registers no handlers. Handler names
        and their automatic module prefixes are managed by bus.subscribe.
    """
    if extension_point not in ("entry", "exit", "both"):
        raise ValueError(
            f"Invalid extension_point '{extension_point}'; "
            "must be 'entry', 'exit' or 'both'."
        )
    dispatch_entry = extension_point in ("entry", "both")
    dispatch_exit = extension_point in ("exit", "both")

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        if not iscoroutinefunction(func):
            raise TypeError(
                f"method_comlink can only decorate async functions, got {func!r}."
            )

        source = Path(sys._getframe(1).f_code.co_filename).resolve()
        events: tuple[str, str] | None = None

        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            nonlocal events
            if events is None:
                module_name = module_manager.module_name_for_path(source)
                event_name = f"{module_name}.{extension_name or func.__name__}"
                events = f"{event_name}.entry", f"{event_name}.exit"
            entry_event, exit_event = events
            if dispatch_entry:
                response = ComlinkData("entry", args, dict(kwargs))
                payload = ReqRespDTO(
                    request={"point": "entry", "args": args, "kwargs": kwargs},
                    result=response,
                )
                data = _completed_data(
                    await bus._post_and_wait(
                        event_type=EventType.WORKFLOW,
                        event_name=entry_event,
                        context=payload,
                        time_out=time_out,
                    ),
                    "entry",
                    response,
                )
                if not isinstance(data, ComlinkData):
                    raise TypeError(
                        f"Comlink {entry_event} returned unexpected type: {type(data)}"
                    )
                if data.refuse:
                    return data.returns
                args, kwargs = data.args, data.kwargs

            returns = await func(*args, **kwargs)

            if dispatch_exit:
                response = ComlinkData("exit", returns=returns)
                payload = ReqRespDTO(
                    request={
                        "point": "exit", "args": args, "kwargs": kwargs,
                        "returns": returns,
                    },
                    result=response,
                )
                data = _completed_data(
                    await bus._post_and_wait(
                        event_type=EventType.WORKFLOW,
                        event_name=exit_event,
                        context=payload,
                        time_out=time_out,
                    ),
                    "exit",
                    response,
                )
                if not isinstance(data, ComlinkData):
                    raise TypeError(
                        f"Comlink {exit_event} returned unexpected type: {type(data)}"
                    )
                returns = data.returns

            return returns

        return wrapper

    return decorator


__all__ = ["ComlinkData", "method_comlink"]
