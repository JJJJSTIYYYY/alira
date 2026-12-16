"""Kernel lifecycle services and module management APIs."""

from alira.kernel.comlink import ComlinkBus, bus
from alira.kernel.initialize import lifespan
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
    "ResourceCleaner",
    "auto_init",
    "bus",
    "lifespan",
    "module_manager",
    "module_metadata_manager",
    "resource_cleaner",
]
