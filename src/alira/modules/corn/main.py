"""Module declaration and lifecycle hooks."""

from alira.kernel.module import BaseModule, ModuleStatus


class Module(BaseModule):
    async def startup(self, *args: str, **kwargs: str | bool) -> str | None:
        """Import business code and acquire module resources here."""

    async def shutdown(self) -> None:
        """Release resources, including those acquired during partial startup."""

    async def health(self) -> ModuleStatus:
        """Inspect owned resources and report the module's current health here."""
        return await super().health()
