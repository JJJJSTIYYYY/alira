"""Process-local module metadata independent of runtime and dependency ordering."""

import keyword
import os
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import KW_ONLY, dataclass, field, fields
from pathlib import Path
from typing import ClassVar, Self

import yaml

from alira.kernel.module.dependencies.requirements import parse_requirement
from alira.kernel.module.dependencies.types import DependencyError, ModuleLoadError
from alira.utils.yaml import UniqueKeySafeLoader


@dataclass(eq=False)
class ModuleMetadata:
    """Fields shared by module.yaml declarations and runtime instances.

    Name and version identify the module. required_modules contains Alira
    identifiers with optional PEP 440 constraints. required_kernel constrains
    the kernel version. requirements lists Python distribution requirements.
    alias lists alternative identifiers that may be used to start the module.
    Description and contact fields are for module authors and consumers.
    """

    name: str
    version: str
    _: KW_ONLY
    description: str = ""
    alias: list[str] = field(default_factory=list)
    required_modules: list[str] = field(default_factory=list)
    required_kernel: str = ">=3.0.0"
    requirements: list[str] = field(default_factory=list)
    author: str | None = None
    email: str | None = None
    repository: str | None = None
    issue: str | None = None


@dataclass(kw_only=True)
class ModuleSpec(ModuleMetadata):
    """Validated module manifest with its canonical source directory.

    Consumers treat each specification as a read-only snapshot. Lists must not
    be modified. No Python entry, runtime instance or dependency graph is loaded.
    """

    directory: Path


def validate_module_name(name: str) -> None:
    """Reject invalid identifiers, Python keywords and reserved package names."""
    if (
        not isinstance(name, str)
        or not name.isidentifier()
        or keyword.iskeyword(name)
        or name.startswith("__")
    ):
        raise DependencyError(f"Invalid module name: {name}")


