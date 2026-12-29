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


def validate_aliases(
    specs: Mapping[str, ModuleMetadata], known_names: Collection[str]
) -> dict[str, str]:
    """Validate aliases and return their canonical owners in one traversal."""
    owners = {}
    for owner, spec in specs.items():
        for alias in spec.alias:
            validate_module_name(alias)
            if alias in known_names:
                raise DependencyError(
                    f"Duplicate module name: alias {alias!r} conflicts with module name"
                )
            if alias in owners:
                raise DependencyError(
                    f"Duplicate module alias: {alias} for {owners[alias]!r} and {owner!r}"
                )
            owners[alias] = owner
    return owners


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

    def _known_names(
        self,
        prepared: Mapping[str, ModuleSpec] | None,
        registered: Mapping[str, ModuleMetadata] | None,
    ) -> set[str]:
        """Return canonical module names known without reading manifests."""
        names = (
            set(self.locations)
            if self.locations is not None
            else set(module_metadata_manager.names(self.directory))
        )
        names.update(prepared or ())
        names.update(registered or ())
        return names

    def _alias_candidates(
        self,
        prepared: Mapping[str, ModuleSpec] | None,
        registered: Mapping[str, ModuleMetadata] | None,
        use_cache: bool,
    ) -> dict[str, ModuleMetadata]:
        """Read every available declaration to resolve aliases globally."""
        candidates = {}
        candidates.update(registered or {})
        candidates.update(prepared or {})
        source_names = (
            self.locations.keys()
            if self.locations is not None
            else module_metadata_manager.names(self.directory)
        )
        for name in source_names:
            if name in candidates:
                continue
            directory = (
                self.locations[name]
                if self.locations is not None
                else module_directory(self.directory, name)
            )
            candidates[name] = module_metadata_manager.read(
                directory, name=name, use_cache=use_cache,
            )
        return candidates

    def resolve_names(
        self,
        names: Collection[str],
        *,
        prepared: Mapping[str, ModuleSpec] | None = None,
        registered: Mapping[str, ModuleMetadata] | None = None,
        use_cache: bool = True,
    ) -> dict[str, str]:
        """Map requested module names or aliases to canonical module names.

        Canonical names are returned unchanged without reading manifests. A
        requested name that is not a known module name triggers one scan of every
        available declaration, validating that aliases neither shadow module names
        nor repeat across modules. Unknown names are returned unchanged so callers
        keep their existing missing-module diagnostics.
        """
        names = tuple(names)
        known = self._known_names(prepared, registered)
        aliases = {}
        if any(name not in known for name in names):
            candidates = self._alias_candidates(prepared, registered, use_cache)
            aliases = validate_aliases(candidates, known)
        return {name: aliases.get(name, name) for name in names}

    def select(
        self,
        names: Collection[str],
        *,
        prepared: Mapping[str, ModuleSpec] | None = None,
        registered: Mapping[str, ModuleMetadata] | None = None,
        use_cache: bool = True,
        exclude: Collection[str] = (),
    ) -> dict[str, ModuleMetadata]:
        """Read a selected source closure and order prerequisites before dependents.

        Args:
            names: Initial module names; empty input returns an empty mapping.
            prepared: Optional name/spec overrides for staged, not-yet-published sources.
                Other prerequisite specifications are read from this catalogue's root.
            registered: Existing runtime declarations satisfying graph dependencies.
                Selected ones appear in the result and need no further imports.
            use_cache: Reuse runtime metadata snapshots by default. False reads
                each unprepared source's latest declaration without changing those
                snapshots; installation management uses this mode.
            exclude: Omit these names and requests that depend on them.

        Returns:
            Name/declaration mapping in topological order, including prerequisites.

        Raises:
            DependencyError: A selection or prerequisite is missing, metadata is invalid
                or the selected graph contains a cycle. No entry code is executed.
        """
        selected: dict[str, ModuleMetadata] = dict(prepared or {})

        def get_module(name: str) -> ModuleMetadata:
            if registered is not None and name in registered:
                selected[name] = registered[name]
                return selected[name]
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

        graph = resolve_module_graph(names, get_module, exclude=exclude)
        result = {name: selected[name] for name in TopologicalSorter(graph).static_order()}
        # Old and new versions can coexist after an incremental deployment.
        # Their aliases must be unique across the entire runtime namespace.
        validate_aliases(
            {**registered, **result} if registered else result,
            self._known_names(prepared, registered),
        )
        return result
