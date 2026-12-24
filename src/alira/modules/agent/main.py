"""Declaration and lifecycle for agent request handling."""

from alira.kernel.comlink import bus
from alira.kernel.module.base_module import BaseModule


class AgentModule(BaseModule):
    _runtime = None

    async def startup(self, *args: str, **kwargs: str | bool) -> str | None:
        """Register generation requests after database context listeners are ready."""
        if self._runtime is not None and self._runtime.is_running:
            return
        from alira.modules.agent.src.agent_host import AgentHost

        self._runtime = AgentHost()
        await self._runtime.start()
        bus.handle(self._runtime)

    async def shutdown(self) -> None:
        """Unregister and drain generation requests before database shutdown."""
        if self._runtime is not None:
            await bus.aunhandle(self._runtime)
            await self._runtime.stop()
            self._runtime = None
