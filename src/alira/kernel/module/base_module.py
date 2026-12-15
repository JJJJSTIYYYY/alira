"""Module declarations and application lifecycle hooks."""

from dataclasses import KW_ONLY, dataclass, field
from typing import TypedDict


class ModuleStatus(TypedDict):
    """Health report returned by a module's health hook.

    Attributes:
        health: True when the module is healthy; False otherwise.
            The base hook reports False because it performs no runtime checks.
        message: Human-readable explanation, or an empty string when unnecessary.
    """

    health: bool
    message: str


@dataclass(eq=False)
class ModuleMetadata:
    """Fields shared by module.yaml declarations and runtime instances.

    Name and version identify the module. required_modules contains Alira
    identifiers with optional PEP 440 constraints. required_kernel constrains
    the kernel version. requirements lists Python distribution requirements.
    Description and contact fields are for module authors and consumers.
    """

    name: str
    version: str
    _: KW_ONLY
    description: str = ""
    required_modules: list[str] = field(default_factory=list)
    required_kernel: str = ">=3.0.0"
    requirements: list[str] = field(default_factory=list)
    author: str | None = None
    email: str | None = None
    repository: str | None = None
    issue: str | None = None


class BaseModule(ModuleMetadata):
    """Lifecycle hooks for one kernel-created module.

    Define one subclass in main.py and inherit the metadata constructor. The
    kernel reads module.yaml before importing entries and supplies its fields
    as keyword arguments. No module-level instance is needed. For example,
    BaseModule("demo", "1.0", requirements=["httpx>=0.28"]) creates a manual
    instance without reading files, installing packages or starting services.

    Put business imports, resource acquisition and subscriptions in startup.
    Override shutdown to release them and health to report readiness.
    """

    async def startup(self) -> None:
        """Acquire runtime resources and return once the module is ready.

        The manager calls this hook after prerequisite modules are ready and Python
        dependencies have been verified. Independent modules may start concurrently.
        The default implementation does nothing. Override it to import business code,
        register event handlers and start services.

        Returns:
            None. Successful completion marks the module loaded.

        Raises:
            Exception: A startup failure, caught and logged immediately by the kernel.
                Dependents are skipped; prerequisites and unrelated modules keep
                running. An ImportError is logged as ModuleLoadError with a repair hint.

        Notes:
            Record acquired resources incrementally: shutdown may be called after
            this hook fails or is cancelled before completion.
        """

    async def shutdown(self) -> None:
        """Release resources acquired during complete or partial startup.

        Unregister event subscriptions, stop tasks and close resources owned by this
        module. Dependents are stopped first. The default implementation does nothing.

        Returns:
            None when cleanup has completed.

        Raises:
            Exception: Cleanup failed. The kernel logs the error immediately and
                continues closing other modules without retrying this hook.

        Notes:
            Support cleanup of partially initialized state after startup fails or is
            cancelled. The kernel invokes this hook once for each startup attempt.
            Shutdown does not uninstall Python dependencies or clear import caches.
        """

    async def health(self) -> ModuleStatus:
        """Report current module health without starting or stopping resources.

        Override this asynchronous hook to inspect resources owned by the module.
        It may be called before startup or after shutdown, so account for resources
        that have not been acquired or have already been released.

        Returns:
            A ModuleStatus containing a health flag and explanatory message.
            The base implementation returns False with a message indicating
            that no health check is implemented; it does not infer health from
            registration or lifecycle state.

        Raises:
            Exception: A failure raised by an overriding health check, propagated
                to the caller without translation. Callers own timeout policy.

        Notes:
            ModuleManager does not invoke this hook automatically. It does not
            start services, register subscriptions or change module lifecycle state.

        Example:
            status = await module.health()
            print(status["health"], status["message"])
        """
        return {"health": False, "message": "Health check is not implemented."}
