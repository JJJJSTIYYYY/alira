"""Read declarative module metadata without importing module code."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, fields
from graphlib import TopologicalSorter
from pathlib import Path

import yaml
from packaging.requirements import InvalidRequirement, Requirement

from alira.kernel.module.base_module import ModuleMetadata
from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.discovery.resolution import (
    resolve_module_graph,
    validate_module_name,
)
from alira.kernel.module.manifest import ManifestLoader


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


@dataclass(kw_only=True)
class ModuleSpec(ModuleMetadata):
    """Validated module.yaml metadata with its source directory."""

    directory: Path

    @classmethod
    def read(cls, directory: Path, *, name: str | None = None) -> "ModuleSpec":
        """Read one UTF-8 manifest without importing or parsing Python code.

        The declared name must match the optional registered name. External
        repository directory names may differ. Missing files, malformed YAML,
        invalid fields and invalid Python requirements raise DependencyError.
        Module and kernel constraints are checked when selecting the graph.
        """
        path = directory / "module.yaml"
        if not (directory / "main.py").is_file():
            raise DependencyError(f"Module source is missing: {directory / 'main.py'}")
        try:
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=ManifestLoader)
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            raise DependencyError(f"Cannot read {path}: {exc}") from exc
        if not isinstance(data, dict):
            raise DependencyError(f"Expected a mapping in {path}")
        unknown = data.keys() - {item.name for item in fields(ModuleMetadata)}
        if unknown:
            raise DependencyError(f"Unknown module fields {unknown} in {path}")
        for key in ("name", "version"):
            if not isinstance(data.get(key), str) or not data[key].strip():
                raise DependencyError(f"{key} must be a nonempty string in {path}")
        validate_module_name(data["name"])
        if name is not None and data["name"] != name:
            raise DependencyError(
                f"Module name {data['name']!r} does not match registered name {name!r}"
            )
        for key, value in data.items():
            if key in ("required_modules", "requirements"):
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise DependencyError(f"{key} must be a list of strings in {path}")
            elif value is None and key in ("author", "email", "repository", "issue"):
                continue
            elif not isinstance(value, str):
                raise DependencyError(f"{key} must be a string in {path}")
        for requirement in data.get("requirements", ()):
            try:
                if "\n" in requirement or "\r" in requirement:
                    raise InvalidRequirement("Expected one requirement per item")
                Requirement(requirement)
            except InvalidRequirement as exc:
                raise DependencyError(f"Invalid Python requirement in {path}: {exc}") from exc
        return cls(directory=directory, **data)


class ModuleCatalog:
    """Static source-directory catalogue used without runtime module imports.

    Args:
        directory: Root containing module directories and their main.py entries.
    """

    def __init__(self, directory: Path, locations: Mapping[str, Path] | None = None):
        """Store the built-in root and optional registered source locations."""
        self.directory = directory
        self.locations = locations

    def names(self) -> list[str]:
        """Return sorted visible directory names containing module.yaml.

        Hidden and __-prefixed directories are excluded. A missing root yields an
        empty list. Entry contents, dependencies and deployment records are not read.
        """
        return (
            sorted(
                path.name
                for path in self.directory.iterdir()
                if path.is_dir()
                and not path.name.startswith(".")
                and not path.name.startswith("__")
                and (path / "module.yaml").is_file()
            )
            if self.directory.is_dir()
            else []
        )

    def select(
        self,
        names: Collection[str],
        *,
        prepared: Mapping[str, ModuleSpec] | None = None,
        registered: Mapping[str, ModuleMetadata] | None = None,
    ) -> dict[str, ModuleSpec]:
        """Read a selected source closure and order prerequisites before dependents.

        Args:
            names: Initial module names; empty input returns an empty mapping.
            prepared: Optional name/spec overrides for staged, not-yet-published sources.
                Other prerequisite specifications are read from this catalogue's root.
            registered: Existing runtime instances satisfying graph dependencies.
                They participate in validation but need no further imports.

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
                if not (directory / "module.yaml").is_file():
                    raise DependencyError(f"Module not found: {name} ({directory / 'module.yaml'})")
                selected[name] = ModuleSpec.read(directory, name=name)
            return selected[name]

        graph = resolve_module_graph(names, get_module)
        return {
            name: selected[name] for name in TopologicalSorter(graph).static_order()
            if name in selected
        }
