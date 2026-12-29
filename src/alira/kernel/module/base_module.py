"""Module declarations and application lifecycle hooks."""

from typing import TypedDict

from alira.kernel.module.metadata import ModuleMetadata


class ModuleStatus(TypedDict):
    """Health report returned by a module's health hook.

    Attributes:
        health: True when the module is healthy; False otherwise.
            The base hook reports False because it performs no runtime checks.
        message: Human-readable explanation, or an empty string when unnecessary.
    """

    health: bool
    message: str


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

    async def startup(self, *args: str, **kwargs: str | bool) -> str | None:
        """Acquire runtime resources and return once the module is ready.

        The manager calls this hook after prerequisite modules are ready and Python
        dependencies have been verified. Independent modules may start concurrently.
        The default implementation does nothing. Override it to import business code,
        register event handlers and start services.

        Args:
            *args: Module positional startup arguments. CLI values remain strings.
            **kwargs: Module keyword arguments. CLI values are strings or True for
                options without values. Callers own conversion and dispatch.

        Returns:
            Optional text printed after all startup tasks and dependency plans,
            in graph order. None produces no output; an empty string prints a blank
            line. The module becomes loaded after this hook completes successfully,
            before dependents start. Overrides must be async and return str or None.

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
            Exception: Global shutdown logs the failure and continues. A targeted
                unload stops at this hook and retains the batch for retry.

        Notes:
            Support cleanup of partially initialized state after startup fails or is
            cancelled. A failed shutdown may be retried after partial cleanup.
            A completed hook is skipped when retrying the same unload.
            The manager retires imports only after the entire batch closes.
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
