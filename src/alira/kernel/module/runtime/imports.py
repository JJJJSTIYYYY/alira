"""Resolve registered module packages without moving their source directories."""

import importlib.abc
import importlib.machinery
import importlib.util
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from traceback import walk_tb
from types import ModuleType

from alira.kernel.module.dependencies.types import ModuleLoadError
from alira.shared.logger import logger


def _discard_bytecode(spec: object) -> None:
    """Prevent a same-size edit in the same second from reusing stale bytecode."""
    if not isinstance(spec, importlib.machinery.ModuleSpec) or not isinstance(
        spec.loader, importlib.machinery.SourceFileLoader,
    ):
        return
    source = spec.loader.path
    try:
        Path(importlib.util.cache_from_source(source)).unlink(missing_ok=True)
    except (OSError, NotImplementedError) as exc:
        logger.warning(f"Could not invalidate bytecode for {source}: {exc}")


def discard_failed_bytecode(error: BaseException, package: str, names: Collection[str]) -> None:
    """Use import frames to invalidate caches for modules Python has already removed."""
    prefix = package + "."
    for frame, _ in walk_tb(error.__traceback__):
        if frame.f_code.co_name != "<module>":
            continue
        name = frame.f_globals.get("__name__", "")
        if (
            name.startswith(prefix) and name[len(prefix):].partition(".")[0] in names
            and name not in sys.modules
        ):
            _discard_bytecode(frame.f_globals.get("__spec__"))


def discard_imports(names: Collection[str]) -> None:
    """Drop exact import keys and their parent bindings, children first."""
    for name in sorted(names, key=len, reverse=True):
        module = sys.modules.pop(name, None)
        if module is None:
            continue
        parent, _, attr = name.rpartition(".")
        package = sys.modules.get(parent)
        if isinstance(package, ModuleType):
            bindings = ModuleType.__getattribute__(package, "__dict__")
            if bindings.get(attr) is module:
                del bindings[attr]
        if isinstance(module, ModuleType):
            _discard_bytecode(ModuleType.__getattribute__(module, "__dict__").get("__spec__"))


def module_imports(package: str, names: Collection[str]) -> set[str]:
    """Collect imports below the selected Alira module namespaces only."""
    prefix = package + "."
    return {
        key for key in tuple(sys.modules)
        if key.startswith(prefix) and key[len(prefix):].partition(".")[0] in names
    }


class ModuleFinder(importlib.abc.MetaPathFinder):
    """Map module package names to source roots; Python resolves their children."""

    def __init__(self, package: str, locations: Mapping[str, Path]):
        self.locations = {
            f"{package}.{name}": directory for name, directory in locations.items()
        }

    def find_spec(self, fullname, path=None, target=None):
        directory = self.locations.get(fullname)
        if directory is None:
            return None
        initializer = directory / "__init__.py"
        if initializer.is_file():
            return importlib.util.spec_from_file_location(
                fullname, initializer, submodule_search_locations=[str(directory)]
            )
        spec = importlib.machinery.ModuleSpec(fullname, loader=None, is_package=True)
        spec.submodule_search_locations = [str(directory)]
        return spec

    def install(self) -> None:
        """Expose locations, rejecting packages already imported from other roots."""
        for fullname, directory in self.locations.items():
            imported = sys.modules.get(fullname)
            if imported is not None and tuple(
                Path(path).resolve() for path in getattr(imported, "__path__", ())
            ) != (directory.resolve(),):
                raise ModuleLoadError(
                    f"Module package {fullname} is already imported from another directory"
                )
        sys.meta_path.insert(0, self)

    def uninstall(self) -> None:
        """Remove this finder when discovery fails or its mapping is retired."""
        sys.meta_path.remove(self)
