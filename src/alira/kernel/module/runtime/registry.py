"""Module entry construction and dependency graphs."""

import importlib
from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import fields
from pathlib import Path
from types import ModuleType

from alira.kernel.module.base_module import BaseModule
from alira.kernel.module.dependencies.types import DependencyError, ModuleLoadError
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.discovery.resolution import resolve_module_graph
from alira.kernel.module.metadata import ModuleMetadata
from alira.kernel.module.runtime.imports import ModuleFinder


class ModuleRegistry:
    """Own runtime declarations and discovery metadata without starting modules.

    Attributes:
        directory: Root used for runtime manifest and entry lookup.
        package: Import prefix corresponding to the source root.
        modules: Registered names mapped to initialized BaseModule objects.
        entries: Optional module_entry callbacks saved from discovered main.py files.
        unavailable: Entries without a lifecycle class on the last discovery.
    """

    def __init__(self, directory: Path, package: str):
        """Initialize an empty declaration registry.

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
