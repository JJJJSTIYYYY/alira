"""Module declarations, dependency contracts and the public module manager."""

from alira.kernel.module.base_module import BaseModule, ModuleStatus
from alira.kernel.module.dependencies import (
    DependencyError,
    DependencyInfo,
    ModuleLoadError,
)
from alira.kernel.module.metadata import (
    ModuleMetadata,
    ModuleMetadataManager,
    ModuleSpec,
    module_metadata_manager,
)
from alira.kernel.module.module_manager import (
    ModuleManager,
    ModuleUnloadPlan,
    RuntimePackageInfo,
    module_manager,
)
from alira.kernel.module.runtime.lifecycle import UnloadedModule

__all__ = [
    "BaseModule",
    "DependencyError",
    "DependencyInfo",
    "ModuleLoadError",
    "ModuleManager",
    "ModuleMetadata",
    "ModuleMetadataManager",
    "ModuleSpec",
    "ModuleStatus",
    "ModuleUnloadPlan",
    "RuntimePackageInfo",
    "UnloadedModule",
    "module_manager",
    "module_metadata_manager",
]
