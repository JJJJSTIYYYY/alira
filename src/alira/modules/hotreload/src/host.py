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
        task = asyncio.create_task(
            self._execute(request), name=f"hotreload:{request.action}", context=Context(),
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

    def _result(
        self, *, unloaded: frozenset[str] = frozenset(), restored: frozenset[str] = frozenset(),
        started: frozenset[str] = frozenset(), failed: frozenset[str] = frozenset(),
    ) -> HotreloadResult:
        """Snapshot the recovery records and runtime under the same transaction."""
        return HotreloadResult(
            unloaded=unloaded, restored=restored, started=started, failed=failed,
            pending=frozenset(self._saved.keys() - self._disabled),
            disabled=frozenset(self._disabled), loaded=self._manager.loaded,
        )

    async def _execute(self, request: HotreloadRequest) -> HotreloadResult:
        manager = self._manager
        upgrades: list[ModuleUpgraded] = []
        async with manager.transaction():
            # Only a successful direct start supersedes a saved registration.
            for name in self._saved.keys() & manager.loaded:
                del self._saved[name]
                self._disabled.discard(name)
            if request.action == "status":
                return self._result()
            reload = request.action == "reload"
            names = request.names
            registered = manager.modules.keys() | manager.unavailable
            if reload:
                requested = set(manager.resolve_names(*names).values())
                targets = requested & registered
            else:
                # Unload needs only snapshots and the registry, even after
                # source removal. The kernel resolves live aliases below.
                requested = self._saved.keys() & names
                targets = set(names) - requested
            dependents: frozenset[str] = frozenset()
            if targets:
                plan = manager.preview_unload(*targets)
                targets = set(plan.targets)
                dependents = plan.dependents
                if "hotreload" in targets or "hotreload" in dependents:
                    raise ModuleLoadError("A control request cannot unload hotreload")
                requested.update(targets)

            ready: set[str] = set()
            failed: set[str] = set()
            closure: dict[str, ModuleMetadata] = {}
            if reload:
                disabled = self._disabled - requested
                candidates = (self._saved.keys() | requested | dependents) - disabled
                closure = manager.select(
                    *sorted(candidates), refresh=candidates, exclude=disabled,
                )
                ready = candidates.intersection(closure)
                # A blocked first start has no recovery record to retry.
                failed = requested - ready - registered - self._saved.keys()
                if ready:
                    await self._prepare(closure, registered - ready)
            else:
                disabled = self._disabled | requested

            # Retire any intervening unstarted registrations for these names.
            # Their empty arguments must not replace a successful startup's record.
            targets.update(self._saved.keys() & (requested | ready) & registered)
            removed = await manager.unload(*targets) if targets else {}
            for name, snapshot in removed.items():
                self._saved.setdefault(name, snapshot)
            self._disabled = disabled
            restored: set[str] = set()
            started: frozenset[str] = frozenset()
            if ready:
                before = manager.loaded
                await self._restore(ready, closure)
                activated = manager.loaded - before
                restored = self._saved.keys() & activated
                started = activated - restored
                failed.update(ready - activated)
                for name in closure:
                    if name not in restored:
                        continue
                    old = self._saved.pop(name)
                    version = manager.modules[name].version
                    if old.was_loaded and Version(version) > Version(old.version):
                        upgrades.append(ModuleUpgraded(name, old.version, version))

            result = self._result(
                unloaded=frozenset(removed), restored=frozenset(restored),
                failed=frozenset(failed), started=started,
            )

        for upgrade in upgrades:
            await bus.post_event(event_name=HOTRELOAD_UPGRADED, context=NotificationDTO(upgrade))
        return result

    async def _prepare(self, closure: dict[str, ModuleMetadata], retained: set[str]) -> None:
        """Check deployment before shutdown, leaving package installation to run()."""
        manager = self._manager
        deployed = manager.list()
        # The retained declaration describes the running instance. Its version
        # cannot authorize accepting a different version from disk.
        changed = [
            name for name, spec in closure.items()
            if name not in deployed or (name not in retained and deployed[name] != spec.version)
        ]
        if changed:
            await manager.add(*changed, no_sync=True)
        else:
            await manager.lock()

    async def _restore(self, ready: set[str], closure: dict[str, ModuleMetadata]) -> None:
        """Start selected modules, replaying arguments only from real snapshots."""
        manager = self._manager
        saved = ready & self._saved.keys()
        registered = manager.modules.keys() | manager.unavailable
        try:
            await manager.run(
                *sorted(ready), protect_running=True, preflight=closure,
                module_args={name: self._saved[name].args for name in saved},
                module_kwargs={name: self._saved[name].kwargs for name in saved},
            )
        finally:
            # A failed startup leaves its instance registered. Retire only this
            # attempt's unstarted entries so a repaired source can be discovered.
            incomplete = (manager.modules.keys() | manager.unavailable) - registered - manager.loaded
            if incomplete:
                await manager.unload(*incomplete)
