"""Launch the application kernel and own its process signal handlers."""

import asyncio
import signal
from collections.abc import Mapping, Sequence

from alira.kernel.initialize import lifespan
from alira.kernel.module import ModuleManager
from alira.shared.application.config import ALIRA_HOME
from alira.shared.application.version import print_logo
from alira.shared.logger import logger


async def run_application(
    manager: ModuleManager,
    modules: Sequence[str],
    *,
    module_args: Mapping[str, Sequence[str]] | None = None,
    module_kwargs: Mapping[str, Mapping[str, str | bool]] | None = None,
) -> None:
    """Start the kernel, load selected modules, and wait for process shutdown.

    Args:
        manager: Module manager prepared by CLI dependency preflight and discovery.
        modules: Selected names; an empty selection runs only kernel services.
        module_args: Positional arguments keyed by module name, forwarded to module_entry
            after that module's startup. Missing names receive no arguments.
        module_kwargs: Keyword arguments keyed by module name, forwarded as **kwargs.

    SIGTERM requests exit after module loading finishes. Cancellation propagates
    through the kernel lifespan, which closes module resources. The process signal
    handler is removed even if startup or shutdown fails.
    """
    print_logo()
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stopped.set)
    try:
        async with lifespan():
            logger.info(f"Alira directory: {ALIRA_HOME}")
            if modules:
                await manager.load(
                    *modules,
                    verify_dependencies=False,
                    module_args=module_args,
                    module_kwargs=module_kwargs,
                )
            await stopped.wait()
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
