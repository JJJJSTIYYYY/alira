"""Kernel service ownership and registration order."""

from alira.kernel.comlink import bus
from alira.kernel.lifespan import auto_init, resource_cleaner
from alira.kernel.module import module_manager
from alira.shared.computer import computer
from alira.shared.logger import logger


def initialize() -> None:
    """Register kernel-owned singletons in their required startup order.

    Registers Logger, Computer, ComlinkBus, ResourceCleaner and ModuleManager.
    Registration is idempotent by service identity and does not invoke start hooks.
    The application owns this assembly and the kernel lifetime. ModuleManager.run()
    only prepares and starts business modules.
    """
    for service in (logger, computer, bus, resource_cleaner, module_manager):
        auto_init.register(service)
