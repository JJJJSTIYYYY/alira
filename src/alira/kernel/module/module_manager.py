"""Public module manager: serialize source, dependency and runtime operations."""

from __future__ import annotations

import asyncio
import hashlib
import json
import platform
import sys
import tomllib
from collections.abc import AsyncIterator, Callable, Collection, Mapping, Sequence
from contextlib import asynccontextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import ClassVar, Self

from packaging.utils import canonicalize_name

from alira._version import __version__
from alira.kernel.module.base_module import BaseModule, ModuleStatus
from alira.kernel.module.dependencies.deployment import ModuleDependencies
from alira.kernel.module.dependencies.ledger import DependencyLedger
from alira.kernel.module.dependencies.requirements import (
    applicable_requirements,
    requirements_hash,
)
from alira.kernel.module.dependencies.types import (
    DependencyError,
    DependencyInfo,
    ModuleLoadError,
)
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.discovery.resolution import parse_module_requirement
from alira.kernel.module.metadata import (
    ModuleMetadata,
    ModuleSpec,
    module_metadata_manager,
)
from alira.kernel.module.runtime.lifecycle import ModuleRuntime, UnloadedModule
from alira.kernel.module.runtime.packages import (
    SourceFile,
    discard_packages,
    resolve_packages,
)
from alira.kernel.module.sources.archive import (
    install_source,
    uninstall_sources,
)
from alira.kernel.module.sources.package import read_package
from alira.kernel.module.sources.scaffold import initialize_module
from alira.shared.application import config


@dataclass
class _RuntimePackage:
    """Keep a startup version (None if absent) and module reference count."""

    version: str | None
    modules: set[str] = field(default_factory=set)
    sources: frozenset[SourceFile] = frozenset()

    @property
    def ref_count(self) -> int:
        """Count distinct module owners."""
        return len(self.modules)


@dataclass(frozen=True)
class RuntimePackageInfo:
    """Owners of a direct or transitive package before and after a cascade."""

    version: str | None
    modules: frozenset[str]
    remaining_modules: frozenset[str]

    @property
    def ref_count(self) -> int:
        """Number of modules currently referencing this distribution."""
        return len(self.modules)

    @property
    def remaining_ref_count(self) -> int:
        """Projected count if all selected modules are unregistered."""
        return len(self.remaining_modules)


@dataclass(frozen=True)
class ModuleUnloadPlan:
    """Explicit canonical targets, additional dependents and full package impact."""

    targets: tuple[str, ...]
    dependents: frozenset[str]
    packages: Mapping[str, RuntimePackageInfo]


