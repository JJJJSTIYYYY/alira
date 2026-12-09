"""Plugin communication API: Apixis public exports and the kernel service."""

from apixis import *
from apixis import __all__ as _apixis_exports

from alira.kernel.comlink.bus import ComlinkBus, bus
from alira.kernel.comlink.decorator import ComlinkData, method_comlink
from alira.kernel.comlink.event import (
    EventDTO,
    NotificationDTO,
    ReqRespDTO,
    as_event_handler,
    get_request,
    get_result,
    set_request,
    set_result,
)

__all__ = [
    "ComlinkBus",
    "ComlinkData",
    "EventDTO",
    "NotificationDTO",
    "ReqRespDTO",
    "as_event_handler",
    "bus",
    "get_request",
    "get_result",
    "method_comlink",
    "set_request",
    "set_result",
]
__all__.extend(_apixis_exports)
