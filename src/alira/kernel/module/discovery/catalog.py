"""Select module metadata and order its dependency graph without importing entries."""

from collections.abc import Collection, Mapping
from graphlib import TopologicalSorter
from pathlib import Path

from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.discovery.resolution import resolve_module_graph
from alira.kernel.module.metadata import (
    ModuleMetadata,
    ModuleSpec,
    module_metadata_manager,
    validate_module_name,
)


def module_directory(root: Path, name: str) -> Path:
    """Validate a module name and return its directory beneath root.

    Args:
        root: Module source root; it need not exist yet.
        name: Python identifier excluding keywords and names beginning with __.

    Returns:
        root / name, without creating it.

    Raises:
        DependencyError: The name is invalid, the target is a symlink or its resolved
            parent escapes root. No filesystem mutation occurs.
    """
    validate_module_name(name)
    directory = root / name
    if directory.is_symlink() or directory.resolve().parent != root.resolve():
        raise DependencyError(f"Module directory must remain inside {root}: {name}")
    return directory


class ModuleCatalog:
    """Static source-directory catalogue used without runtime module imports.

    Args:
        directory: Root containing module directories and their main.py entries.
    """

    def __init__(self, directory: Path, locations: Mapping[str, Path] | None = None):
        """Store the built-in root and optional registered source locations."""
        self.directory = directory
        self.locations = locations

    def select(
        self,
        names: Collection[str],
        *,
        prepared: Mapping[str, ModuleSpec] | None = None,
        registered: Mapping[str, ModuleMetadata] | None = None,
        use_cache: bool = True,
    ) -> dict[str, ModuleSpec]:
        """Read a selected source closure and order prerequisites before dependents.

        Args:
            names: Initial module names; empty input returns an empty mapping.
            prepared: Optional name/spec overrides for staged, not-yet-published sources.
                Other prerequisite specifications are read from this catalogue's root.
            registered: Existing runtime instances satisfying graph dependencies.
                They participate in validation but need no further imports.
            use_cache: Reuse runtime metadata snapshots by default. False reads
                each unprepared source's latest declaration without changing those
                snapshots; installation management uses this mode.

        Returns:
            Name/spec mapping in topological order, including transitive prerequisites.

        Raises:
            DependencyError: A selection or prerequisite is missing, metadata is invalid
                or the selected graph contains a cycle. No entry code is executed.
        """
        selected = dict(prepared or {})

        def get_module(name: str) -> ModuleMetadata:
            if registered is not None and name in registered:
                return registered[name]
            if name not in selected:
                directory = (
                    self.locations[name]
                    if self.locations is not None and name in self.locations
                    else module_directory(self.directory, name)
                )
                selected[name] = module_metadata_manager.read(
                    directory, name=name, use_cache=use_cache,
                )
                if not (directory / "main.py").is_file():
                    raise DependencyError(f"Module source is missing: {directory / 'main.py'}")
            return selected[name]

        graph = resolve_module_graph(names, get_module)
        return {
            name: selected[name] for name in TopologicalSorter(graph).static_order()
            if name in selected
        }