class ModuleManager:
    """Own module discovery, deployment management and module runtime orchestration.

    Built-in sources stay with the installed package. External source locations,
    declarations and the reproducible lock live in a ~/.alira namespace. Mutations
    use an event-loop lock and a process lock. Runtime hooks never hold a process lock.
    Constructing the singleton performs no filesystem writes or business imports.
    Management operations may run while modules are active; they do not refresh
    registered instances or invoke their lifecycle hooks. Package and source changes
    retain each operation's explicit options, independently of loaded-module state.
    Management reads current declarations from disk without changing the metadata
    snapshots used by runtime discovery and source ownership.
    """

    _instance: ClassVar[Self | None] = None

    def __new__(cls) -> Self:
        """Return the process singleton, allocating it on the first call."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """Initialize registry, dependency state and runtime bookkeeping once.

        Built-in sources belong to this Alira package. Dependency state belongs
        to ~/.alira/projects/<deployment-root-hash>, independently of module paths.

        Notes:
            Construction creates no lifecycle registrations, imports no business
            entries and performs no dependency-state reads or environment changes.
        """
        if getattr(self, "_initialized", False):
            return
        root = config.deployment_directory() / "modules"
        self._home = Path(config.ALIRA_HOME)
        self._dependencies = ModuleDependencies(config.deployment_state_directory())
        self._runtime_packages: dict[str, _RuntimePackage] | None = None
        self._module_packages: dict[str, set[str]] = {}
        self._runtime = ModuleRuntime(
            root, "alira.modules",
            acquire_packages=self._acquire_module_packages,
        )
        self._lock = asyncio.Lock()
        self._owner: asyncio.Task | None = None
        self._initialized = True

    @classmethod
    def _new_for_tests(cls) -> Self:
        """Create an isolated manager without replacing the singleton."""
        instance = object.__new__(cls)
        instance.__init__()
        return instance

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Serialize related manager operations within this asyncio task.

        The owning task may call other management methods inside the block.
        Other tasks wait, including child tasks, so never await a lifecycle
        hook that calls back into the manager. A deployment retains its own
        ledger transaction. Completed hooks and package changes cannot be undone.
        """
        task = asyncio.current_task()
        if self._owner is task:
            yield
            return
        async with self._lock:
            self._owner = task
            try:
                yield
            finally:
                self._owner = None

    def _check_writer(self) -> None:
        """Synchronous registry mutations cannot wait for a different task."""
        if self._owner is not None and self._owner is not asyncio.current_task():
            raise RuntimeError("Another task owns the module management transaction")

    @property
    def modules_dir(self) -> Path:
        """Return the built-in module root, independent of the working directory.

        Changing this root does not clear existing registry or loaded-module state.
        """
        return self._runtime.directory

    @modules_dir.setter
    def modules_dir(self, directory: Path) -> None:
        """Set discovery sources without changing deployment state or runtime state."""
        root = Path(directory).expanduser().resolve()
        self._runtime.directory = root

    @property
    def package(self) -> str:
        """Return the Python package prefix used to import module main entries."""
        return self._runtime.package

    @package.setter
    def package(self, package: str) -> None:
        """Set the discovery import prefix without importing or clearing existing entries."""
        self._runtime.package = package

    @property
    def modules(self) -> Mapping[str, BaseModule]:
        """Return a live, read-only mapping of registered names to BaseModule instances.

        The mapping prevents key mutation; contained module instances remain mutable.
        Reading it does not discover additional modules.
        """
        return MappingProxyType(self._runtime.modules)

    @property
    def unavailable(self) -> frozenset[str]:
        """Return discovered entries without a local lifecycle class."""
        return frozenset(self._runtime.unavailable)

    @property
    def loaded(self) -> frozenset[str]:
        """Return names whose startup succeeded and whose shutdown has not finished."""
        return frozenset(self._runtime.loaded)

    @property
    def deployments(self) -> frozenset[str]:
        """Read and return the set of modules recorded for dependency management.

        Returns:
            Immutable snapshot of recorded module names. Records may describe an
            interrupted installation and do not prove that packages are installed.

        Raises:
            DependencyError: Existing records are incomplete or inconsistent; run sync.
        """
        return frozenset(self._dependencies.ledger.read()["modules"])

    @property
    def dependencies(self) -> dict[str, DependencyInfo]:
        """Read aggregated Python dependency ownership from deployment records.

        Returns:
            A new mapping from normalized distribution names to DependencyInfo.
            Versions describe the lock, not a fresh verification of installed files.

        Raises:
            DependencyError: Deployment records need repair with sync.
        """
        return self._dependencies.info

    def register(self, module: BaseModule) -> None:
        """Register one initialized declaration without starting it.

        Args:
            module: BaseModule instance whose base constructor completed.

        Raises:
            ModuleLoadError: The instance is invalid or another registration or
                unavailable entry owns its name. Registering it again is a no-op.
            DependencyError: A Python requirement cannot be evaluated.
            RuntimeError: Another task owns the transaction. Use
                async with manager.transaction() to wait before registering.

        Registration records the current Python dependency closure. A later
        startup rechecks it after dependency preparation. A manual registration
        with requirements can capture the version baseline before the first
        start() or discover().
        """
        self._check_writer()
        self._runtime.register(module)

    def discover(
        self, *, names: Collection[str] | None = None, frozen: bool = False,
        incremental: bool = False,
        preflight: Mapping[str, ModuleMetadata] | None = None,
    ) -> Mapping[str, BaseModule]:
        """Prepare one runtime selection without starting services.

        Args:
            names: Module names whose transitive prerequisites should also be
                prepared. None selects all sources. An empty list selects none.
            frozen: Use external source locations from the deployment lock.
            incremental: Read current declarations for new names, retaining registered
                instances. Used by protected runtime startup.
            preflight: Check declarations and locations against select() before
                importing entries. Reimport unregistered sources in this selection
                so independent imports cannot pin an older implementation.

        Returns:
            The live, read-only registry. Subsequent calls reuse the initial
            selection unless incremental=True or given a preflight. Entries
            without a lifecycle class appear in unavailable. Capture installed
            versions before the first entry import for pypkg_changed() unless
            already captured. Later discoveries do not replace this snapshot.
            Discovery acquires one reference for each applicable direct or transitive
            dependency per module, including unavailable entries.
            Repeated discoveries do not duplicate references; a failed batch
            acquires none of its pending references.

        Raises:
            ModuleLoadError: Invalid manifest, dependency graph or ambiguous entry.
            DependencyError: Missing lock, conflicting sources or invalid requirements.
            RuntimeError: Another task owns the management transaction.
            Exception: Entry import or module initialization failed.

        All selected manifests are checked before importing main.py. The kernel
        constructs each module with the fields from its manifest. Business
        resources are acquired by module startup.
        """
        self._check_writer()
        if self._runtime.discovered and not incremental and preflight is None:
            return self.modules
        if frozen:
            lock = self._dependencies.ledger.read_lock()
            if lock is None:
                raise DependencyError("Module lock is missing", hint="alira lock")
            locations = self._locations(lock["modules"])
        else:
            locations = self._locations()
        self._capture_package_versions()
        self._runtime.discover(locations, names, incremental=incremental, preflight=preflight)
        return self.modules

    async def start(self) -> None:
        """Initialize package versions and reference counts on first kernel startup.

        This implements LifecycleService.start for application-owned kernel startup;
        it does not discover or start business modules. Use run() to start modules.
        A prior discovery or manual registration may have captured it. Later starts,
        dependency installation and lock updates never replace it. No module
        declarations or Python entries are read here. Captured distributions start
        with zero references. Discovery and manual registration acquire references.
        """
        self._capture_package_versions()

    def _capture_package_versions(self) -> None:
        """Capture installed versions once, with no runtime references acquired."""
        if self._runtime_packages is None:
            self._runtime_packages = {
                name: _RuntimePackage(version)
                for name, version in self._dependencies.installed().items()
            }

    def _acquire_pkg(self, name: str, module: str) -> int:
        """Record one owner of a distribution and return its distinct owner count.

        Preserve the startup version, including None for packages absent then.
        Repeated acquisition by the same module has no effect.
        """
        packages = self._runtime_packages
        if packages is None:
            raise RuntimeError("Call start() or discover() before acquiring packages")
        name = canonicalize_name(name)
        package = packages.get(name)
        if package is None:
            package = packages[name] = _RuntimePackage(None)
        package.modules.add(module)
        return package.ref_count

    def _release_pkg(self, name: str, module: str) -> int:
        """Release one owner and return the remaining count, keeping the version.

        Unknown packages raise KeyError. Releasing an unowned reference raises
        ValueError without affecting other owners.
        """
        packages = self._runtime_packages
        if packages is None:
            raise RuntimeError("Call start() or discover() before releasing packages")
        package = packages[canonicalize_name(name)]
        if module not in package.modules:
            raise ValueError(f"Module {module} has no acquired references to {name}")
        package.modules.remove(module)
        return package.ref_count

    def _acquire_module_packages(self, modules: Collection[ModuleMetadata]) -> None:
        """Prepare the whole batch before publishing any references.

        Reconcile unstarted registrations with the installed graph. Acquire
        all new owners before releasing stale claims so ownership transfers
        within a batch never temporarily drop a shared import.
        """
        batch = resolve_packages(modules, directory=self.modules_dir)
        if any(batch.values()):
            self._capture_package_versions()
        obsolete = {}
        for module, packages in batch.items():
            owned = self._module_packages.get(module)
            if owned and (retired := owned - packages.keys()):
                obsolete[module] = retired
            for name, sources in packages.items():
                self._acquire_pkg(name, module)
                assert self._runtime_packages is not None
                package = self._runtime_packages[name]
                if sources and package.sources != sources:
                    package.sources = package.sources | sources if package.sources else sources
            self._module_packages[module] = set(packages)
        if obsolete:
            self._release_claims(obsolete)

    def _release_module_packages(self, modules: Collection[str]) -> None:
        """Release the registration snapshot regardless of later deployment changes."""
        self._release_claims({module: self._module_packages.pop(module) for module in modules})

    def _release_claims(self, claims: Mapping[str, set[str]]) -> None:
        """Retire only the last owner's recorded imports, even after a disk change."""
        released = {}
        for module, packages in claims.items():
            for name in packages:
                if self._release_pkg(name, module) == 0:
                    assert self._runtime_packages is not None
                    package = self._runtime_packages[name]
                    released[name] = package.sources
                    package.sources = frozenset()
        if released:
            discard_packages(released, directory=self.modules_dir)

    def preview_unload(self, *names: str) -> ModuleUnloadPlan:
        """Preview the entire cascade without reading disk or invoking hooks.

        targets contains the distinct explicit names after alias resolution.
        dependents contains all additional direct and indirect running dependents,
        including successfully closed registrations from an interrupted attempt.
        Packages include transitive dependencies. Their version is the startup
        baseline (None if missing), independent of the current installation.

        Raises:
            ModuleLoadError: The selection is empty or a name is unknown.
            RuntimeError: Global stop has begun.
        """
        targets, dependents = self._runtime.unload_selection(names)
        packages = {}
        selected = frozenset((*targets, *dependents))
        for name in selected:
            for package in self._module_packages[name]:
                if package in packages:
                    continue
                assert self._runtime_packages is not None
                state = self._runtime_packages[package]
                owners = frozenset(state.modules)
                packages[package] = RuntimePackageInfo(
                    state.version, owners, owners - selected,
                )
        return ModuleUnloadPlan(targets, frozenset(dependents), MappingProxyType(packages))

    async def unload(self, *names: str) -> dict[str, UnloadedModule]:
        """Close targets and their running dependents in reverse startup order.

        Return independent metadata and startup arguments keyed by canonical
        name. Explicit names come first, then dependents in startup order.
        Only after all hooks succeed are registrations and package claims
        released, module imports discarded and exclusive package imports retired
        best effort. Deployment records, installed packages and sources remain.
        Use run(..., protect_running=True) to restart selected modules.

        Raises:
            ModuleLoadError: Empty or unknown selection, or shutdown failed.
            RuntimeError: Global stop has begun.
            asyncio.CancelledError: Cancellation waits for the current shutdown.

        On failure or cancellation all registrations and claims remain. Retrying
        the same targets skips completed hooks and still returns their snapshots.
        """
        async with self.transaction():
            targets, dependents = self._runtime.unload_selection(names)
            removed = await self._runtime.unload((*targets, *dependents))
            self._release_module_packages(removed)
            return removed

    async def check_health(self, *names: str) -> dict[str, ModuleStatus]:
        """Collect health reports from selected registered modules.

        Args:
            *names: Registered module names. No names selects all registered
                modules, including those not loaded. Repeated names are checked
                once; explicit selections do not include prerequisites implicitly.

        Returns:
            A new mapping from module name to its health report, in selection order
            or registration order when no names are given. An empty registry returns
            an empty mapping. Reports retain each module's health flag and message.
            If a hook raises an Exception, its report uses health=False and a
            message containing the exception type and text; other checks continue.

        Raises:
            ModuleLoadError: Any selected name is unknown. All names are validated
                before invoking health hooks.

        Notes:
            Call discover first if declarations have not been registered.
            This method does not discover, load or stop modules, read deployment
            records or install packages. Checks run in order under the manager's
            operation lock, so startup and application shutdown wait until they finish.
            Health hooks must not call manager operations that acquire that lock.
            No timeout is imposed; callers may use asyncio.timeout around the call.
            Cancellation propagates and releases the operation lock.

        Example:
            statuses = await module_manager.check_health("web")
            print(statuses["web"]["health"])
        """
        async with self.transaction():
            aliases = self._runtime.aliases
            selected = dict.fromkeys(
                aliases.get(name, name)
                for name in (names or self._runtime.modules)
            )
            unknown = selected.keys() - self._runtime.modules.keys()
            if unknown:
                raise ModuleLoadError(f"Unknown modules: {', '.join(sorted(unknown))}")
            statuses: dict[str, ModuleStatus] = {}
            for name in selected:
                try:
                    statuses[name] = await self._runtime.modules[name].health()
                except Exception as exc:  # noqa: BLE001 - isolate module health failures
                    statuses[name] = {
                        "health": False,
                        "message": f"{type(exc).__name__}: {exc}",
                    }
            return statuses

    def list(self) -> dict[str, str]:
        """Return installed module names and their recorded versions.

        Returns:
            A new name-to-version mapping sorted by name, read from installation
            declarations. Includes modules registered through add/install, including
            no_sync registrations; an empty installation returns an empty mapping.
            Source-only modules are excluded, including undeclared built-ins.

        Raises:
            DependencyError: Installation declarations are unreadable or invalid.

        Notes:
            Does not scan source directories, import entries, read the dependency
            lock, check installed Python packages or invoke lifecycle hooks. Versions
            describe installation records rather than unregistered source edits.
        """
        records = self._dependencies.ledger.read()["modules"]
        return {name: record["version"] for name, record in sorted(records.items())}

    def module_changed(self) -> dict[str, dict[str, ModuleSpec]]:
        """Forward the metadata manager's before/after mapping of changed modules.

        Returns:
            A mapping sorted by cached module name, with "before" holding the
            cached ModuleSpec and "after" holding the current disk ModuleSpec.
            A renamed declaration remains keyed by its cached name. An empty dict
            means no cached module changed. Does not refresh the metadata cache,
            import entries or change running modules.

        Raises:
            DependencyError: A cached module's current module.yaml is missing,
                unreadable or invalid.
        """
        return module_metadata_manager.changes()

    def pypkg_changed(self) -> bool:
        """Report changed Python requirements needing dependency preparation.

        Returns:
            True when a cached module's requirements list changed and at least one
            applicable new requirement is not satisfied by the Python distribution
            version in the fixed startup snapshot. Also returns True
            for newly requested extras or direct URLs, whose compatibility cannot
            be established from versions alone. Unchanged requirements, compatible
            version changes and requirements with false markers return False.

        Raises:
            DependencyError: A cached module's current module.yaml is missing,
                unreadable or invalid.
            RuntimeError: Requirements changed before the version snapshot exists.

        Notes:
            Reads only module declarations and the fixed version snapshot; never
            resolves or installs packages, refreshes metadata or changes running modules.
            Lock updates and later environment changes do not affect the baseline.
            New extras and changed direct URLs conservatively require preparation;
            unchanged extras/URLs and removal of extras do not alone trigger True.
        """
        changed_requirements = [
            (change["before"].requirements, change["after"].requirements)
            for change in module_metadata_manager.changes().values()
            if change["after"].requirements != change["before"].requirements
        ]
        if not changed_requirements:
            return False
        packages = self._runtime_packages
        if packages is None:
            raise RuntimeError(
                "Call start() or discover() before checking Python dependency changes"
            )
        return any(
            not self._requirements_compatible(cached, current, packages)
            for cached, current in changed_requirements
        )

    @staticmethod
    def _requirements_compatible(
        cached: Sequence[str], current: Sequence[str],
        packages: Mapping[str, _RuntimePackage],
    ) -> bool:
        """Check versions and identify new source/extra requirements without resolving."""
        declared: dict[str, tuple[set[str], set[str | None]]] = {}
        for requirement in applicable_requirements(cached):
            extras, urls = declared.setdefault(
                canonicalize_name(requirement.name), (set(), set())
            )
            extras.update(canonicalize_name(extra) for extra in requirement.extras)
            urls.add(requirement.url)
        for requirement in applicable_requirements(current):
            name = canonicalize_name(requirement.name)
            package = packages.get(name)
            if (
                package is None or package.version is None
                or not requirement.specifier.contains(package.version, prereleases=True)
            ):
                return False
            previous = declared.get(name)
            if requirement.extras and (
                previous is None
                or any(
                    canonicalize_name(extra) not in previous[0]
                    for extra in requirement.extras
                )
            ):
                return False
            if requirement.url is not None and (
                previous is None or requirement.url not in previous[1]
            ):
                return False
        return True

    @staticmethod
    def _absolute_path(path: Path | str) -> Path:
        """Resolve a local module source path against the current directory."""
        return Path(path).expanduser().resolve()

    @property
    def _working_directory(self) -> Path:
        """Keep uv's project context even when the optional built-in root is absent."""
        return next(
            directory
            for directory in (self.modules_dir, *self.modules_dir.parents)
            if directory.is_dir()
        )

    def _source_directory(self, name: str, source: dict) -> Path:
        """Resolve one installed location independently of source provenance."""
        return Path(
            source["path"]
            if source["type"] == "directory"
            else source.get("directory", self.modules_dir / name)
        ).resolve()

    def _locations(self, records: dict | None = None) -> dict[str, Path]:
        """Combine built-ins with persisted external locations, without imports."""
        locations = {
            name: (self.modules_dir / name).resolve()
            for name in module_metadata_manager.names(self.modules_dir)
        }
        if records is None:
            records = self._dependencies.ledger.read()["modules"]
        for name, record in records.items():
            directory = self._source_directory(name, record["source"])
            if name in locations and directory != locations[name]:
                raise DependencyError(f"Duplicate module name: {name}")
            locations[name] = directory
        return locations

    def _catalog(self, records: dict | None = None) -> ModuleCatalog:
        """Inspect registered locations through the common static graph resolver."""
        return ModuleCatalog(self.modules_dir, self._locations(records))

    def select(
        self, *names: str, refresh: Collection[str] = (), exclude: Collection[str] = (),
    ) -> dict[str, ModuleMetadata]:
        """Inspect a prospective runtime closure in prerequisite-first order.

        Use canonical names. Registered declarations satisfy dependencies
        except for names in refresh, which are checked against current sources.
        Omit excluded names and any targets depending on them. Only prerequisites
        of the remaining targets are returned. Pass the result to run(preflight=...)
        to reject changes between this preflight and discovery.
        Does not populate metadata caches, import code or modify deployments.
        Invalid declarations or conflicts raise DependencyError.
        """
        registered = self._runtime.declarations
        if refresh:
            replaced = set(refresh)
            registered = {
                name: spec for name, spec in registered.items() if name not in replaced
            }
        return self._catalog().select(
            names, registered=registered, use_cache=False, exclude=exclude,
        )

    async def init(self, path: Path | str) -> Path:
        """Create a standalone module repository at a path.

        Args:
            path: Destination whose final component is a Python identifier.
                Relative paths resolve against the current working directory.
                The generated declaration uses this name and version "0.1.0".

        Returns:
            Path to a Git repository containing main.py, README.md,
            module.yaml, src/shared/events.py and an empty src/shared/model
            package, with package markers throughout. The shared package re-exports
            event definitions. The declaration includes editable startup, shutdown
            and health hooks.

        Raises:
            DependencyError: The final component is not a module identifier, the
                destination exists, or Git initialization fails.
            OSError: Writing the skeleton or launching Git failed.

        Notes:
            Serializes with manager operations but does not require services to stop.
            Does not import or register the module, resolve or install dependencies,
            or read or write deployment records. Use add to deploy dependencies and
            discover or start to register the declaration when ready to load it.
            Existing sources are preserved. Failed staging writes leave no partial
            module in the destination; no overwrite or merge mode is provided.
        """
        destination = Path(path).expanduser()
        if not destination.is_absolute():
            destination = Path.cwd() / destination
        directory = destination.parent.resolve() / destination.name
        async with self.transaction():
            return initialize_module(directory.parent, directory.name)

    @staticmethod
    def _record(spec, source: dict) -> dict:
        """Build a declaration from static metadata, keeping packages out of it."""
        return {
            "version": spec.version,
            "source": source
            if source["type"] == "directory"
            else source | {"directory": str(spec.directory.resolve())},
            "required-modules": list(spec.required_modules),
            "requirements-hash": requirements_hash(spec.requirements),
        }

    def _specifications(
        self, declaration: dict, *, allow_missing: bool = False
    ) -> dict:
        """Read current disk declarations and validate their complete dependency graph.

        Locked preflight may inspect only present sources before recovering absent
        ones from the unchanged lock. Full graph validation follows recovery.
        Neither path reads or updates runtime metadata snapshots.
        """
        if allow_missing:
            specifications = {}
            for name, record in declaration["modules"].items():
                directory = self._source_directory(name, record["source"])
                if (directory / "main.py").is_file():
                    specifications[name] = module_metadata_manager.read(
                        directory, name=name, use_cache=False,
                    )
        else:
            specifications = self._catalog(declaration["modules"]).select(
                tuple(declaration["modules"]), use_cache=False,
            )
        for name, spec in specifications.items():
            record = declaration["modules"].get(name)
            if record is None:
                raise DependencyError(
                    f"Undeclared prerequisite: {name}", hint=f"alira add {name}"
                )
            if record["version"] != spec.version:
                raise DependencyError(
                    f"Module {name} declares version {record['version']}, source has {spec.version}",
                    hint=f"alira add {name}",
                )
        return specifications

    async def _restore_sources(
        self, records: dict, *, previous: dict | None = None
    ) -> None:
        """Restore missing locked sources; refuse to overwrite differing user files."""
        for name, record in records.items():
            source = record["source"]
            target = self._source_directory(name, source)
            expected = record.get("source-sha256")
            if target.is_dir():
                continue
            if expected is None and previous is not None and name in previous:
                locked = previous[name]
                if (
                    locked["source"] == source
                    and locked["version"] == record["version"]
                ):
                    expected = locked["source-sha256"]
            if source["type"] not in {"path", "git"}:
                raise DependencyError(f"Module source is missing: {name}")
            location = source["path"] if source["type"] == "path" else source["url"]
            target.parent.mkdir(parents=True, exist_ok=True)
            restored, _ = await install_source(
                location,
                target.parent,
                source.get("ref"),
                expected_hash=expected or source.get("sha256"),
                on_publish=self._dependencies.ledger.record_source,
            )
            if restored != name:
                raise DependencyError(
                    f"Source declares {restored!r}, expected {name!r}"
                )

    async def _resolve(self, declaration: dict, specifications: dict) -> dict:
        """Refresh source fingerprints, resolve in memory and atomically write state."""
        records = {}
        for name, spec in specifications.items():
            records[name] = self._record(spec, declaration["modules"][name]["source"])
        declaration = declaration | {"modules": records}
        lock = await self._dependencies.resolve(
            declaration, specifications, cwd=self._working_directory
        )
        self._dependencies.ledger.write_declaration(declaration)
        self._dependencies.ledger.write_lock(lock)
        return lock

    async def lock(self, *, check: bool = False, repair: bool = False) -> None:
        """Resolve declared modules and write their lock without installing packages.

        ``check`` only reads inputs and raises DependencyError for a stale/missing
        lock. ``repair`` restores an interrupted transaction's persisted snapshot
        before resolving. Declared versions must match module.yaml exactly.
        """
        async with self.transaction():
            ledger = self._dependencies.ledger
            if check:
                declaration = ledger.read()
                specs = self._specifications(declaration)
                if not self._dependencies.lock_is_current(declaration, specs):
                    raise DependencyError(
                        "Module lock is missing or outdated", hint="alira lock"
                    )
                return
            async with ledger.transaction("lock", repair=repair):
                declaration = ledger.read()
                specs = self._specifications(declaration)
                try:
                    current = self._dependencies.lock_is_current(declaration, specs)
                except DependencyError:
                    current = False
                if not current:
                    await self._resolve(declaration, specs)

    async def sync(
        self,
        *,
        locked: bool = False,
        frozen: bool = False,
        repair: bool = False,
        background: bool = False,
        prune: bool = True,
    ) -> None:
        """Synchronize sources and packages from the project lock.

        Default mode resolves only stale inputs. ``locked`` requires a current lock;
        ``frozen`` installs the existing lock without checking declarations. Both
        modes prohibit lock replacement. Exact sync preserves kernel packages and
        installed project dev dependencies, pruning other unmanaged packages.
        Application launch passes prune=False, matching uv run's inexact default.
        File snapshots are restored on errors/cancellation; installed sources and
        partial package changes remain available for an idempotent retry.
        """
        async with self.transaction():
            ledger = self._dependencies.ledger
            async with ledger.transaction("sync", repair=repair):
                try:
                    lock = ledger.read_lock()
                except DependencyError:
                    if locked or frozen:
                        raise
                    lock = None
                if frozen:
                    if lock is None:
                        raise DependencyError(
                            "Module lock is missing", hint="alira lock"
                        )
                    await self._restore_sources(lock["modules"])
                else:
                    declaration = ledger.read()
                    # A locked sync must reject stale inputs before publishing sources.
                    if locked:
                        specs = self._specifications(declaration, allow_missing=True)
                        if not self._dependencies.lock_is_current(
                            declaration, specs, lock=lock, allow_missing_sources=True
                        ):
                            raise DependencyError(
                                "Module lock is missing or outdated", hint="alira lock"
                            )
                        await self._restore_sources(lock["modules"])
                        self._specifications(declaration)
                    else:
                        await self._restore_sources(
                            declaration["modules"],
                            previous=lock["modules"] if lock is not None else None,
                        )
                        specs = self._specifications(declaration)
                        if lock is None or not self._dependencies.lock_is_current(
                            declaration, specs, lock=lock
                        ):
                            lock = await self._resolve(declaration, specs)
                await self._dependencies.install(
                    lock,
                    cwd=self._working_directory,
                    background=background,
                    prune=prune,
                )

    async def add(
        self,
        *sources: str,
        ref: str | None = None,
        manifest: Path | str | None = None,
        no_sync: bool = False,
        background: bool = False,
        repair: bool = False,
    ) -> None:
        """Register modules by name, local repository path, ZIP or GitHub URL.

        Local directories stay in place, including their Git history; their declared
        name need not match the checkout directory. ZIPs and GitHub snapshots publish
        under this installation's state directory, preserving the Alira package.
        Local paths resolve relative to the current working directory. Prerequisites
        are included automatically. Manifest paths resolve relative to the manifest.
        Published sources survive later failures for idempotent retry. ``no_sync``
        writes declarations and the lock without changing packages.

        Raises:
            DependencyError: Sources or declarations are invalid, names conflict,
                or an installed name is reassigned to another source without removal.
            OSError: Source or state I/O failed.
            asyncio.CancelledError: The operation was cancelled; declaration and lock
                snapshots are restored, while published sources remain for retry.
        """
        incoming = [(str(source), ref) for source in sources]
        if manifest is not None:
            if sources or ref is not None:
                raise DependencyError(
                    "Use sources or --manifest, with refs inside the manifest"
                )
            incoming = [
                (item.source, item.ref) for item in read_package(Path(manifest))
            ]
        if not incoming:
            raise DependencyError("Specify a module name, source or --manifest")
        async with self.transaction():
            ledger = self._dependencies.ledger
            async with ledger.transaction("add", repair=repair):
                declaration = ledger.read()
                names = []
                origins = {}
                prepared = {}
                for source, revision in incoming:
                    origin = None
                    if source.isidentifier():
                        if revision is not None:
                            raise DependencyError(
                                "--ref requires a GitHub repository source"
                            )
                        name = source
                    elif Path(source).expanduser().is_dir():
                        if revision is not None:
                            raise DependencyError(
                                "--ref requires a GitHub repository source"
                            )
                        directory = self._absolute_path(source)
                        spec = module_metadata_manager.read(directory, use_cache=False)
                        name = spec.name
                        if not (directory / "src").is_dir() or not (directory / "main.py").is_file():
                            raise DependencyError(
                                "Module source must contain module.yaml, main.py and src/"
                            )
                        origin = {"type": "directory", "path": str(directory)}
                        prepared[name] = spec
                    else:
                        destination = ledger.directory / "sources"
                        destination.mkdir(parents=True, exist_ok=True)
                        name, origin = await install_source(
                            source,
                            destination,
                            revision,
                            on_publish=ledger.record_source,
                        )
                        origin["directory"] = str(destination / name)
                    if origin is not None:
                        if name in origins and self._source_directory(
                            name, origins[name]
                        ) != self._source_directory(name, origin):
                            raise DependencyError(f"Duplicate module name: {name}")
                        origins[name] = origin
                    names.append(name)
                records = dict(declaration["modules"])
                for name, origin in origins.items():
                    existing = records.get(name)
                    if existing is not None and self._source_directory(
                        name, existing["source"]
                    ) != self._source_directory(name, origin):
                        raise DependencyError(
                            f"Module {name} is already installed from another source; remove it first"
                        )
                    records[name] = {"source": origin}
                specs = self._catalog(records).select(
                    tuple(dict.fromkeys((*declaration["modules"], *names))),
                    prepared=prepared,
                    use_cache=False,
                )
                requested = set(names)
                for name, spec in specs.items():
                    if (
                        name in records
                        and name not in requested
                        and records[name]["version"] != spec.version
                    ):
                        raise DependencyError(
                            f"Module {name} declares version {records[name]['version']}, source has {spec.version}",
                            hint=f"alira add {name}",
                        )
                    origin = (
                        records[name]["source"]
                        if name in records
                        else {"type": "builtin"}
                    )
                    records[name] = {"source": origin}
                lock = await self._resolve(declaration | {"modules": records}, specs)
                if not no_sync:
                    await self._dependencies.install(
                        lock,
                        cwd=self._working_directory,
                        background=background,
                        prune=False,
                    )

    async def install(
        self,
        source: str | None = None,
        *,
        manifest: Path | str | None = None,
        ref: str | None = None,
        no_sync: bool = False,
        background: bool = False,
        repair: bool = False,
    ) -> None:
        """Install one source or source manifest through the shared add operation.

        Exactly one of source and manifest is required. ref applies only to a
        single GitHub source; manifests declare revisions per source. Invalid
        combinations raise ValueError before accessing deployment state. Other
        options have add()'s meanings. This method does not start modules.
        """
        if (source is None) == (manifest is None):
            raise ValueError("Specify either a module source or --manifest FILE")
        if manifest is not None:
            if ref is not None:
                raise ValueError("Set ref per module inside the manifest")
            await self.install_package(
                manifest, no_sync=no_sync, background=background, repair=repair,
            )
            return
        await self.add(
            source, ref=ref, no_sync=no_sync, background=background, repair=repair
        )

    async def install_package(
        self,
        path: Path | str,
        *,
        no_sync: bool = False,
        background: bool = False,
        repair: bool = False,
    ) -> None:
        """Add sources from a package manifest through the same dependency pipeline."""
        await self.add(
            manifest=path, no_sync=no_sync, background=background, repair=repair
        )

    async def remove(
        self,
        *names: str,
        purge: bool = False,
        no_sync: bool = False,
        background: bool = False,
        repair: bool = False,
        confirm_delete: Callable[[Path], bool] | None = None,
    ) -> None:
        """Release declarations and exclusive packages, preserving sources by default.

        Kernel packages and installed project dev dependencies remain protected,
        including dev's transitive dependencies. Retained modules must not require
        a removed name. ``purge`` sends selected sources to the system trash before
        changing packages. If trash fails,
        permanent deletion requires confirm_delete(path) to return True; missing
        or declined confirmation cancels without changing packages. The API does
        not read stdin. Errors restore
        sources and declaration/lock snapshots; package recovery after a package
        operation fails is an explicit sync. Purging a repository containing an
        unselected module is rejected before changing state or packages.
        """
        async with self.transaction():
            ledger = self._dependencies.ledger
            async with ledger.transaction("remove", repair=repair):
                declaration = ledger.read()
                locations = self._locations(declaration["modules"])
                declared_locations = {
                    name: locations[name] for name in declaration["modules"]
                }
                resolved = self._resolve_aliases(
                    names,
                    locations=declared_locations,
                    include_registered=False,
                )
                selected_names = tuple(
                    dict.fromkeys(resolved[name] for name in names)
                )
                selected = set(selected_names)
                unknown = selected - declaration["modules"].keys()
                if unknown:
                    raise DependencyError(
                        f"Modules are not declared: {', '.join(sorted(unknown))}"
                    )
                if purge:
                    directories = {locations[name] for name in selected}
                    for name, directory in locations.items():
                        if name not in selected and any(
                            parent in directories for parent in directory.parents
                        ):
                            raise DependencyError(
                                f"Cannot purge a source containing retained module {name}"
                            )
                retained = {
                    name: record
                    for name, record in declaration["modules"].items()
                    if name not in selected
                }
                for name, record in retained.items():
                    if any(
                        parse_module_requirement(item)[0] in selected
                        for item in record["required-modules"]
                    ):
                        raise DependencyError(
                            f"Retained module {name} requires a removed module"
                        )
                declaration = declaration | {"modules": retained}
                specs = self._specifications(declaration)
                previous = ledger.read_lock()
                with (
                    uninstall_sources(
                        [locations[name] for name in selected_names],
                        confirm_delete=confirm_delete,
                    )
                    if purge
                    else nullcontext()
                ):
                    lock = await self._resolve(declaration, specs)
                    if not no_sync:
                        await self._dependencies.install(
                            lock,
                            cwd=self._working_directory,
                            background=background,
                            prune=False,
                        )
                        old = (
                            set(previous["packages"]) if previous is not None else set()
                        )
                        await self._dependencies.uninstall_packages(
                            old - lock["packages"].keys(),
                            cwd=self._working_directory,
                            background=background,
                        )

    async def uninstall(
        self, *names: str, background: bool = False, repair: bool = False,
        confirm_delete: Callable[[Path], bool] | None = None,
    ) -> None:
        """Remove declarations, packages and sources using ``remove(purge=True)``.

        confirm_delete is remove()'s optional permanent-deletion callback. None
        declines permanent deletion after trash failure; this API never reads stdin.
        """
        await self.remove(
            *names, purge=True, background=background, repair=repair,
            confirm_delete=confirm_delete,
        )

    async def prepare_run(
        self,
        *names: str,
        no_sync: bool = False,
        locked: bool = False,
        frozen: bool = False,
        force_sync: bool = False,
    ) -> None:
        """Prepare the environment before business imports, then release process locks.

        Default launch checks inputs and synchronizes missing packages. ``locked``
        prohibits resolving; ``frozen`` skips freshness checks but still installs
        locked packages. ``no_sync`` skips all dependency reads and mutations.
        A stale journal left by an interrupted operation is restored before launch.
        """
        if no_sync:
            return
        ledger = self._dependencies.ledger

        async def synchronize() -> None:
            await self.sync(
                locked=locked,
                frozen=frozen,
                background=True,
                prune=False,
                repair=True,
            )

        for attempt in range(2):
            if ledger.journal.exists():
                await synchronize()
            before = ledger.snapshot()
            try:
                needs_sync = self._run_needs_sync(names, locked=locked, frozen=frozen)
            except DependencyError:
                if attempt == 0 and (
                    ledger.journal.exists() or ledger.snapshot() != before
                ):
                    continue
                raise
            if ledger.journal.exists() or ledger.snapshot() != before:
                if attempt == 0:
                    continue
                # A second concurrent update converges under the short process lock.
                await synchronize()
                self._run_needs_sync(names, locked=locked, frozen=frozen)
                return
            if force_sync or needs_sync:
                await synchronize()
            return

    def _run_needs_sync(
        self, names: tuple[str, ...], *, locked: bool, frozen: bool
    ) -> bool:
        """Read one dependency-state generation and decide whether launch needs sync."""
        ledger = self._dependencies.ledger
        try:
            lock = ledger.read_lock()
        except DependencyError:
            if locked or frozen:
                raise
            lock = None
        if not frozen:
            declaration = ledger.read()
            unknown = set(names) - declaration["modules"].keys()
            if unknown:
                raise DependencyError(
                    f"Modules are not declared: {', '.join(sorted(unknown))}",
                    hint="alira add " + " ".join(sorted(unknown)),
                )
            try:
                specs = self._specifications(declaration, allow_missing=locked)
                current = lock is not None and self._dependencies.lock_is_current(
                    declaration,
                    specs,
                    lock=lock,
                    allow_missing_sources=locked,
                )
            except DependencyError:
                if locked:
                    raise
                current = False
            if locked and not current:
                raise DependencyError(
                    "Module lock is missing or outdated", hint="alira lock"
                )
        else:
            current = lock is not None
            if lock is not None:
                unknown = set(names) - lock["modules"].keys()
                if unknown:
                    raise DependencyError(
                        f"Modules are not in the frozen lock: {', '.join(sorted(unknown))}"
                    )
        if not current or lock["kernel"] != {
            "version": __version__,
            "python": platform.python_version(),
        }:
            return True
        installed = self._dependencies.installed()
        return any(
            installed.get(name) != item["version"]
            for name, item in lock["packages"].items()
        ) or any(
            not (self._source_directory(name, record["source"]) / "main.py").is_file()
            for name, record in lock["modules"].items()
        )

    async def tree(self, *, locked: bool = False, frozen: bool = False) -> str:
        """Prepare and render dependency ownership without installing packages.

        Default mode refreshes a stale lock; locked checks freshness without
        resolving. frozen reads the existing lock without checking declarations.
        The flags are mutually exclusive. Returns text without printing. Missing
        or invalid locks raise DependencyError; incompatible flags raise ValueError.
        """
        if locked and frozen:
            raise ValueError("locked and frozen are mutually exclusive")
        if not frozen:
            await self.lock(check=locked)
        lock = self._dependencies.ledger.read_lock()
        if lock is None:
            raise DependencyError("Module lock is missing", hint="alira lock")
        lines = []
        for name, record in sorted(lock["modules"].items()):
            lines.append(f"{name} v{record['version']}")
            for dependency in record["required-modules"]:
                lines.append(f"  module: {dependency}")
            for package in record["packages"]:
                lines.append(f"  {package}=={lock['packages'][package]['version']}")
        return "\n".join(lines)

    async def migrate(self) -> None:
        """Convert legacy global records to this deployment's declarations and lock.

        Old records are read only as migration input; source metadata is authoritative.
        Existing pylock artifacts are converted directly after validating legacy
        input fingerprints, retaining versions and hashes without a resolver.
        Existing backups are preserved. Failure restores new state and removes
        backups created by this operation; the original legacy files remain intact.
        """
        legacy = self._home / "modules.json"
        old_lock = self._home / "pylock.toml"
        ledger = self._dependencies.ledger
        if ledger.path.exists() or ledger.lockfile.exists():
            raise DependencyError(
                "Project state already exists; migration is unnecessary"
            )
        try:
            previous = json.loads(legacy.read_text())
            records = previous["modules"]
            artifact = old_lock.read_bytes()
            if previous.get("lock_hash") != hashlib.sha256(artifact).hexdigest():
                raise ValueError("legacy records and pylock.toml do not match")
            tomllib.loads(artifact.decode())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise DependencyError(f"Cannot read legacy module state: {exc}") from exc
        async with self.transaction():
            created_backups = []
            try:
                async with ledger.transaction("migrate"):
                    if ledger.path.exists() or ledger.lockfile.exists():
                        raise DependencyError(
                            "Project state already exists; migration is unnecessary"
                        )
                    specs = self._catalog().select(tuple(records), use_cache=False)
                    declaration = {
                        "format": 2,
                        "requires-kernel": f">={__version__},<4",
                        "modules": {
                            name: self._record(spec, {"type": "builtin"})
                            for name, spec in specs.items()
                        },
                    }
                    lock = self._dependencies.migrate_lock(
                        declaration,
                        specs,
                        records,
                        artifact,
                        legacy_directory=self._home,
                    )
                    ledger.write_declaration(declaration)
                    ledger.write_lock(lock)
                    for path in (legacy, old_lock):
                        backup = path.with_name(path.name + ".v1.bak")
                        content = path.read_bytes()
                        if backup.exists():
                            if backup.read_bytes() != content:
                                raise DependencyError(
                                    f"Migration backup already exists: {backup}"
                                )
                        else:
                            DependencyLedger.atomic_write(backup, content)
                            created_backups.append(backup)

            except BaseException:
                for backup in created_backups:
                    try:
                        backup.unlink(missing_ok=True)
                    except OSError as exc:
                        # The migrate command runs outside the kernel lifecycle;
                        # report directly without starting the shared log writer.
                        print(
                            f"Could not remove migration backup {backup}: {exc}",
                            file=sys.stderr,
                        )
                raise

    async def run(
        self, *names: str, protect_running: bool = False,
        no_sync: bool = False, locked: bool = False, frozen: bool = False,
        force_sync: bool = False,
        module_args: Mapping[str, Sequence[str]] | None = None,
        module_kwargs: Mapping[str, Mapping[str, str | bool]] | None = None,
        preflight: Mapping[str, ModuleMetadata] | None = None,
    ) -> None:
        """Prepare dependencies, discover and start selected modules.

        Args:
            *names: Selected module names and their transitive prerequisites. Empty
                selection starts no business modules, matching CLI run without names.
            protect_running: Allow incremental startup, skipping startup
                hooks of already loaded names. False retains one-load behavior.
            no_sync: Skip dependency preflight, as in prepare_run().
            locked: Require the existing dependency lock to be current.
            frozen: Prepare from existing locked source locations and packages.
            force_sync: Force package synchronization, matching CLI run --sync.
            module_args: Positional strings keyed by selected or prerequisite module
                name. Forwarded to each instance's async startup. Skipped running
                modules do not consume new arguments.
            module_kwargs: Keyword arguments keyed by module name. CLI values remain
                strings, or True for options without values. Startup may return str
                for output after dependency plans, or None for no output.
            preflight: Optional select() result. After deployment, reject any
                changed selection before reimporting its unregistered sources.

        Notes:
            This is the shared CLI and runtime startup path. Dependency preflight
            and discovery finish before invoking module startup hooks. Kernel
            lifecycle and readiness belong to the application; this method does
            not inspect, register, start or stop kernel services. Returns after
            module loading without process signals, exit waits or application logs.
            It never stops, replaces or restarts existing modules. Protection adds
            no compatibility guarantee for their versions; existing dependency
            resolution rules remain in force. Arguments for skipped startups are
            not executed. Failed modules may be retried with protection enabled.

        Raises:
            DependencyError: Dependency preflight fails.
            ModuleLoadError: Discovery, graph or startup arguments are invalid.
            RuntimeError: A repeated unprotected load or any load after stop.
            asyncio.CancelledError: Preparation or startup was cancelled.
        """
        async with self.transaction():
            argument_names = tuple(
                dict.fromkeys((*(module_args or ()), *(module_kwargs or ())))
            )
            resolved = (
                self.resolve_names(*names, *argument_names, frozen=frozen)
                if names else {}
            )
            names = tuple(dict.fromkeys(resolved[name] for name in names))
            module_args = self._resolve_arguments(module_args, resolved)
            module_kwargs = self._resolve_arguments(module_kwargs, resolved)
            await self.prepare_run(
                *names, no_sync=no_sync, locked=locked, frozen=frozen, force_sync=force_sync,
            )
            if names:
                pending_registrations = self._runtime.modules.keys() - self._runtime.loaded
                self.discover(
                    names=names, frozen=frozen, incremental=protect_running, preflight=preflight,
                )
                unknown = set(names) - self.modules.keys()
                if unknown:
                    name = min(unknown)
                    raise ModuleLoadError("Unknown or unavailable module", module=name)
                await self._start_modules(
                    *names, verify_dependencies=False, protect_running=protect_running,
                    module_args=module_args, module_kwargs=module_kwargs,
                    frozen=frozen, pending_registrations=pending_registrations,
                )

    def _resolve_aliases(
        self,
        names: Collection[str],
        *,
        locations: Mapping[str, Path],
        include_registered: bool = True,
    ) -> dict[str, str]:
        """Resolve aliases against explicit source locations."""
        if not names:
            return {}
        return ModuleCatalog(self.modules_dir, locations).resolve_names(
            names,
            registered=self._runtime.declarations if include_registered else None,
            use_cache=False,
        )

    def resolve_names(self, *names: str, frozen: bool = False) -> dict[str, str]:
        """Map startup names and aliases to their canonical module names.

        Registered names and aliases take precedence. For other names, consult
        the deployment sources or, with frozen=True, locked sources. Unknown
        names retain their spelling for select() or run() to diagnose. Reading
        an invalid declaration or conflicting aliases raises DependencyError.
        This does not import entries or change the registry.
        """
        aliases = self._runtime.aliases
        resolved = {name: aliases.get(name, name) for name in names}
        pending = [
            name for name, canonical in resolved.items()
            if canonical not in self._runtime.declarations
        ]
        if not pending:
            return resolved
        if frozen:
            lock = self._dependencies.ledger.read_lock()
            if lock is None:
                return resolved
            locations = self._locations(lock["modules"])
        else:
            locations = self._locations()
        resolved.update(self._resolve_aliases(pending, locations=locations))
        return resolved

    @staticmethod
    def _resolve_arguments(
        arguments: Mapping[str, Sequence[str] | Mapping[str, str | bool]] | None,
        resolved: Mapping[str, str],
    ) -> dict[str, Sequence[str] | Mapping[str, str | bool]]:
        """Key module startup arguments by canonical names after alias resolution."""
        normalized = {}
        for name, value in (arguments or {}).items():
            canonical = resolved.get(name, name)
            if canonical in normalized and (normalized[canonical] or value):
                raise ModuleLoadError(
                    "Arguments supplied more than once for module", module=canonical
                )
            if value or canonical not in normalized:
                normalized[canonical] = value
        return normalized

    async def _start_modules(
        self,
        *names: str,
        verify_dependencies: bool = True,
        protect_running: bool = False,
        frozen: bool = False,
        pending_registrations: set[str] | None = None,
        module_args: Mapping[str, Sequence[str]] | None = None,
        module_kwargs: Mapping[str, Mapping[str, str | bool]] | None = None,
    ) -> None:
        """Execute the internal module startup phase under the manager operation lock.

        Args:
            *names: Registered module names; no names selects every registered module.
            verify_dependencies: Check deployed requirements and installed versions.
                CLI launch already performs this preflight before business imports.
            protect_running: Permit incremental discovery and startup; already loaded
                modules keep their instances and do not execute startup again.
            frozen: Use lock source locations when discovering additional modules.
            pending_registrations: Unstarted registrations preceding this discovery.
                Their installed package graph may have changed since registration.
            module_args: Positional string arguments keyed by selected or prerequisite
                module name. The instance's async startup receives these arguments
                directly. Omitted modules receive no arguments. Startup may return
                str for deferred output or None for no output.
            module_kwargs: Keyword arguments keyed by selected or prerequisite module
                name, forwarded as **kwargs. CLI option values are strings; options
                without a value are True. Python callers supply already parsed keys.

        Raises:
            ModuleLoadError: A module or prerequisite is unknown, the graph cycles,
                or arguments target an unselected module.
            DependencyError: Recorded requirements changed, a package version is wrong
                or missing, or explicit dependency installation fails.
            RuntimeError: Runtime modules have already been started in this process.
            asyncio.CancelledError: Loading was cancelled; partial startup is cleaned up.

        Notes:
            Named loads discover their prerequisites before importing entries.
            Without protection the application loads only once. Protected calls
            load additional modules until stop; calls after stop are rejected.
            Independent startups run concurrently and dependents
            wait for readiness.
            Startup must finish before dependents start; argument errors follow
            the same failure cleanup policy as other startup exceptions.
            Startup failure skips dependent modules while independent branches finish.
            Each startup exception is logged immediately by the kernel and does not
            propagate to the application. Successful modules remain running.
            Dependency paths and their results are printed together after startup tasks
            finish; these display plans do not control scheduling.
            Startup return strings print after the plans in graph traversal order,
            independently of task completion order; None produces no output.
            Failed startup attempts are cleaned up immediately; successful modules
            are closed by stop at application exit. Cleanup errors are logged
            without retries. This method does not start the kernel's other
            lifecycle services on its own.
        """
        async with self.transaction():
            if names:
                argument_names = tuple(
                    dict.fromkeys(
                        (*(module_args or ()), *(module_kwargs or ()))
                    )
                )
                resolved = self.resolve_names(*names, *argument_names, frozen=frozen)
                names = tuple(dict.fromkeys(resolved[name] for name in names))
                module_args = self._resolve_arguments(module_args, resolved)
                module_kwargs = self._resolve_arguments(module_kwargs, resolved)
            if pending_registrations is None:
                pending_registrations = self._runtime.modules.keys() - self._runtime.loaded
            if (protect_running or not self._runtime.discovered) and (
                not self.modules or any(name not in self.modules for name in names)
            ):
                self.discover(
                    names=names or None, frozen=frozen, incremental=protect_running,
                )
            graph = self._runtime.graph(names or self._runtime.modules.keys())
            arguments = module_args or {}
            keywords = module_kwargs or {}
            for name in arguments.keys() | keywords.keys():
                if name not in graph:
                    raise ModuleLoadError(
                        "Arguments target an unselected module", module=name
                    )
            if verify_dependencies:
                requirements = {
                    name: self._runtime.modules[name].requirements
                    for name in graph if self._runtime.modules[name].requirements
                    and not (protect_running and name in self._runtime.loaded)
                }
                if requirements:
                    self._dependencies.restore()
                    installed = self._dependencies.installed()
                    for name in sorted(requirements):
                        self._dependencies.verify(name, requirements[name], installed)
            # Discovery already resolved new registrations against this environment.
            refresh = pending_registrations.intersection(graph)
            if refresh:
                self._acquire_module_packages([self._runtime.modules[name] for name in refresh])
            await self._runtime.start(
                graph, arguments, keywords, protect_running=protect_running,
            )

    async def stop(self) -> None:
        """Close runtime modules once in reverse startup order at application exit.

        Returns:
            None after successful cleanup. The registry, source files, installed Python
            packages, deployment claims and runtime package references are preserved.

        Raises:
            asyncio.CancelledError: Application shutdown was interrupted.

        Notes:
            Ordinary shutdown errors are logged immediately and do not stop cleanup of
            other modules. Use unload() for targeted runtime removal before stop().
        """
        async with self.transaction():
            await self._runtime.stop()


module_manager = ModuleManager()
