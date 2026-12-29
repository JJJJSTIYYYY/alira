"""Snapshot installed dependency ownership and retire exclusive Python imports."""

import csv
import io
import sys
from collections.abc import Collection, Mapping
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.metadata import Distribution
from itertools import chain
from pathlib import Path
from types import ModuleType

from alira.kernel.module.dependencies.environment import (
    development_packages,
    installed_distributions,
    kernel_packages,
    package_closure,
)
from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.metadata import ModuleMetadata
from alira.kernel.module.runtime.imports import discard_imports
from alira.shared.logger import logger

# Keep RECORD's install root and relative filename to compare ownership across
# installations even when the original distribution is no longer present.
type SourceFile = tuple[Path, str]


def _source_files(
    installed: Mapping[str, Distribution], candidates: set[str], directory: Path,
    *, previous: Mapping[str, frozenset[SourceFile]] | None = None,
) -> dict[str, frozenset[SourceFile]]:
    """Keep exclusive pure Python sources, rechecking old claims on release.

    A changed RECORD can disqualify a previously owned path, but cannot add a
    new release candidate. A removed RECORD leaves the historical claim intact.
    """
    try:
        candidates.difference_update(kernel_packages(installed))
        candidates.difference_update(development_packages(directory, installed))
    except (KeyError, DependencyError, OSError) as exc:
        logger.warning(f"Cannot verify protected Python packages: {exc}")
        return {}
    if not candidates:
        return {}
    sources = {name: set() for name in candidates}
    claims: dict[Path, dict[str, str | None]] = {}
    if previous is not None:
        for name in candidates:
            for root, filename in previous[name]:
                paths = claims.setdefault(root, {})
                if paths.setdefault(filename, name) != name:
                    paths[filename] = None
    native = tuple(EXTENSION_SUFFIXES)
    # Collect candidate paths first, then exclude overlapping claims without
    # retaining an index of every unrelated distribution in the interpreter.
    for name in chain(candidates & installed.keys(), installed.keys() - candidates):
        dist = installed[name]
        root = dist.locate_file("")
        if not isinstance(root, Path) or (name not in candidates and root not in claims):
            continue
        try:
            record = dist.read_text("RECORD")
            if not record:
                continue
            rows = csv.reader(io.StringIO(record))
            if name not in candidates:
                for row in rows:
                    if row:
                        claims[root].pop(row[0], None)
                continue
            paths = claims.setdefault(root, {})
            for row in rows:
                if not row:
                    continue
                path = row[0]
                if path.endswith(native):
                    sources.pop(name, None)
                elif (
                    path.endswith(".py")
                    and (previous is None or path in paths)
                    and paths.setdefault(path, name) != name
                ):
                    paths[path] = None
        except (OSError, UnicodeError, csv.Error) as exc:
            logger.warning(f"Cannot verify Python file ownership for {name}: {exc}")
            return {}
    for root, paths in claims.items():
        for filename, name in paths.items():
            if name in sources:
                path = Path(filename)
                if not path.anchor and ".." not in path.parts:
                    sources[name].add((root, filename))
    return {name: frozenset(paths) for name, paths in sources.items()}


def resolve_packages(
    modules: Collection[ModuleMetadata], *, directory: Path,
) -> dict[str, dict[str, frozenset[SourceFile]]]:
    """Prepare complete per-module closures and count missing leaves without imports."""
    if not any(module.requirements for module in modules):
        return {module.name: {} for module in modules}
    installed, _ = installed_distributions()
    closures = {}
    candidates = set()
    for module in modules:
        try:
            names = package_closure(module.requirements, installed)
        except DependencyError as exc:
            raise DependencyError(str(exc), module=module.name) from exc
        closures[module.name] = names
        candidates.update(names)
    candidates.intersection_update(installed)
    files = _source_files(installed, candidates, directory) if candidates else {}
    return {
        module: {name: files.get(name, frozenset()) for name in names}
        for module, names in closures.items()
    }


def discard_packages(
    packages: Mapping[str, frozenset[SourceFile]], *, directory: Path,
) -> None:
    """Forget only matching imports whose earlier claims are still exclusive."""
    paths = {str(root / path) for files in packages.values() for root, path in files}
    if not paths:
        return
    imports = {}
    for name, module in sys.modules.copy().items():
        # Accessing attributes of a lazy module can execute its code.
        if type(module) is not ModuleType:
            continue
        origin = vars(module).get("__file__")
        if (
            isinstance(origin, str) and origin in paths
            and name.partition(".")[0] not in sys.stdlib_module_names
        ):
            imports[name] = origin
    if not imports:
        return
    # The package may have been replaced, or a new distribution can now claim
    # the same file. A metadata read failure must not undo a completed unload.
    try:
        installed, _ = installed_distributions()
    except (OSError, UnicodeError) as exc:
        logger.warning(f"Cannot verify installed Python packages: {exc}")
        return
    candidates = {name for name, files in packages.items() if files}
    files = _source_files(installed, candidates, directory, previous=packages)
    safe = {str(root / path) for sources in files.values() for root, path in sources}
    discard_imports({name for name, origin in imports.items() if origin in safe})
