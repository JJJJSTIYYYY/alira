"""CLI signal handling and process lifetime around the shared runtime run API."""

import asyncio
import signal
from collections.abc import Mapping, Sequence

from alira.kernel.initialize import initialize
from alira.kernel.lifespan import auto_init
from alira.kernel.module import module_manager
from alira.shared.application import config
from alira.shared.application.version import print_logo
from alira.shared.logger import logger


async def run_application(
    modules: Sequence[str],
    *,
    module_args: Mapping[str, Sequence[str]] | None = None,
    module_kwargs: Mapping[str, Mapping[str, str | bool]] | None = None,
    protect_running: bool = False,
    no_sync: bool = False,
    locked: bool = False,
    frozen: bool = False,
    force_sync: bool = False,
) -> None:
    """Own the kernel lifetime around the shared module run interface.

    Start or reuse kernel services before forwarding modules and keyword options
    unchanged to module_manager.run(). Module preflight, discovery and startup
    remain in that interface; it never starts or stops kernel services itself.
    SIGTERM requests exit after loading finishes; cancellation also enters the
    final cleanup. The CLI owns the global kernel lifetime and signal handler.
    Runtime callers use module_manager.run() inside an existing application
    lifetime, without this process wait.
    """
    print_logo()
    logger.info(f"Alira directory: {config.ALIRA_HOME}")
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stopped.set)
    try:
        if not auto_init.started:
            initialize()
        await auto_init.start()
        await module_manager.run(
            *modules, module_args=module_args, module_kwargs=module_kwargs,
            protect_running=protect_running, no_sync=no_sync,
            locked=locked, frozen=frozen, force_sync=force_sync,
        )
        await stopped.wait()
    finally:
        try:
            if auto_init.active:
                await auto_init.stop()
        finally:
            loop.remove_signal_handler(signal.SIGTERM)
