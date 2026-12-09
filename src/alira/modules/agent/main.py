"""Declaration and lifecycle for agent request handling."""

from alira._version import __version__
from alira.kernel.module.base_module import BaseModule


class AgentModule(BaseModule):
    def __init__(self):
        super().__init__(
            name="agent", version=__version__, description="Alira agent service",
            required_modules=["database"],
        )
        self._runtime = None

    async def startup(self) -> None:
        """Register generation requests after database context listeners are ready."""
        from alira.modules.agent.src.agent_host import AgentHost

        self._runtime = AgentHost()
        self._runtime.start()

    async def shutdown(self) -> None:
        """Unregister generation requests before the database module is closed."""
        if self._runtime is not None:
            self._runtime.stop()
            self._runtime = None


module = AgentModule()
