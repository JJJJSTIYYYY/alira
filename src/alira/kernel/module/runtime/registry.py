"""Module source ownership, entry construction and dependency graphs."""

import importlib
import os
from collections.abc import Collection, Mapping
from dataclasses import fields
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from alira.kernel.module.base_module import BaseModule, ModuleMetadata
from alira.kernel.module.dependencies.types import DependencyError, ModuleLoadError
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.discovery.resolution import resolve_module_graph
from alira.kernel.module.runtime.imports import ModuleFinder


class ModuleRegistry:
    """Own runtime declarations and discovery metadata without starting modules.

    Attributes:
        directory: Root used for runtime manifest and entry lookup.
        package: Import prefix corresponding to the source root.
        modules: Registered names mapped to initialized BaseModule objects.
        directories: Registered names mapped to their actual source directories.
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
        self.directories: dict[str, Path] = {}
        self.unavailable: set[str] = set()
        self.discovered = False
        self._source_module_index = lru_cache(maxsize=16384)(self._find_module_name_for_path)

    def register(self, module: BaseModule, *, directory: Path | None = None) -> None:
        """Register a valid initialized instance without invoking its lifecycle.

        Args:
            module: BaseModule object with a completed base constructor.
            directory: Actual source directory during discovery; None uses
                self.directory / module.name. Supplying a directory for an already
                registered instance updates its source location.

        Raises:
            ModuleLoadError: Invalid object or another instance owns the same name.

        Notes:
            Registering the same object without a directory is a no-op.

            A new registration or source location clears this registry's bounded
            path-to-module LRU so cached parent ownership cannot hide a nested module.
        """
        if not isinstance(module, BaseModule) or not hasattr(module, "version"):
            raise ModuleLoadError(
                "Module declarations must be initialized BaseModule instances"
            )
        if module.name in self.modules:
            if self.modules[module.name] is not module:
                raise ModuleLoadError(f"Duplicate module name: {module.name}")
            if directory is None:
                return
        self.modules[module.name] = module
        self.directories[module.name] = (
            directory if directory is not None else self.directory / module.name
        )
        self._source_module_index.cache_clear()

    def module_name_for_path(self, path: Path | str) -> str:
        """Look up a source path using this registry's 16384-entry LRU.

        Relative paths are made absolute against the current working directory
        before indexing. Hits avoid filesystem resolution and directory scans.
        Misses resolve symlinks and select the innermost registered source root.
        Unowned paths raise ModuleLoadError and are not cached. Registration and
        source-location updates invalidate all cached ownership results.
        """
        source = os.fspath(path)
        if not os.path.isabs(source):
            source = os.path.join(os.getcwd(), source)
        return self._source_module_index(source)

    def _find_module_name_for_path(self, path: str) -> str:
        source = Path(path).resolve()
        owner: tuple[str, Path] | None = None
        for name, directory in self.directories.items():
            if source.is_relative_to(directory) and (
                owner is None or directory.is_relative_to(owner[1])
            ):
                owner = name, directory
        if owner is None:
            raise ModuleLoadError(f"No registered module owns source file: {source}")
        return owner[0]

    def discover(
        self, locations: Mapping[str, Path], names: Collection[str] | None = None,
    ) -> Mapping[str, BaseModule]:
        """Read the selected manifests before importing any lifecycle classes.

        None selects every source, an empty selection imports nothing. All
        selected directories are visible to decorators before the first import.
        Entry modules define a single local BaseModule subclass. An empty entry
        is unavailable. Import or construction failure rolls back pending
        ownership and releases the finder so discovery can be retried.
        """
        if self.discovered:
            return self.modules
        selected = locations.keys() if names is None else names
        unknown = set(selected) - locations.keys() - self.modules.keys()
        if unknown:
            name = min(unknown)
            raise ModuleLoadError(f"Unknown module: {name}", module=name)
        catalog = ModuleCatalog(self.directory, locations)
        try:
            specs = catalog.select(selected, registered=self.modules)
        except DependencyError as exc:
            raise ModuleLoadError(str(exc)) from exc
        if specs:
            roots = {name: spec.directory for name, spec in specs.items()}
            finder = ModuleFinder(self.package, locations)
            finder.install()
            self.directories.update(roots)
            self._source_module_index.cache_clear()
            instances = {}
            unavailable = set()
            try:
                importlib.invalidate_caches()
                for name, spec in specs.items():
                    entry = importlib.import_module(f"{self.package}.{name}.main")
                    module_type = self.module_class(entry)
                    if module_type is None:
                        unavailable.add(name)
                        continue
                    instances[name] = module_type(**{
                        item.name: getattr(spec, item.name) for item in fields(ModuleMetadata)
                    })
            except BaseException:
                finder.uninstall()
                for name in roots:
                    del self.directories[name]
                self._source_module_index.cache_clear()
                raise
            self.modules.update(instances)
            self.unavailable = unavailable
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
