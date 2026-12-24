"""Module discovery, runtime state and dependency-ordered lifecycle execution."""

import asyncio
import importlib
import inspect
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, fields
from graphlib import TopologicalSorter
from pathlib import Path
from types import ModuleType

from alira.kernel.module.base_module import BaseModule
from alira.kernel.module.dependencies.types import (
    DependencyError,
    ModuleLoadError,
    sync_hint,
)
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.discovery.resolution import resolve_module_graph
from alira.kernel.module.metadata import ModuleMetadata
from alira.kernel.module.runtime.imports import ModuleFinder
from alira.shared.logger import logger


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
        entries: Optional module_entry callbacks from discovered main.py files.
        unavailable: Discovered entries without a lifecycle class.
        loaded: Names whose startup and entry succeeded and are not yet closed.

    ModuleManager serializes operations and prepares Python dependencies. Discovery
    validates module declarations before imports; load consumes the validated graph.
    Construction performs no discovery, imports or lifecycle hooks.
    """

    def __init__(self, directory: Path, package: str):
        """Initialize discovery and lifecycle state without touching module sources.

        Args:
            directory: Module source root, not scanned by construction.
            package: Python import prefix used for <package>.<name>.main.
        """
        self.directory = directory
        self.package = package
        self.modules: dict[str, BaseModule] = {}
        self.entries: dict[str, Callable[..., str | None | Awaitable[str | None]]] = {}
        self.unavailable: set[str] = set()
        self.discovered = False
        self.loaded: set[str] = set()
        self._started = False
        self._closed = False
        self._shutdown_order: list[str] = []

    def register(self, module: BaseModule) -> None:
        """Register an initialized instance without invoking its lifecycle.

        Raises:
            ModuleLoadError: The object is invalid or another instance owns its name.

        Registering the same object is a no-op.
        """
        if not isinstance(module, BaseModule) or not hasattr(module, "version"):
            raise ModuleLoadError("Module declarations must be initialized BaseModule instances")
        if module.name in self.modules and self.modules[module.name] is not module:
            raise ModuleLoadError(f"Duplicate module name: {module.name}")
        self.modules[module.name] = module

    def discover(
        self, locations: Mapping[str, Path], names: Collection[str] | None = None,
        *, incremental: bool = False,
    ) -> Mapping[str, BaseModule]:
        """Read the selected manifests before importing any lifecycle classes.

        None selects every source, an empty selection imports nothing. All
        manifests are read before the first import. Decorators resolve their
        ownership independently from module.yaml.
        Entry modules define a single local BaseModule subclass and may define
        module_entry(module, *args, **kwargs), returning text or None, synchronously or
        asynchronously. Discovery stores this function without calling it.
        An entry without a lifecycle class is unavailable. Import or construction
        failure rolls back pending instances and releases the finder so discovery
        can be retried.
        incremental=True permits additional selections after the initial discovery,
        reusing registered instances and accumulating newly unavailable entries.
        """
        if self.discovered and not incremental:
            return self.modules
        catalog = ModuleCatalog(self.directory, locations)
        selected = locations.keys() if names is None else names
        if names is not None:
            try:
                resolved = catalog.resolve_names(names, registered=self.modules)
            except DependencyError as exc:
                raise ModuleLoadError(str(exc)) from exc
            selected = tuple(resolved[name] for name in names)
        unknown = set(selected) - locations.keys() - self.modules.keys()
        if unknown:
            name = min(unknown)
            raise ModuleLoadError(f"Unknown module: {name}", module=name)
        try:
            specs = catalog.select(selected, registered=self.modules)
        except DependencyError as exc:
            raise ModuleLoadError(str(exc)) from exc
        if specs:
            finder = ModuleFinder(self.package, locations)
            finder.install()
            instances = {}
            entries = {}
            unavailable = set()
            try:
                importlib.invalidate_caches()
                for name, spec in specs.items():
                    entry = importlib.import_module(f"{self.package}.{name}.main")
                    module_type = self.module_class(entry)
                    if module_type is None:
                        unavailable.add(name)
                        continue
                    callback = getattr(entry, "module_entry", None)
                    if callback is not None:
                        if not callable(callback):
                            raise ModuleLoadError(
                                "module_entry must be callable", module=name
                            )
                        entries[name] = callback
                    instances[name] = module_type(**{
                        item.name: getattr(spec, item.name) for item in fields(ModuleMetadata)
                    })
            except BaseException:
                finder.uninstall()
                raise
            self.modules.update(instances)
            self.entries.update(entries)
            self.unavailable.update(unavailable)
        self.discovered = True
        return self.modules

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
        aliases = {
            alias: name
            for name, module in self.modules.items()
            for alias in module.alias
        }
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
        return bool(self._shutdown_order)

    async def load(
        self,
        graph: dict[str, set[str]],
        module_args: Mapping[str, Sequence[str]] | None = None,
        module_kwargs: Mapping[str, Mapping[str, str | bool]] | None = None,
        *,
        protect_running: bool = False,
    ) -> None:
        """Start one verified graph with dependency-aware concurrency.

        Args:
            graph: Acyclic mapping of registered names to known prerequisites.
            module_args: Positional arguments for each module_entry; omitted modules
                receive no arguments. The initialized instance is passed first.
            module_kwargs: Keyword arguments for each module_entry; omitted modules
                receive no keyword arguments.
            protect_running: Permit incremental loads and skip both startup and
                module_entry for names already loaded. Defaults to one startup call.

        Raises:
            RuntimeError: Loading after stop, or repeating a load without protection.
            asyncio.CancelledError: The operation was cancelled; cleanup is attempted.

        Notes:
            After startup, an optional module_entry runs before dependents start.
            Entry strings print in graph order after all dependency plans; None
            produces no output. Entry errors use the startup failure policy.
            A failed startup skips its dependents without cancelling other branches.
            Startup exceptions are logged immediately and contained in this runtime;
            they do not terminate the application or stop successful prerequisites.
            Compact dependency expressions and their results are printed after tasks
            finish. Shared subgraphs are expanded once and referenced by name.
            These display plans do not control the topological scheduler.
            Failed or cancelled startups immediately close their partial resources.
            Successful modules remain running until stop; there is no runtime reload,
            individual unload or cleanup retry.
        """
        if self._started and not protect_running:
            raise RuntimeError("Modules can only be loaded once per application run")
        if self._closed:
            raise RuntimeError("Modules cannot be loaded after application stop")
        self._started = True
        plans = _load_plans(graph)
        failed: set[str] = set()
        messages: dict[str, str] = {}
        arguments = module_args or {}
        keywords = module_kwargs or {}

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
                                arguments.get(name, ()),
                                keywords.get(name, {}),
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
        self._shutdown_order.append(name)
        try:
            try:
                await self.modules[name].startup()
                entry = self.entries.get(name)
                if entry is not None:
                    message = entry(self.modules[name], *args, **kwargs)
                    if inspect.isawaitable(message):
                        message = await message
                    if message is not None:
                        if not isinstance(message, str):
                            raise TypeError("module_entry must return str or None")
                        messages[name] = message
            except ImportError as exc:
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
                    self._shutdown_order.remove(name)

    async def _shutdown_one(self, name: str) -> None:
        """Finish one shutdown even if its caller is cancelled, logging ordinary errors."""

        async def shutdown() -> None:
            try:
                await self.modules[name].shutdown()
            except Exception:  # noqa: BLE001 - process shutdown must continue after module cleanup failures
                logger.exception(f"[module:{name}] shutdown failed")
            finally:
                self.loaded.discard(name)

        cleanup = asyncio.create_task(shutdown(), name=f"module:{name}:shutdown")
        try:
            await asyncio.shield(cleanup)
        except asyncio.CancelledError:
            await cleanup
            raise

    async def stop(self) -> None:
        """Close remaining modules once in reverse startup order.

        Raises:
            asyncio.CancelledError: Application shutdown was interrupted.

        Startup order already respects dependencies, so reversing it closes dependents
        first without rebuilding the graph. Ordinary errors are logged immediately and
        remaining modules are still closed. Repeated stop calls have nothing to do.
        """
        self._closed = True
        while self._shutdown_order:
            await self._shutdown_one(self._shutdown_order.pop())
