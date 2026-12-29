"""Manage recovery intent separately from kernel registrations."""

import asyncio
from contextvars import Context

from packaging.version import Version

from alira.kernel.comlink import (
    ApixEvent,
    NotificationDTO,
    bus,
    get_request,
    set_result,
)
from alira.kernel.module import (
    ModuleLoadError,
    ModuleManager,
    ModuleMetadata,
    UnloadedModule,
)

from .shared.events import (
    HOTRELOAD_CHANGE,
    HOTRELOAD_UPGRADED,
    HotreloadRequest,
    HotreloadResponse,
    HotreloadResult,
    ModuleUpgraded,
)


@bus.subscriber
class HotreloadHost:
    """Remember unloaded declarations until recovery or control service shutdown."""

    def __init__(self, manager: ModuleManager):
        self._manager = manager
        self._saved: dict[str, UnloadedModule] = {}
        self._disabled: set[str] = set()
        self._tasks: set[asyncio.Task[HotreloadResult]] = set()

    @bus.handles(HOTRELOAD_CHANGE, module="hotreload", background=False)
    async def submit(self, event: ApixEvent) -> None:
        """Release the foreground chain before waiting for any lifecycle hooks."""
        request: HotreloadRequest = get_request(event)
        if request.action not in ("unload", "reload") or not request.names:
            raise ValueError("Specify an unload or reload action and at least one module")
        task = asyncio.create_task(
            self._change(request.action == "reload", request.names),
            name="hotreload:change", context=Context(),
        )
        self._tasks.add(task)
        task.add_done_callback(self._finish)
        set_result(event, HotreloadResponse(task))

    def _finish(self, task: asyncio.Task[HotreloadResult]) -> None:
        self._tasks.discard(task)
        if not task.cancelled():
            task.exception()  # The request's observer may have cancelled its wait.

    async def stop(self) -> None:
        """The manager owns its operation lock during shutdown, so drop queued work."""
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    async def _change(self, reload: bool, names: tuple[str, ...]) -> HotreloadResult:
        manager = self._manager
        upgrades: list[ModuleUpgraded] = []
        async with manager.transaction():
            # A successful direct start supersedes our snapshot. Discovery alone
            # neither starts an instance nor changes the user's recovery intent.
            for name in self._saved.keys() & manager.loaded:
                del self._saved[name]
                self._disabled.discard(name)

            # A dependent may already have been removed by an earlier cascade.
            requested = self._saved.keys() & names
            live = tuple(name for name in names if name not in requested)
            targets: tuple[str, ...] = ()
            affected: set[str] = set()
            if live:
                plan = manager.preview_unload(*live)
                targets = plan.targets
                affected = set(targets) | plan.dependents
                if "hotreload" in affected:
                    raise ModuleLoadError("A control request cannot unload hotreload")
                requested.update(targets)

            ready: set[str] = set()
            closure: dict[str, ModuleMetadata] = {}
            if reload:
                # Validate new declarations before closing any live instance.
                disabled = self._disabled - requested
                candidates = (self._saved.keys() | affected) - disabled
                closure = manager.select(
                    *sorted(candidates), refresh=candidates, exclude=disabled,
                )
                ready = candidates.intersection(closure)
            else:
                disabled = self._disabled | requested

            # Retire any intervening unstarted registrations for these names.
            # Their empty arguments must not replace a successful startup's record.
            rediscovered = self._saved.keys() & (requested | ready)
            rediscovered.intersection_update(manager.modules.keys() | manager.unavailable)
            removed = (
                await manager.unload(*targets, *rediscovered)
                if targets or rediscovered else {}
            )
            for name, snapshot in removed.items():
                self._saved.setdefault(name, snapshot)
            self._disabled = disabled
            restored: set[str] = set()
            if ready:
                await self._restore(ready, closure)
                restored = ready & manager.loaded
                for name in closure:
                    if name not in restored:
                        continue
                    old = self._saved.pop(name)
                    version = manager.modules[name].version
                    if old.was_loaded and Version(version) > Version(old.version):
                        upgrades.append(ModuleUpgraded(name, old.version, version))

            result = HotreloadResult(
                unloaded=frozenset(removed), restored=frozenset(restored),
                pending=frozenset(self._saved.keys() - self._disabled),
                disabled=frozenset(self._disabled), failed=frozenset(ready - restored),
            )

        for upgrade in upgrades:
            await bus.post_event(event_name=HOTRELOAD_UPGRADED, context=NotificationDTO(upgrade))
        return result

    async def _restore(self, ready: set[str], closure: dict[str, ModuleMetadata]) -> None:
        """Use ordinary deployment and startup, retaining failed requests for retry."""
        manager = self._manager
        deployed = manager.list()
        # run() synchronizes stale dependency declarations at the same version.
        # Only a new module or a version change requires explicit deployment.
        changed = [name for name, spec in closure.items() if deployed.get(name) != spec.version]
        if changed:
            await manager.add(*changed, background=True)

        registered = manager.modules.keys() | manager.unavailable
        try:
            await manager.run(
                *sorted(ready), protect_running=True, preflight=closure,
                module_args={name: self._saved[name].args for name in ready},
                module_kwargs={name: self._saved[name].kwargs for name in ready},
            )
        finally:
            # A failed startup leaves its instance registered. Retire only this
            # attempt's unstarted entries so a repaired source can be discovered.
            incomplete = (manager.modules.keys() | manager.unavailable) - registered - manager.loaded
            if incomplete:
                await manager.unload(*incomplete)
