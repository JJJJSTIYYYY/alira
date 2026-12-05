"""Module declarations, discovery, requirement paths and dependency graphs."""

import importlib
import os
from collections.abc import Collection, Mapping
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from alira.kernel.module.base_module import BaseModule
from alira.kernel.module.dependencies.types import DependencyError, ModuleLoadError
from alira.kernel.module.discovery.resolution import resolve_module_graph
from alira.kernel.module.runtime.imports import ModuleFinder


class ModuleRegistry:
    """Own runtime declarations and discovery metadata without starting modules.

    Attributes:
        directory: Root used for runtime entry lookup and default requirements.
        package: Import prefix corresponding to the source root.
        modules: Registered names mapped to initialized BaseModule objects.
        directories: Registered names mapped to their actual source directories.
        unavailable: Entries lacking initialized instances on the last discovery.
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
        if not isinstance(module, BaseModule) or not module._initialized:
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

    def discover(self, locations: Mapping[str, Path]) -> Mapping[str, BaseModule]:
        """Import registered main entries once in name order and retain instances.

        Args:
            locations: Module names mapped to absolute source directories. All
                packages are exposed before importing entries, so shared contracts
                can be imported across independently located repositories.

        Returns:
            Mutable registry mapping. Entries without instances populate unavailable.
            After successful discovery, later calls return the existing mapping
            without scanning or importing entries again.

        Raises:
            ModuleLoadError: Ambiguous instances, duplicate names or directory mismatch.
            Exception: Original entry import failure. Earlier registrations may remain.

        Notes:
            Does not resolve module dependencies or start services. Failed discovery
            can be retried; earlier registrations are retained. Configure the source
            directory and package before the first successful discovery.
        """
        if self.discovered:
            return self.modules
        self.unavailable.clear()
        if locations:
            importlib.import_module(self.package)
            finder = ModuleFinder(self.package, locations)
            finder.install()
            importlib.invalidate_caches()
            try:
                for name, directory in sorted(locations.items()):
                    path = directory / "main.py"
                    if not path.is_file():
                        raise ModuleLoadError(
                            f"Module source is missing: {name}: {directory}"
                        )
                    declaration = importlib.import_module(f"{self.package}.{name}.main")
                    module = self.module_instance(declaration, path)
                    if module is None:
                        self.unavailable.add(name)
                        continue
                    if module.name != name:
                        raise ModuleLoadError(
                            f"Module name {module.name!r} does not match "
                            f"registered name {name!r}"
                        )
                    self.register(module, directory=path.parent)
            except BaseException:
                finder.uninstall()
                raise
        self.discovered = True
        return self.modules

    @staticmethod
    def module_instance(declaration: ModuleType, path: Path) -> BaseModule | None:
        """Find exactly one distinct initialized instance exported by an entry.

        Args:
            declaration: Imported module whose globals are inspected.
            path: Entry path used for diagnostic errors.

        Returns:
            BaseModule instance, or None if absent. Multiple aliases of the same
            instance count once; uninitialized instances and classes are ignored.

        Raises:
            ModuleLoadError: More than one distinct initialized instance is exported.
        """
        instances = {
            id(value): value
            for value in vars(declaration).values()
            if isinstance(value, BaseModule) and value._initialized
        }
        if len(instances) > 1:
            raise ModuleLoadError(
                f"{path} must declare exactly one initialized BaseModule instance"
            )
        return next(iter(instances.values()), None)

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

    def requirements_path(self, name: str) -> Path | None:
        """Resolve a registered module's explicit or default requirements file.

        Args:
            name: Name already present in modules and directories.

        Returns:
            Resolved existing file path, or None if the default requirements.txt is absent.
            Explicit relative paths are based on the owning module's directory.

        Raises:
            FileNotFoundError: An explicit requirements path is not an existing file.
            KeyError: The caller supplied an unregistered name.
        """
        declared = self.modules[name].requirements_txt
        path = (
            self.directories[name] / declared
            if declared is not None
            else self.directories[name] / "requirements.txt"
        ).resolve()
        if path.is_file():
            return path
        if declared is not None:
            raise FileNotFoundError(
                f"Module {name}: requirements file not found: {path}"
            )
        return None
