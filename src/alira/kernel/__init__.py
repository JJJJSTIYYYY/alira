"""Kernel lifecycle services and module management APIs."""

from alira.kernel.comlink import ComlinkBus, bus
from alira.kernel.lifespan import (
    AutoInit,
    LifecycleService,
    ResourceCleaner,
    auto_init,
    resource_cleaner,
)
from alira.kernel.module import (
    BaseModule,
    DependencyError,
    DependencyInfo,
    ModuleLoadError,
    ModuleManager,
    ModuleMetadataManager,
    ModuleStatus,
    ModuleUnloadPlan,
    RuntimePackageInfo,
    UnloadedModule,
    module_manager,
    module_metadata_manager,
)

__all__ = [
    "AutoInit",
    "BaseModule",
    "ComlinkBus",
    "DependencyError",
    "DependencyInfo",
    "LifecycleService",
    "ModuleLoadError",
    "ModuleManager",
    "ModuleMetadataManager",
    "ModuleStatus",
    "ModuleUnloadPlan",
    "ResourceCleaner",
    "RuntimePackageInfo",
    "UnloadedModule",
    "auto_init",
    "bus",
    "module_manager",
    "module_metadata_manager",
    "resource_cleaner",
]
