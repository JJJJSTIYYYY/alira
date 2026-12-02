"""Module declarations and application lifecycle hooks."""

from pathlib import Path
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


class BaseModule:
    """Declarative module metadata and asynchronous runtime hooks.

    Create exactly one initialized instance in a module's ``main.py``. Its name
    identifies its registered Python package. Constructors declare metadata only;
    defer business imports, event subscriptions and resource allocation to
    ``startup``. Override ``health`` to report the module's runtime health.
    ModuleManager owns source and Python dependency installation.

    Attributes:
        name: Module identifier used in dependency declarations and CLI commands.
        version: Module version supplied by its author.
        description: Human-readable purpose of the module.
        required_modules: Module requirements such as "agent>=1.0,<2.0".
        required_kernel: Kernel version constraint, default ">=3.0.0".
        requirements_txt: Explicit requirements path, or None for automatic lookup.
        author: Optional author attribution.
    """

    _initialized: bool = False

    def __init__(
        self,
        name: str,
        version: str,
        *,
        description: str = "",
        required_modules: list[str] | None = None,
        required_kernel: str = ">=3.0.0",
        requirements_txt: str | Path | None = None,
        author: str | None = None,
    ):
        """Store metadata and mark the declaration initialized.

        Args:
            name: Module name, a valid Python identifier independent of the repository name.
            version: Module version string.
            description: Optional human-readable description.
            required_kernel: PEP 440 kernel version constraint, default ">=3.0.0".
                Validated during dependency resolution before any startup hook.
            required_modules: Module names with optional PEP 440 version constraints.
                None or an empty list means no prerequisites. A nonempty list is stored
                by reference; callers should not mutate it while modules are running.
            requirements_txt: Absolute path or path relative to this module's directory.
                None selects ``requirements.txt`` beside ``main.py``; absence of that
                default file means no Python requirements. An explicit missing file
                fails when the manager resolves or loads the module.
            author: Optional author attribution.

        Notes:
            This constructor performs no imports, dependency resolution or file I/O.
            Metadata is validated by discovery and deployment boundaries. For static
            CLI inspection, declare names, prerequisites and requirements paths as
            literals or supported top-level constants; use a string for an explicit
            requirements path in ``main.py``.
        """
        self.name = name
        self.version = version
        self.description = description
        self.required_modules = [] if required_modules is None else required_modules
        self.required_kernel = required_kernel
        self.requirements_txt = requirements_txt
        self.author = author
        self._initialized = True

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
