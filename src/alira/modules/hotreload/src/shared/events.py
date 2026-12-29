"""Typed in-process module controls and version notifications."""

import asyncio
from dataclasses import dataclass
from typing import Literal

from apixis.core.event.base import handler_chain_token_context

from alira.kernel.comlink import (
    Notification,
    ReqRespDTO,
    Request,
    Response,
    bus,
    get_result,
)
from alira.shared.type import ModuleNotLoadedError

HOTRELOAD_CHANGE = "modules.change"
HOTRELOAD_UPGRADED = "module.upgraded"


@dataclass(slots=True)
class HotreloadRequest(Request):
    """Change registered modules or revisit saved canonical names."""

    action: Literal["unload", "reload"]
    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class HotreloadResult:
    """Report this operation and the remaining recovery records."""

    unloaded: frozenset[str]
    restored: frozenset[str]
    pending: frozenset[str]
    disabled: frozenset[str]
    failed: frozenset[str]


@dataclass(slots=True)
class HotreloadResponse(Response):
    """The control handler only submits work, releasing its captured event chain."""

    completion: asyncio.Task[HotreloadResult]


@dataclass(frozen=True, slots=True)
class ModuleUpgraded(Notification):
    """A previously unloaded module started successfully at a higher version."""

    name: str
    previous_version: str
    version: str


async def _change(request: HotreloadRequest) -> HotreloadResult:
    chain = handler_chain_token_context.get()
    if chain is not None and not chain.closed:
        raise RuntimeError("Run module control outside an active event handler chain")
    event = await bus.post_and_wait(
        event_name=HOTRELOAD_CHANGE, context=ReqRespDTO(request),
    )
    response: HotreloadResponse | None = get_result(event)
    if response is None:
        raise ModuleNotLoadedError("hotreload")
    return await asyncio.shield(response.completion)


async def unload_modules(*names: str) -> HotreloadResult:
    """Disable named modules, remembering running dependents for recovery.

    Call from an independent task outside lifecycle hooks and affected handlers.
    Cancelling the wait does not cancel an admitted operation.
    """
    return await _change(HotreloadRequest("unload", names))


async def reload_modules(*names: str) -> HotreloadResult:
    """Reload named modules and recover eligible dependents using saved arguments.

    Call from an independent task outside lifecycle hooks and affected handlers.
    Check failed for isolated startup failures and pending for deferred modules.
    Cancelling the wait does not cancel an admitted operation.
    """
    return await _change(HotreloadRequest("reload", names))


__all__ = [
    "HOTRELOAD_CHANGE",
    "HOTRELOAD_UPGRADED",
    "HotreloadRequest",
    "HotreloadResponse",
    "HotreloadResult",
    "ModuleUpgraded",
    "reload_modules",
    "unload_modules",
]
