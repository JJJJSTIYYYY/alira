"""Module discovery, runtime state and dependency-ordered lifecycle execution."""

import asyncio
import importlib
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from graphlib import TopologicalSorter
from pathlib import Path
from types import ModuleType
from typing import cast

from alira.kernel.module.base_module import BaseModule
from alira.kernel.module.dependencies.types import (
    DependencyError,
    ModuleLoadError,
    sync_hint,
)
from alira.kernel.module.discovery.catalog import ModuleCatalog, validate_aliases
from alira.kernel.module.discovery.resolution import (
    parse_module_requirement,
    resolve_module_graph,
)
from alira.kernel.module.metadata import (
    ModuleMetadata,
    ModuleSpec,
    module_metadata_manager,
)
from alira.kernel.module.runtime.imports import (
    ModuleFinder,
    discard_failed_bytecode,
    discard_imports,
    module_imports,
)
from alira.shared.logger import logger


@dataclass(kw_only=True)
class UnloadedModule(ModuleMetadata):
    """Detached declaration and last successful startup arguments.

    directory is None for manual registrations. was_loaded stays true across
    interrupted shutdown retries until the registration is actually removed.
    """

    directory: Path | None
    args: tuple[str, ...]
    kwargs: dict[str, str | bool]
    was_loaded: bool


@dataclass
class _LoadPlan:
    """Display one compact dependency expression; never drive scheduling."""

    parts: tuple[str, ...]
    modules: tuple[str, ...]

    def render(self, loaded: set[str], failed: set[str]) -> str:
        """Format module outcomes while preserving branch grouping and references."""
        labels = {
            name: name
            if name in loaded
            else (
                f"\033[31m{name}[x]\033[0m"
                if name in failed
                else f"\033[90m{name}\033[0m"
            )
            for name in self.modules
        }
        expression = "".join(labels.get(part, part) for part in self.parts)
        result = "success" if all(name in loaded for name in self.modules) else "failed"
        return f"modules load {result}: {expression}"


def _load_plans(graph: dict[str, set[str]]) -> list[_LoadPlan]:
    """Build compact expressions iteratively without enumerating dependency paths.

    Each shared non-leaf prerequisite gets its own expression; consumers reference
    its name instead of expanding it again. Other prerequisites are grouped at
    joins. Every non-leaf is expanded once and every edge produces at most one
    reference, bounding display storage by O(V + E), including nested diamonds.
    """
    consumers = dict.fromkeys(graph, 0)
    for dependencies in graph.values():
        for name in dependencies:
            consumers[name] += 1
    shared = {name for name in graph if consumers[name] > 1 and graph[name]}
    roots = [name for name in graph if not consumers[name] or name in shared]
    plans = []
    for root in roots:
        parts = []
        pending = [(root, True)]
        while pending:
            name, expand = pending.pop()
            if not expand or not graph[name] or (name != root and name in shared):
                parts.append(name)
                continue
            dependencies = sorted(graph[name])
            pending.append((name, False))
            pending.append((" -> ", False))
            if len(dependencies) > 1:
                pending.append((")", False))
            for index in range(len(dependencies) - 1, -1, -1):
                pending.append((dependencies[index], True))
                if index:
                    pending.append((", ", False))
            if len(dependencies) > 1:
                pending.append(("(", False))
        plans.append(
            _LoadPlan(tuple(parts), tuple(part for part in parts if part in graph))
        )
    return plans


