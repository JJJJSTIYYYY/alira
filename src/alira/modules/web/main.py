"""Declaration-only entry point for the web module."""

from alira.kernel.module.base_module import BaseModule


class WebModule(BaseModule):
    _runtime = None

    async def startup(self, *args: str, **kwargs: str | bool) -> str | None:
        from alira.modules.web.src.runtime import WebRuntime

        self._runtime = WebRuntime()
        await self._runtime.start()

    async def shutdown(self) -> None:
        if self._runtime is not None:
            await self._runtime.stop()
            self._runtime = None
