"""Declaration and lifecycle for the built-in database module."""

from alira._version import __version__
from alira.kernel.comlink import bus
from alira.kernel.module import BaseModule, ModuleStatus


class DatabaseModule(BaseModule):
    """Own database event registration and storage through the module lifecycle."""

    def __init__(self):
        super().__init__(
            name="database",
            version=__version__,
            description="Alira database service",
            required_modules=[],
            required_kernel=">=3.0.0",
            author="JJJJSTIYYYY",
        )
        self._runtime = None

    async def startup(self) -> None:
        """Start storage and register foreground database event handlers.

        Business imports and resource allocation begin here. Startup errors and
        cancellation propagate; the module manager then calls shutdown to finish
        cleanup of any partially acquired resources.
        """
        if self._runtime is not None and self._runtime.is_running:
            return
        from alira.modules.database.src.database_host import DatabaseHost

        self._runtime = DatabaseHost()
        await self._runtime.start()
        bus.handle(self._runtime)

    async def shutdown(self) -> None:
        """Unregister handlers, drain requests, then close services and their thread."""
        if self._runtime is not None:
            await bus.aunhandle(self._runtime)
            await self._runtime.stop()
            self._runtime = None

    async def health(self) -> ModuleStatus:
        """Report store-thread readiness without starting it or issuing SQL.

        Before startup, during shutdown, and after shutdown or a startup failure,
        report unhealthy. A healthy result means the owned thread has finished
        startup and is accepting requests; it does not probe database contents.
        """
        if (
            self._runtime is None or not self._runtime.is_running
            or not bus.is_registered(self._runtime.handle_query)
        ):
            return {"health": False, "message": "Database service is not ready."}
        return {"health": True, "message": ""}


module = DatabaseModule()