class ModuleRuntime:
    """Own discovered instances and their startup and shutdown state.

    Attributes:
        directory: Root used for runtime manifest and entry lookup.
        package: Python import prefix corresponding to the source root.
        modules: Registered names mapped to initialized BaseModule objects.
        unavailable: Discovered entries without a lifecycle class.
        loaded: Names whose startup succeeded and are not yet closed.

    ModuleManager serializes operations and prepares Python dependencies. Discovery
    validates module declarations before imports; start consumes the validated graph.
    Construction performs no discovery, imports or lifecycle hooks.
    """

    def __init__(
        self, directory: Path, package: str, *,
        acquire_packages: Callable[[Collection[ModuleMetadata]], None],
    ):
        """Initialize discovery and lifecycle state without touching module sources.

        Args:
            directory: Module source root, not scanned by construction.
            package: Python import prefix used for <package>.<name>.main.
            acquire_packages: Acquire package references for an entire validated batch.
        """
        self.directory = directory
        self.package = package
        self._acquire_packages = acquire_packages
        self.declarations: dict[str, ModuleMetadata] = {}
        self.aliases: dict[str, str] = {}
        self._finder: ModuleFinder | None = None
        self.modules: dict[str, BaseModule] = {}
        self.unavailable: set[str] = set()
        self.discovered = False
        self.loaded: set[str] = set()
        self._started = False
        self._closed = False
        # Insertion order is the actual startup order, including a closed
        # suffix retained until a targeted unload commits or is retried.
        self._starts: dict[str, tuple[tuple[str, ...], dict[str, str | bool]]] = {}

    def register(self, module: BaseModule) -> None:
        """Register an initialized instance without invoking its lifecycle.

        Raises:
            ModuleLoadError: The object is invalid or another instance owns its name.

        Registering the same object is a no-op.
        """
        if not isinstance(module, BaseModule) or not hasattr(module, "version"):
            raise ModuleLoadError("Module declarations must be initialized BaseModule instances")
        if self.modules.get(module.name) is module:
            return
        if module.name in self.declarations or module.name in self.aliases:
            raise ModuleLoadError(f"Duplicate module name: {module.name}")
        if module.alias:
            try:
                validate_aliases({module.name: module}, self.declarations.keys() | {module.name})
            except DependencyError as exc:
                raise ModuleLoadError(str(exc)) from exc
            for alias in module.alias:
                if alias in self.aliases:
                    raise ModuleLoadError(f"Duplicate module alias: {alias}")
        self._acquire_packages((module,))
        self.declarations[module.name] = module
        self.modules[module.name] = module
        self.aliases.update((alias, module.name) for alias in module.alias)

    def discover(
        self, locations: Mapping[str, Path], names: Collection[str] | None = None,
        *, incremental: bool = False, preflight: Mapping[str, ModuleMetadata] | None = None,
    ) -> Mapping[str, BaseModule]:
        """Validate and publish one discovery batch including unavailable entries.

        None selects all sources. Incremental discovery retains earlier registrations
        and reads new declarations from disk. A preflight must match the entire
        closure before its unregistered sources are reimported. Failure rolls
        back staged metadata and new imports. Entry code must defer external
        side effects until startup.
        """
        if self.discovered and not incremental and preflight is None:
            return self.modules
        catalog = ModuleCatalog(self.directory, locations)
        with module_metadata_manager.discovery():
            try:
                selected = locations.keys() if names is None else catalog.resolve_names(
                    names, registered=self.declarations, use_cache=False,
                ).values()
                unknown = set(selected) - locations.keys() - self.declarations.keys()
                if unknown:
                    name = min(unknown)
                    raise ModuleLoadError(f"Unknown module: {name}", module=name)
                # A decorator may have cached an unregistered module's old manifest.
                # Only registered declarations are authoritative across an update.
                cached = not incremental and preflight is None
                closure = catalog.select(
                    selected, registered=self.declarations, use_cache=cached,
                )
                if preflight is not None and closure != preflight:
                    raise ModuleLoadError("Module selection changed after preflight")
            except ModuleLoadError:
                raise
            except DependencyError as exc:
                raise ModuleLoadError(str(exc)) from exc
            specs = {
                name: cast(ModuleSpec, spec) for name, spec in closure.items()
                if name not in self.declarations
            }
            if specs:
                if not cached:
                    module_metadata_manager._stage(specs.values())
                self._import_batch(locations, specs, refresh=preflight is not None)
        self.discovered = True
        return self.modules

    def _import_batch(
        self, locations: Mapping[str, Path], specs: Mapping[str, ModuleSpec], *, refresh: bool,
    ) -> None:
        """Stage entry imports and package ownership before publishing the batch."""
        finder = ModuleFinder(self.package, locations)
        previous = module_imports(self.package, specs)
        finder.install()
        instances = {}
        try:
            if refresh and previous:
                # An independent import between unload and recovery can pin old
                # code even when its declaration has already been refreshed.
                discard_imports(previous)
                previous.clear()
            importlib.invalidate_caches()
            for name, spec in specs.items():
                entry = importlib.import_module(f"{self.package}.{name}.main")
                module_type = self.module_class(entry)
                if module_type is not None:
                    instances[name] = module_type(**{
                        item.name: getattr(spec, item.name) for item in fields(ModuleMetadata)
                    })
            self._acquire_packages(specs.values())
        except BaseException as exc:
            finder.uninstall()
            discard_failed_bytecode(exc, self.package, specs)
            discard_imports(module_imports(self.package, specs) - previous)
            raise
        if self._finder is not None:
            self._finder.uninstall()
        self._finder = finder
        self.declarations.update(specs)
        self.modules.update(instances)
        self.unavailable.update(specs.keys() - instances.keys())
        self.aliases.update(
            (alias, name) for name, spec in specs.items() for alias in spec.alias
        )

    @staticmethod
    def module_class(entry: ModuleType) -> type[BaseModule] | None:
        """Find the lifecycle class defined here, ignoring imports and aliases."""
        classes = {
            value for value in vars(entry).values()
            if isinstance(value, type) and value.__module__ == entry.__name__
            and issubclass(value, BaseModule)
        }
        if len(classes) > 1:
            raise ModuleLoadError(f"{entry.__file__} must define exactly one BaseModule subclass")
        return next(iter(classes), None)

    def graph(self, names: Collection[str]) -> dict[str, set[str]]:
        """Validate and return the prerequisite closure of registered names.

        Args:
            names: Initial registered names; empty input selects nothing.

        Returns:
            Dict mapping each selected or prerequisite name to a set of prerequisites.

        Raises:
            ModuleLoadError: A name/prerequisite is unknown or the closure is cyclic.

        Notes:
            Unselected modules outside the closure are not validated. No lifecycle
            hooks, dependency resolution or package installation are performed.
        """
        aliases = self.aliases
        names = tuple(dict.fromkeys(aliases.get(name, name) for name in names))

        def get_module(name):
            if name not in self.modules:
                raise ModuleLoadError(f"Unknown module: {name}")
            return self.modules[name]

        try:
            return resolve_module_graph(names, get_module)
        except ModuleLoadError:
            raise
        except DependencyError as exc:
            raise ModuleLoadError(str(exc)) from exc

    @property
    def active(self) -> bool:
        """Whether module startup or running resources still need their shutdown hook."""
        return bool(self._starts)

    async def start(
        self,
        graph: dict[str, set[str]],
        module_args: Mapping[str, Sequence[str]],
        module_kwargs: Mapping[str, Mapping[str, str | bool]],
        *,
        protect_running: bool = False,
    ) -> None:
        """Start one verified graph with dependency-aware concurrency.

        Args:
            graph: Acyclic mapping of registered names to known prerequisites.
            module_args: Manager-normalized positional arguments; omitted modules
                receive no arguments. The instance receives arguments directly.
            module_kwargs: Manager-normalized keyword arguments; omitted modules
                receive no keyword arguments.
            protect_running: Permit incremental loads and skip startup for names
                already loaded. Defaults to one startup call.

        Raises:
            RuntimeError: Loading after stop, or repeating a load without protection.
            asyncio.CancelledError: The operation was cancelled; cleanup is attempted.

        Notes:
            Startup receives module arguments and finishes before dependents start.
            Returned strings print in graph order after all dependency plans; None
            produces no output.
            A failed startup skips its dependents without cancelling other branches.
            Startup exceptions are logged immediately and contained in this runtime;
            they do not terminate the application or stop successful prerequisites.
            Compact dependency expressions and their results are printed after tasks
            finish. Shared subgraphs are expanded once and referenced by name.
            These display plans do not control the topological scheduler.
            Failed or cancelled startups immediately close their partial resources.
            Successful modules remain running until targeted unload or global stop.
        """
        if self._started and not protect_running:
            raise RuntimeError("Modules can only be loaded once per application run")
        if self._closed:
            raise RuntimeError("Modules cannot be loaded after application stop")
        self._started = True
        plans = _load_plans(graph)
        failed: set[str] = set()
        messages: dict[str, str] = {}

        sorter = TopologicalSorter({name: graph[name] for name in sorted(graph)})
        sorter.prepare()
        try:
            async with asyncio.TaskGroup() as group:
                tasks = {}
                while sorter.is_active():
                    for name in sorter.get_ready():
                        if protect_running and name in self.loaded:
                            sorter.done(name)
                            continue
                        if not graph[name] <= self.loaded:
                            sorter.done(name)
                            continue
                        task = group.create_task(
                            self._start_one(
                                name,
                                failed,
                                module_args.get(name, ()),
                                module_kwargs.get(name, {}),
                                messages,
                            ),
                            name=f"module:{name}",
                        )
                        tasks[task] = name
                    if not tasks:
                        continue
                    done, _ = await asyncio.wait(
                        tasks, return_when=asyncio.FIRST_COMPLETED
                    )
                    for task in done:
                        task.result()
                        sorter.done(tasks.pop(task))
        finally:
            if plans:
                print("\n".join(plan.render(self.loaded, failed) for plan in plans))
            for name in graph:
                if name in messages:
                    print(messages[name])

    async def _start_one(
        self,
        name: str,
        failed: set[str],
        args: Sequence[str],
        kwargs: Mapping[str, str | bool],
        messages: dict[str, str],
    ) -> None:
        """Own one startup's state, error reporting and partial-resource cleanup.

        Import errors receive a repair hint. Ordinary errors are logged immediately
        and added to the load's reporting set; cancellation propagates after cleanup.
        Successful modules remain in startup order until application shutdown.
        """
        self._starts.pop(name, None)
        self._starts[name] = tuple(args), dict(kwargs)
        try:
            try:
                message = await self.modules[name].startup(*args, **kwargs)
                if message is not None:
                    if not isinstance(message, str):
                        raise TypeError("startup must return str or None")
                    messages[name] = message
            except BaseException as exc:
                discard_failed_bytecode(exc, self.package, (name,))
                if not isinstance(exc, ImportError):
                    raise
                raise ModuleLoadError(
                    f"missing or incompatible startup dependency {exc.name or '(unknown)'}: {exc}",
                    module=name,
                    missing=exc.name,
                    hint=sync_hint(),
                ) from exc
            self.loaded.add(name)
        except Exception:  # noqa: BLE001 - isolate module startup failures at the kernel boundary
            failed.add(name)
            logger.exception(f"[module:{name}] startup failed")
        except asyncio.CancelledError:
            failed.add(name)
            raise
        finally:
            if name not in self.loaded:
                try:
                    await self._shutdown_one(name)
                finally:
                    del self._starts[name]

    async def _shutdown_one(self, name: str, *, strict: bool = False) -> None:
        """Finish the current hook despite caller cancellation. Unload requires success."""

        async def shutdown() -> None:
            try:
                await self.modules[name].shutdown()
            except Exception as exc:
                if strict:
                    raise ModuleLoadError(f"Shutdown failed: {exc}", module=name) from exc
                logger.exception(f"[module:{name}] shutdown failed")
            except asyncio.CancelledError:
                if not strict:
                    self.loaded.discard(name)
                raise
            self.loaded.discard(name)

        cleanup = asyncio.create_task(shutdown(), name=f"module:{name}:shutdown")
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            # Repeated cancellation must not propagate into the cleanup task.
            while not cleanup.done():
                try:
                    await asyncio.shield(cleanup)
                except asyncio.CancelledError:
                    continue
            cleanup.result()
            raise

    def unload_selection(self, names: Sequence[str]) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Select explicit targets and their dependent closure in startup order."""
        if self._closed:
            raise RuntimeError("Modules cannot be unloaded after application stop")
        if not names:
            raise ModuleLoadError("Specify at least one module to unload")
        targets = tuple(dict.fromkeys(self.aliases.get(name, name) for name in names))
        affected = set(targets)
        unknown = affected - self.declarations.keys()
        if unknown:
            raise ModuleLoadError(f"Unknown modules: {', '.join(sorted(unknown))}")
        dependents = []
        for name in self._starts:
            if name not in affected and any(
                parse_module_requirement(value)[0] in affected
                for value in self.declarations[name].required_modules
            ):
                affected.add(name)
                dependents.append(name)
        return targets, tuple(dependents)

    def _snapshot(self, name: str) -> UnloadedModule:
        """Capture just the declaration and arguments, never host or class references."""
        source = self.declarations[name]
        args, kwargs = self._starts.get(name, ((), {}))
        values = {item.name: getattr(source, item.name) for item in fields(ModuleMetadata)}
        for key in ("alias", "required_modules", "requirements"):
            values[key] = list(values[key])
        return UnloadedModule(
            **values,
            directory=source.directory if isinstance(source, ModuleSpec) else None,
            args=args, kwargs=kwargs.copy(), was_loaded=name in self._starts,
        )

    async def unload(self, targets: Collection[str]) -> dict[str, UnloadedModule]:
        """Drain selected hooks before committing any registration or import changes."""
        removed = {name: self._snapshot(name) for name in targets}
        for name in reversed(self._starts):
            if name in removed and name in self.loaded:
                await self._shutdown_one(name, strict=True)

        sources = set()
        for name, snapshot in removed.items():
            self._starts.pop(name, None)
            self.modules.pop(name, None)
            self.unavailable.discard(name)
            for alias in snapshot.alias:
                del self.aliases[alias]
            spec = self.declarations.pop(name)
            if isinstance(spec, ModuleSpec):
                module_metadata_manager._discard(spec)
                sources.add(name)
        if sources:
            discard_imports(module_imports(self.package, sources))
            if self._finder is not None:
                for name in sources:
                    self._finder.locations.pop(f"{self.package}.{name}", None)
                if not self._finder.locations:
                    self._finder.uninstall()
                    self._finder = None
        return removed

    async def stop(self) -> None:
        """Close remaining modules once in reverse startup order.

        Raises:
            asyncio.CancelledError: Application shutdown was interrupted.

        Startup order already respects dependencies, so reversing it closes dependents
        first without rebuilding the graph. Ordinary errors are logged immediately and
        remaining modules are still closed. Repeated stop calls have nothing to do.
        """
        self._closed = True
        while self._starts:
            name, _ = self._starts.popitem()
            if name in self.loaded:
                await self._shutdown_one(name)
