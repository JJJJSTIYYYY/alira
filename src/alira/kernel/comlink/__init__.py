"""Module-aware bus APIs alongside unchanged Apixis public exports.

Use bus.handles/subscriber/handle/unhandle/aunhandle for object subscriptions
with Alira event prefixes and automatic groups. Direct Apixis exports retain
their original signatures and fully qualified naming rules.
"""

from apixis import *
from apixis import __all__ as _apixis_exports

from alira.kernel.comlink.bus import ComlinkBus, bus
from alira.kernel.comlink.decorator import ComlinkData, method_comlink
from alira.kernel.comlink.event import (
    EventDTO,
    Notification,
    NotificationDTO,
    ReqRespDTO,
    Request,
    Response,
    check_event,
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
    "Request",
    "Response",
    "Notification",
    "bus",
    "check_event",
    "get_request",
    "get_result",
    "method_comlink",
    "set_request",
    "set_result",
]
__all__.extend(_apixis_exports)
