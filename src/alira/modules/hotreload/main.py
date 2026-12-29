"""Own the local control listener and the in-process hotreload handler."""

from alira.kernel import BaseModule, ModuleStatus, bus, module_manager


class Module(BaseModule):
    _host = None
    _server = None

    async def startup(self, *targets: str) -> str:
        """Register the control handler without re-entering module management."""
        from .src.host import HotreloadHost
        from .src.server import ControlServer

        self._host = HotreloadHost(module_manager)
        bus.handle(self._host)
        self._server = ControlServer()
        return await self._server.start(targets)

    async def shutdown(self) -> None:
        """Stop accepting work and cancel requests still waiting for the manager."""
        try:
            if self._server is not None:
                await self._server.stop()
                self._server = None
        finally:
            if self._host is not None:
                await bus.aunhandle(self._host)
                await self._host.stop()
                self._host = None

    async def health(self) -> ModuleStatus:
        """Require both the loopback listener and the in-process control handler."""
        ready = (
            self._server is not None and self._server.serving
            and bus.is_registered(self._host.submit)
        )
        return {"health": ready, "message": "" if ready else "Module control is not ready."}
