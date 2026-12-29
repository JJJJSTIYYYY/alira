"""Register in-process module controls after the kernel starts."""

from alira.kernel import BaseModule, ModuleStatus, bus, module_manager


class Module(BaseModule):
    _host = None

    async def startup(self, *args: str, **kwargs: str | bool) -> None:
        """Register the control handler without re-entering module management."""
        from .src.host import HotreloadHost

        self._host = HotreloadHost(module_manager)
        bus.handle(self._host)

    async def shutdown(self) -> None:
        """Stop accepting work and cancel requests still waiting for the manager."""
        if self._host is not None:
            await bus.aunhandle(self._host)
            await self._host.stop()
            self._host = None

    async def health(self) -> ModuleStatus:
        """Report whether the control handler is registered."""
        ready = self._host is not None and bus.is_registered(self._host.submit)
        return {"health": ready, "message": "" if ready else "Module control is not ready."}