class ModuleMetadataManager:
    """Own complete module metadata shared by the kernel's consumers.

    Construction performs no I/O. Cached reads share one ModuleSpec per canonical
    directory for runtime discovery and source ownership. Incremental discovery
    publishes fresh snapshots for previously unregistered modules. Uncached reads validate
    the current declaration without reading or changing that cache. Sources must
    not contain nested modules. Dependency selection, ordering,
    Python package installation, entry imports and lifecycle are consumer duties.

    All normal construction returns the process singleton. Repeated construction
    preserves its metadata. Targeted unload forgets the selected snapshots.
    Use module_metadata_manager in production. Tests
    may create an isolated instance through _new_for_tests without replacing it.
    """

    _instance: ClassVar[Self | None] = None

    def __new__(cls) -> Self:
        """Return the process singleton, allocating it on first construction."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        """Initialize the process metadata store once without filesystem access."""
        if getattr(self, "_initialized", False):
            return
        self._modules: dict[str, ModuleSpec] = {}
        self._initialized = True

    @classmethod
    def _new_for_tests(cls) -> Self:
        """Create isolated test state without replacing the process singleton."""
        instance = object.__new__(cls)
        instance.__init__()
        return instance

    @staticmethod
    def _check_name(actual: str, expected: str | None) -> None:
        if expected is not None and actual != expected:
            raise DependencyError(
                f"Module name {actual!r} does not match registered name {expected!r}"
            )

    def read(
        self, directory: Path | str, *, name: str | None = None, use_cache: bool = True,
    ) -> ModuleSpec:
        """Return the complete metadata of one module directory.

        Args:
            directory: Directory containing module.yaml. Relative paths use the
                current working directory. Cold lookups resolve symlinks.
            name: Optional expected module identifier, checked on every lookup.
            use_cache: Reuse and populate the process snapshot by default. False
                always reads and validates module.yaml from disk, without reading,
                populating or replacing the runtime metadata cache.

        Returns:
            With caching, the same ModuleSpec on subsequent reads of the canonical
            directory; otherwise a new specification of the current disk contents.
            The directory's basename may differ from the manifest name.

        Raises:
            DependencyError: The manifest is missing, unreadable, malformed,
                contains duplicate/unknown fields or invalid field formats, or
                its declared name differs from the expected name.

        Notes:
            Reads only module.yaml. Does not require or inspect main.py. A failed
            read is not cached. Cached reads never reload changed files; management
            operations use use_cache=False to inspect the latest declaration.
            Kernel and dependency compatibility are checked by graph resolution.
        """
        if use_cache:
            prefix = os.path.normcase(os.path.abspath(directory)) + os.sep
            cached = self._modules.get(prefix)
            if cached is not None:
                self._check_name(cached.name, name)
                return cached
        directory = Path(directory).resolve()
        if use_cache:
            prefix = os.path.normcase(str(directory)) + os.sep
            cached = self._modules.get(prefix)
            if cached is not None:
                self._check_name(cached.name, name)
                return cached
        path = directory / "module.yaml"
        try:
            data = yaml.load(path.read_text(encoding="utf-8"), Loader=UniqueKeySafeLoader)
        except FileNotFoundError as exc:
            raise DependencyError(
                f"Module not found: {name or directory.name} ({path})"
            ) from exc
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
        self._check_name(data["name"], name)
        for key, value in data.items():
            if key in ("required_modules", "requirements", "alias"):
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    raise DependencyError(f"{key} must be a list of strings in {path}")
            elif value is None and key in ("author", "email", "repository", "issue"):
                continue
            elif not isinstance(value, str):
                raise DependencyError(f"{key} must be a string in {path}")
        for requirement in data.get("requirements", ()):
            if "\n" in requirement or "\r" in requirement:
                raise DependencyError(
                    f"Invalid Python requirement in {path}: Expected one requirement per item"
                )
            try:
                parse_requirement(requirement)
            except DependencyError as exc:
                raise DependencyError(f"{path}: {exc}") from exc
        aliases = set()
        for alias in data.get("alias", ()):
            validate_module_name(alias)
            if alias == data["name"]:
                raise DependencyError(
                    f"Duplicate module name: module alias {alias!r} "
                    f"duplicates the module name in {path}"
                )
            if alias in aliases:
                raise DependencyError(f"Duplicate module alias: {alias!r} in {path}")
            aliases.add(alias)
        spec = ModuleSpec(directory=directory, **data)
        if use_cache:
            self._modules[prefix] = spec
        return spec

    def _stage(self, specs: Iterable[ModuleSpec]) -> None:
        """Make this batch's declarations visible to decorators before entry imports."""
        for spec in specs:
            self._modules[os.path.normcase(str(spec.directory)) + os.sep] = spec

    def _discard(self, spec: ModuleSpec) -> None:
        """Forget only the runtime's own snapshot, even if its source is gone."""
        prefix = os.path.normcase(str(spec.directory)) + os.sep
        if self._modules.get(prefix) is spec:
            del self._modules[prefix]

    @contextmanager
    def discovery(self) -> Iterator[None]:
        """Roll back snapshots acquired during one synchronous discovery batch.

        Entry decorators resolve ownership via find() during import, so snapshots
        must already be visible while constructing the batch.
        """
        previous = self._modules.copy()
        try:
            yield
        except BaseException:
            self._modules = previous
            raise

    def has_changes(self, directory: Path | str) -> bool:
        """Compare the current disk declaration with its cached metadata snapshot.

        Args:
            directory: Module directory already cached by read() or find(). Relative
                paths use the working directory; symlinks resolve to their target.

        Returns:
            True if any ModuleMetadata field differs, including name, version,
            description, dependency requirements or author details. A version
            downgrade also counts as a change. Lists use ordered value equality.
            Source code, file timestamps, YAML formatting and ModuleSpec.directory
            are not compared.

        Raises:
            DependencyError: No cached snapshot exists, or the current module.yaml
                is missing, unreadable or invalid, as described by read().

        Notes:
            Reads the latest declaration through read(use_cache=False). Never
            populates, replaces or mutates the cache, imports Python entries or
            changes running modules. Repeated comparisons use the original snapshot.

        Example:
            original = module_metadata_manager.read(directory)
            changed = module_metadata_manager.has_changes(directory)
        """
        directory = Path(directory).resolve()
        cached = self._modules.get(os.path.normcase(str(directory)) + os.sep)
        if cached is None:
            raise DependencyError(f"Module metadata is not cached: {directory}")
        current = self.read(directory, use_cache=False)
        return self._differs(current, cached)

    @staticmethod
    def _differs(current: ModuleMetadata, cached: ModuleMetadata) -> bool:
        """Compare every metadata field by value, ignoring the source directory."""
        return any(
            getattr(current, item.name) != getattr(cached, item.name)
            for item in fields(ModuleMetadata)
        )

    def changes(self) -> dict[str, dict[str, ModuleSpec]]:
        """Return before/after snapshots keyed by cached names of changed modules.

        Reads every cached module declaration from disk without replacing or
        mutating its cached snapshot.

        Returns:
            A mapping sorted by cached module name, including when a declaration
            is renamed. Each value contains "before" (the cached ModuleSpec) and
            "after" (the current disk ModuleSpec). No changes returns an empty dict.

        Raises:
            DependencyError: A cached module's current module.yaml is missing,
                unreadable or invalid, as described by read().
        """
        changed = {}
        for cached in self._modules.values():
            current = self.read(cached.directory, use_cache=False)
            if self._differs(current, cached):
                changed[cached.name] = {"before": cached, "after": current}
        return dict(sorted(changed.items()))

    def find(self, source: Path | str) -> ModuleSpec:
        """Return the metadata owning a source filename without loading a module.

        Relative filenames use the current working directory. A cached module
        directory matches its files and subdirectories using a directory-boundary
        prefix. Hits perform no filesystem I/O. On a miss, resolve symlinks and
        search upwards for the first module.yaml. Modules cannot be nested.

        Raises:
            ModuleLoadError: No ancestor manifest exists or metadata is invalid.

        Targeted unload invalidates only the selected source snapshots. Missing
        or invalid manifests are not cached and may be supplied before retrying.
        """
        filename = os.path.normcase(os.path.abspath(source))
        for prefix, spec in self._modules.items():
            if filename.startswith(prefix):
                return spec
        path = Path(filename).resolve()
        for directory in path.parents:
            prefix = os.path.normcase(str(directory)) + os.sep
            cached = self._modules.get(prefix)
            if cached is not None:
                return cached
            if (directory / "module.yaml").is_file():
                try:
                    return self.read(directory)
                except DependencyError as exc:
                    raise ModuleLoadError(str(exc)) from exc
        raise ModuleLoadError(f"No module.yaml owns source file: {path}")

    def names(self, directory: Path) -> list[str]:
        """List sorted visible child directory names containing module.yaml.

        Does not read manifests, import entries or validate dependency graphs.
        Hidden and __-prefixed directories are excluded. A missing root returns
        an empty list. Directory names are source keys, not manifest name values.
        """
        return (
            sorted(
                path.name for path in directory.iterdir()
                if path.is_dir() and not path.name.startswith((".", "__"))
                and (path / "module.yaml").is_file()
            )
            if directory.is_dir() else []
        )


module_metadata_manager = ModuleMetadataManager()
