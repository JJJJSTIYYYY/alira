"""Ordered lifecycle management for application-owned services."""

import asyncio
from typing import ClassVar, Literal, Protocol

from alira.shared.logger import logger


class LifecycleService(Protocol):
    """Structural contract for a kernel-owned asynchronous service.

    Implement start and stop without arguments. Start returns when the service
    is ready; stop releases complete or partially acquired resources. Stop must
    also tolerate a registered service whose startup was never attempted.
    """

    async def start(self) -> None:
        """Acquire service resources and return when ready; propagate startup failures."""
        ...

    async def stop(self) -> None:
        """Release service resources, including partial or unattempted startup."""
        ...


class AutoInit:
    """Process-wide ordered lifecycle registry for application services.

    Services start once in registration order and stop in reverse order. Startup
    failures are logged and propagated; start() cleans its failed initial attempt
    before returning. Shutdown logs individual failures and continues closing services.
    The lifecycle status moves from idle through starting, running and stopping to
    stopped; transition_to() rejects any other transition.

    Use auto_init rather than constructing independent production registries.
    Construction and registration do not invoke lifecycle hooks.
    """

    _instance = None
    _valid_transitions: ClassVar[dict[str, list[str]]] = {
        "idle": ["starting"],
        "starting": ["running", "stopping"],
        "running": ["stopping"],
        "stopping": ["stopped"],
        "stopped": [],
    }

    status: Literal["idle", "starting", "running", "stopping", "stopped"] = "idle"

    def __new__(cls):
        """Return the process registry singleton without replacing an existing instance."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self):
        """Initialize the service list and lifecycle state once."""
        if getattr(self, "_initialized", False):
            return

        self._services: list[LifecycleService] = []
        self.status = "idle"
        self._lock = asyncio.Lock()
        self._initialized = True

    @classmethod
    def _new_for_tests(cls):
        """Create an isolated registry without replacing the process singleton."""
        registry = object.__new__(cls)
        registry.__init__()
        return registry

    @property
    def idle(self) -> bool:
        """Whether startup has not been attempted."""
        return self.status == "idle"

    @property
    def starting(self) -> bool:
        """Whether service startup hooks are currently running."""
        return self.status == "starting"

    @property
    def running(self) -> bool:
        """Whether all startup hooks finished and shutdown has not begun.

        False during initial startup, after startup failure or cancellation, and
        during or after shutdown. Readiness does not permit restarting a registry
        whose one startup attempt has already ended.
        """
        return self.status == "running"

    @property
    def stopping(self) -> bool:
        """Whether shutdown hooks are currently running or awaiting retry."""
        return self.status == "stopping"

    @property
    def stopped(self) -> bool:
        """Whether shutdown completed and restart is permanently rejected."""
        return self.status == "stopped"

    @property
    def started(self) -> bool:
        """Whether this registry has ever attempted startup.

        Becomes True before the first service startup hook. It remains True after
        startup failure, cancellation and shutdown; use running for readiness.
        """
        return not self.idle

    @property
    def active(self) -> bool:
        """Whether attempted startup leaves registered services awaiting shutdown.

        Unlike running, this remains True after an interrupted startup or shutdown
        while registered services still await their stop hooks. Merely registering
        services before the initial startup creates no cleanup obligation here.
        Each service is removed before its stop hook; this does not promise retry
        of a hook already entered when cleanup was cancelled.
        """
        return self.started and bool(self._services)

    def transition_to(
        self,
        new_status: Literal["idle", "starting", "running", "stopping", "stopped"],
    ) -> None:
        """Move to a valid lifecycle status.

        Raises:
            RuntimeError: The requested transition is not part of the lifecycle.
        """
        if new_status not in self._valid_transitions[self.status]:
            raise RuntimeError(
                "Invalid kernel lifecycle transition "
                f"from {self.status} to {new_status}."
            )
        self.status = new_status

    def register(self, service: LifecycleService) -> None:
        """Append a service once by object identity, preserving startup order.

        Args:
            service: Object with callable start and stop methods whose results can
                be awaited. The same instance may be registered repeatedly as a no-op.

        Raises:
            AttributeError: A required lifecycle method is absent.
            TypeError: A required method is not callable.

        Notes:
            Does not start the service or verify whether its call result is awaitable.
            Services registered during startup are started in the same pass. Later
            registrations are retained for shutdown, including services started
            directly by their owning module.
        """
        for method in ("start", "stop"):
            if not hasattr(service, method):
                raise AttributeError(
                    f"{service.__class__.__name__} missing {method}() method"
                )
            if not callable(getattr(service, method)):
                raise TypeError(
                    f"{service.__class__.__name__}.{method} must be callable"
                )

        if any(existing is service for existing in self._services):
            return

        self._services.append(service)
        logger.debug(f"Registered service: {service.__class__.__name__}")

    async def start(self) -> bool:
        """Start once or wait for and reuse fully running services.

        Concurrent callers wait for the startup operation before checking running;
        a running registry is reused without invoking hooks again. Failed,
        cancelled or stopped registries retain start()'s one-attempt restriction.

        The caller performing initial startup cleans all registered services on
        failure or cancellation before propagating the error. Cancelling a caller
        waiting for the operation lock does not cancel or stop another startup.
        The application must call stop in its finally block for a successful
        startup. A stopped registry cannot be restarted. Lifecycle hooks must not
        reenter this registry's lifecycle methods. Startup and shutdown are
        serialized.

        Returns:
            True when this call completed initial startup, False when it reused
            an already running registry.
        """
        async with self._lock:
            if self.running:
                return False
            if self.started:
                raise RuntimeError("Kernel services can only be started once")
            self.transition_to("starting")
            try:
                await self._start()
            except BaseException:
                await self._stop()
                raise
            self.transition_to("running")
            return True

    async def _start(self) -> None:
        """Run the first startup while the caller holds the operation lock."""
        for service in self._services:
            try:
                await service.start()
                logger.debug(f"Started: {service.__class__.__name__}")
            except Exception:
                logger.exception(f"Error starting {service.__class__.__name__}")
                raise

    async def stop(self) -> None:
        """Close and consume all registered services in reverse order.

        Raises:
            asyncio.CancelledError: Cleanup was cancelled; services not yet visited
                remain registered.

        Notes:
            Services started directly by a caller are also stopped. Each service is
            removed before its hook runs. Ordinary failures are logged immediately
            and do not prevent later cleanup; there is no automatic retry. Calling
            stop again after completion has no effect.
            Waits for any active startup before clearing running and cleaning up.
            Service hooks must not reenter this registry's lifecycle methods.
        """
        async with self._lock:
            await self._stop()

    async def _stop(self) -> None:
        """Clear readiness and clean services while holding the operation lock."""
        if not (self.idle or self.stopped or self.stopping):
            self.transition_to("stopping")
        while self._services:
            service = self._services.pop()
            try:
                logger.debug(f"Stopping: {service.__class__.__name__}")
                await service.stop()
            except Exception:  # noqa: BLE001 - close the remaining services after logging a shutdown failure
                logger.exception(f"Error stopping {service.__class__.__name__}")
        if self.stopping:
            self.transition_to("stopped")


auto_init = AutoInit()
