"""Plugin communication API: Apixis public exports and the kernel service."""

from apixis import *
from apixis import __all__ as _apixis_exports

from alira.kernel.comlink.bus import ComlinkBus, bus
from alira.kernel.comlink.decorator import ComlinkData, method_comlink
from alira.kernel.comlink.event import as_event_handler, get_event_result

__all__ = [
    "ComlinkBus",
    "ComlinkData",
    "as_event_handler",
    "bus",
    "get_event_result",
    "method_comlink",
]
__all__.extend(_apixis_exports)
