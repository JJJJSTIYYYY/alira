"""Resolve registered module packages without moving their source directories."""

import importlib.abc
import importlib.machinery
import importlib.util
import sys
from collections.abc import Mapping
from pathlib import Path

from alira.kernel.module.dependencies.types import ModuleLoadError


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
        """Release this finder's import hook after an unsuccessful discovery."""
        sys.meta_path.remove(self)
