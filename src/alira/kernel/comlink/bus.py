"""Module-scoped communication over the kernel-owned Apixis runtime."""

import sys
from collections.abc import Awaitable, Callable, Collection, Coroutine
from contextlib import AbstractAsyncContextManager
from typing import Any, Literal

import apixis

from alira.kernel.comlink.event import EventDTO, _prepare_context
from alira.kernel.module.metadata import module_metadata_manager

type HandlerReference = str | Callable[..., Awaitable[None]]


def _patterns(
    module: str, names: str | list[str] | set[str],
) -> str | list[str] | set[str]:
    """Qualify patterns while preserving the upstream input/result shape."""
    if isinstance(names, str):
        return f"{module}.{names}"
    return type(names)(f"{module}.{name}" for name in names)


def _handler_name(module: str, name: str) -> str:
    """Validate the local name before qualification hides an empty value."""
    if not isinstance(name, str):
        raise TypeError("Handler name must be a string")
    if not name:
        raise ValueError("Handler name must be non-empty")
    return f"{module}.{name}"


def _boundary(module: str, reference: HandlerReference | None) -> HandlerReference | None:
    """Qualify local names and preserve Apixis method references."""
    return _handler_name(module, reference) if isinstance(reference, str) else reference


class ComlinkBus:
    """Own event namespaces and subscription groups over the shared core.

    Publishing prefixes local event names with the module owning the call's
    source file. subscribe prefixes patterns with the explicit source module
    and prefixes handler names and groups registrations with the module owning
    the subscription call site.
    Module manifests determine ownership independently of discovery and lifecycle.
    Modules cannot be nested. Python package names and callback definitions do
    not determine ownership. Sources without a manifest raise ModuleLoadError.

    Publishing methods resolve ownership synchronously before returning their
    coroutine, preserving the call site through create_task or delayed awaiting.
    No caller frame is retained. ModuleMetadataManager owns complete metadata
    and its directory-prefix index. A cache hit performs no filesystem access.
    Constructing this facade starts nothing and creates no isolated runtime.
    The kernel starts the core before module startup and closes it after module
    shutdown.
    """

    def subscribe[Handler: apixis.EventHandlerFunc](
        self,
        *event_names: str,
        module: str,
        name: str | None = None,
        exist_ok: bool = True,
        priority: float | None = None,
        between_handlers: tuple[HandlerReference | None, HandlerReference | None] | None = None,
        filter_event: list[str] | None = None,
        stop_when_error: bool | None = None,
        idempotent: Literal["depends_on", "self", "all"] | None = None,
        depends_on: HandlerReference | None = None,
        time_out: float | None = None,
        background: bool | None = None,
        on_accepted: apixis.EventHandlerFunc | None = None,
        on_has_error: apixis.EventHandlerFunc | None = None,
        on_error: apixis.EventHandlerErrorFunc | None = None,
        on_cancelled: apixis.EventHandlerFunc | None = None,
    ) -> Callable[[Handler], Handler]:
        """Register a handler under the caller's name prefix and group.

        Args:
            event_names: Local case-sensitive event patterns.
            module: Publisher module name/glob, e.g. "agent" or "*". Each
                pattern and filter_event becomes module.pattern.
            name: Local handler name; defaults to the callback name. The caller's
                module prefix is always added, including when name contains dots.
            exist_ok: Allow replacing an existing handler with the same name.
            priority: Higher values run first; exclusive with between_handlers.
            between_handlers: Existing local handler names in the caller's module
                or automatically registered bound methods defining placement.
                None preserves an open boundary.
            filter_event: Local exclusion patterns, qualified with module.
            stop_when_error: Upstream preceding-error dispatch policy.
            idempotent: "depends_on" checks only the predecessor in event.seen;
                "self" skips this handler if already seen; "all" checks both
                (the upstream default). Seen records core entry, even on failure.
                Selected checks skip normal execution and notifications.
            depends_on: Fully qualified predecessor name, e.g. "database.prepare",
                or automatic method reference. Passed unchanged to Apixis,
                including across modules. Checks seen without reordering.
                None means no dependency. Cancellation cleanup is independent.
            time_out: Per-handler/callback execution timeout, not an event TTL.
            background: Do not await this handler during foreground completion.
            on_accepted: Callback for an already accepted event.
            on_has_error: Callback for preceding handler failures.
            on_error: Callback for this handler's failure.
            on_cancelled: Callback for cancellation cleanup.

        The call site's manifest module name is always the group; group is
        not accepted. Register during startup after the event core is ready. Identical local
        names in different modules are independent. The module is captured when
        subscribe is called, even if its decorator is applied elsewhere later.
        The supplied handler is returned unchanged. Captured dispatch chains survive
        unregistration. Apixis validation and registration errors propagate.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        qualified_events = tuple(f"{module}.{event_name}" for event_name in event_names)
        qualified_filters = (
            [f"{module}.{pattern}" for pattern in filter_event]
            if filter_event is not None else None
        )
        qualified_name = None if name is None else _handler_name(owner, name)
        qualified_boundaries = (
            tuple(
                _boundary(owner, boundary)
                for boundary in between_handlers
            )
            if between_handlers is not None else None
        )

        def register(handler: Handler) -> Handler:
            return apixis.subscribe(
                *qualified_events,
                name=(
                    _handler_name(owner, handler.__name__)
                    if qualified_name is None else qualified_name
                ),
                exist_ok=exist_ok, priority=priority,
                between_handlers=qualified_boundaries,
                filter_event=qualified_filters,
                stop_when_error=stop_when_error, idempotent=idempotent,
                depends_on=depends_on, time_out=time_out,
                background=background, group=owner, on_accepted=on_accepted,
                on_has_error=on_has_error, on_error=on_error, on_cancelled=on_cancelled,
            )(handler)

        return register

    def handles[Handler: Callable[..., Awaitable[None]]](
        self,
        *event_names: str,
        module: str,
        priority: float | None = None,
        between_handlers: tuple[HandlerReference | None, HandlerReference | None] | None = None,
        filter_event: list[str] | None = None,
        stop_when_error: bool | None = None,
        idempotent: Literal["depends_on", "self", "all"] | None = None,
        depends_on: HandlerReference | None = None,
        time_out: float | None = None,
        background: bool | None = None,
        on_accepted: Callable[..., Awaitable[None]] | None = None,
        on_has_error: Callable[..., Awaitable[None]] | None = None,
        on_error: Callable[..., Awaitable[None]] | None = None,
        on_cancelled: Callable[..., Awaitable[None]] | None = None,
    ) -> Callable[[Handler], Handler]:
        """Declare an instance method using module-local event patterns.

        Args:
            event_names: Local case-sensitive patterns, each prefixed by module.
            module: Publisher module name or glob, also applied to filter_event.
            priority: Higher values run first; exclusive with between_handlers.
            between_handlers: Local names in the declaring module, functions on
                this class, or bound methods on other registered subscribers.
                Method references retain Apixis binding and dependency rules.
            filter_event: Local exclusion patterns, captured at declaration.
            stop_when_error: Skip the core function after preceding errors.
            idempotent: "depends_on" checks only the predecessor in event.seen;
                "self" skips this handler if already seen; "all" checks both
                (the upstream default). Seen records core entry, even on failure.
                Selected checks skip normal execution and notifications.
            depends_on: Fully qualified predecessor name, e.g. "database.prepare",
                or automatic method reference. Passed unchanged to Apixis,
                including across modules. Checks seen without reordering.
                None means no dependency. Cancellation cleanup is independent.
            time_out: Per-callback execution timeout; None means unlimited.
            background: Run without waiting during foreground completion.
            on_accepted: Async callback for accepted events.
            on_has_error: Async callback for preceding handler failures.
            on_error: Async callback(event, error) for this handler's failure.
            on_cancelled: Async callback for cancellation cleanup.

        The declaring source's module.yaml determines the group and local string
        boundaries without requiring module discovery.
        An unowned source raises ModuleLoadError at decoration. Apixis validates
        the method, collects inherited declarations and binds callbacks. Use
        bus.subscriber on each concrete class, then bus.handle(instance) after
        starting asynchronous resources. Declaration requires no event core.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        return apixis.handles(
            *(f"{module}.{name}" for name in event_names),
            group=owner, priority=priority,
            between_handlers=(
                tuple(_boundary(owner, ref) for ref in between_handlers)
                if between_handlers is not None else None
            ),
            filter_event=(
                [f"{module}.{name}" for name in filter_event]
                if filter_event is not None else None
            ),
            stop_when_error=stop_when_error, idempotent=idempotent,
            depends_on=depends_on, time_out=time_out, background=background,
            on_accepted=on_accepted, on_has_error=on_has_error,
            on_error=on_error, on_cancelled=on_cancelled,
        )

    subscriber = staticmethod(apixis.subscriber)
    handle = staticmethod(apixis.handle)
    unhandle = staticmethod(apixis.unhandle)
    aunhandle = staticmethod(apixis.aunhandle)

    def unsubscribe(
        self, handler_name: str | None = None, *, missing_ok: bool = True,
    ) -> None:
        """Remove one handler in the caller's namespace, or its whole module group.

        Args:
            handler_name: Local registration name. None removes subscriptions
                grouped under the call site's manifest module name.
            missing_ok: Ignore missing registrations/groups; otherwise propagate
                Apixis's EventHandlerNotRegisteredError.

        group cannot be supplied. Removal is synchronous and does not stop
        admitted work or temporary expect_event/wait_event listeners. Modules
        must cancel/join their own tasks during shutdown.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        if handler_name is None:
            apixis.unsubscribe(group=owner, missing_ok=missing_ok)
        else:
            apixis.unsubscribe(_handler_name(owner, handler_name), missing_ok=missing_ok)

    def aunsubscribe(
        self, handler_name: str | None = None, *, missing_ok: bool = True,
    ) -> Coroutine[Any, Any, None]:
        """Remove a local handler or the caller's group and await captured work.

        Args:
            handler_name: Local registration name; None selects the caller's
                module group, including its declared object subscriptions.
            missing_ok: Ignore absent current/removed registrations by default.

        Captures the caller's module before returning the upstream coroutine.
        Await it in a lifecycle task while consumption is running, then release
        resources. It waits for captured chains, cancellation cleanup and selected
        background handlers, including previously removed in-flight registrations.
        Cancellation retains removal; retry the wait before releasing resources.
        Never await a handler's own unregistration from that handler or its child.
        Does not join independent business tasks. Apixis errors propagate.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        if handler_name is None:
            return apixis.aunsubscribe(group=owner, missing_ok=missing_ok)
        return apixis.aunsubscribe(_handler_name(owner, handler_name), missing_ok=missing_ok)

    def post_event(
        self, *,
        event_type: apixis.EventType | Collection[apixis.EventType] = apixis.EventType.DEFAULT,
        event_name: str, context: EventDTO,
    ) -> Coroutine[Any, Any, None]:
        """Publish caller_module.event_name, awaiting queue admission only.

        Args:
            event_type: Apixis category or non-empty collection of categories.
                IMPORTANT retries at the queue tail until accepted; use
                event.is_type(...) to query single or combined categories.
            event_name: Local name without the publishing module prefix.
            context: Explicit ReqRespDTO (shared) or NotificationDTO (deep-copied
                at this call, before the returned coroutine is awaited).

        Ownership is resolved at this call, before the returned coroutine runs.
        A source without module.yaml raises ModuleLoadError synchronously. Awaiting does
        not confirm processing/persistence. Admission and cancellation errors
        propagate. IMPORTANT retries are managed by Apixis. Notification deepcopy errors
        propagate synchronously before an upstream coroutine is constructed.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        context = _prepare_context(context)
        return apixis.post_event(
            event_type=event_type, event_name=f"{owner}.{event_name}", context=context,
        )

    def post_and_wait(
        self, *,
        event_type: apixis.EventType | Collection[apixis.EventType] = apixis.EventType.DEFAULT,
        event_name: str, context: EventDTO, time_out: float | None = None,
    ) -> Coroutine[Any, Any, apixis.ApixEvent | None]:
        """Publish caller_module.event_name and await its foreground handlers.

        Args:
            event_type: Apixis category or non-empty collection of categories.
                IMPORTANT retries at the queue tail until accepted; use
                event.is_type(...) to query single or combined categories.
            event_name: Local name, automatically prefixed at this call site.
            context: Explicit ReqRespDTO or NotificationDTO. Either model may
                wait for foreground completion; a notification has no result.
                Requests are shared; notifications are deep-copied at this call,
                before the returned coroutine is awaited.
            time_out: Admission/foreground processing deadline; None waits
                indefinitely. Expiry raises TimeoutError.

        IMPORTANT completes only after acceptance and the remaining foreground
        callbacks. Timeout/cancellation does not stop its admitted retries.
        The result retains its fully qualified name and error_stack; inspect
        has_error rather than treating completion as business success. Returns
        None for cancelled admitted work/core closure. Background handlers and
        events emitted by handlers are not awaited. Cancellation/timeout does
        not retract admitted work or stop its handlers. A source without module.yaml
        raises ModuleLoadError before creating the coroutine.
        Notification deepcopy errors also propagate synchronously.
        """
        owner = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        return self._post_and_wait(
            event_type=event_type, event_name=f"{owner}.{event_name}",
            context=context, time_out=time_out,
        )

    @staticmethod
    def _post_and_wait(
        *, event_type: apixis.EventType | Collection[apixis.EventType], event_name: str,
        context: EventDTO, time_out: float | None,
    ) -> Coroutine[Any, Any, apixis.ApixEvent | None]:
        """Prepare a DTO for publication after binding event ownership."""
        context = _prepare_context(context)
        return apixis.post_and_wait(
            event_type=event_type, event_name=event_name,
            context=context, time_out=time_out,
        )

    def expect_event(
        self, event_name: str | list[str] | set[str], *, module: str,
        point: Literal["received", "processed"] = "received",
        filter: list[str] | str | None = None,
        predicate: apixis.EventPredicate | None = None,
        time_out: float | None = None,
    ) -> AbstractAsyncContextManager[apixis.EventWaiter]:
        """Prepare a temporary waiter for source-module event patterns.

        Args:
            event_name: Local pattern or list/set of patterns to await together.
            module: Source module name/glob, also applied to filter patterns.
            point: Observe before handlers (received) or after foreground
                processing (processed), without waiting for background work.
                IMPORTANT processed listeners wait for an accepted foreground
                chain; received listeners can observe an unaccepted attempt.
            filter: Local exclusion pattern or list of exclusion patterns.
            predicate: Synchronous filter receiving fully qualified events.
            time_out: Deadline from context entry, including work before wait().

        Context entry registers before its body; construction does not register.
        Call waiter.wait() inside it. A string yields one event; a collection
        yields a mapping keyed by fully qualified patterns. Apixis owns these
        temporary listeners and releases them on completion, exit, timeout or
        cancellation. Module-group unsubscribe does not replace that cleanup.
        None results, TimeoutError and cancellation retain upstream semantics.
        """
        return apixis.expect_event(
            _patterns(module, event_name), point=point,
            filter=_patterns(module, filter) if filter is not None else None,
            predicate=predicate, time_out=time_out,
        )

    def wait_event(
        self, event_name: str | list[str] | set[str], *, module: str,
        point: Literal["received", "processed"] = "received",
        filter: list[str] | str | None = None,
        predicate: apixis.EventPredicate | None = None,
        time_out: float | None = None,
    ) -> Coroutine[Any, Any, apixis.ApixEvent | dict[str, apixis.ApixEvent] | None]:
        """Await source-module events when the returned coroutine executes.

        Args/results follow expect_event. Constructing or scheduling this
        coroutine does not guarantee registration readiness or replay past
        events; use expect_event when registration must precede publication.
        Patterns/exclusions are qualified with module; collection results keep
        fully qualified keys. Timeout starts at registration. Apixis releases
        temporary listeners and lends a managed dispatch permit while waiting.
        """
        return apixis.wait_event(
            _patterns(module, event_name), point=point,
            filter=_patterns(module, filter) if filter is not None else None,
            predicate=predicate, time_out=time_out,
        )

    def get_handler_meta(
        self, handler_name: HandlerReference, *, module: str | None = None,
    ) -> dict | None:
        """Read a handler's metadata snapshot without creating a core.

        handler_name is local to module, defaulting to the caller's manifest module.
        Pass module explicitly to inspect another module's handler. Returned
        metadata retains fully qualified names, including between_handlers.
        Unknown names return None. Implicit callers without a manifest raise ModuleLoadError.
        A bound automatic method directly identifies its registration; omit module
        for method references. Invalid references retain Apixis TypeError behavior.
        """
        if not isinstance(handler_name, str):
            if module is not None:
                raise TypeError("module only applies to local handler names.")
            return apixis.get_handler_meta(handler_name)
        if module is None:
            module = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        return apixis.get_handler_meta(_handler_name(module, handler_name))

    def is_registered(
        self, handler_name: HandlerReference, *, module: str | None = None,
    ) -> bool:
        """Check a local handler name in the caller's or explicitly chosen module.

        This does not create a core. An implicit module requires a source
        manifest; an explicit module supports cross-module inspection.
        Bound automatic methods identify registrations directly without source
        lookup; module is only accepted with string names.
        """
        if not isinstance(handler_name, str):
            if module is not None:
                raise TypeError("module only applies to local handler names.")
            return apixis.is_registered(handler_name)
        if module is None:
            module = module_metadata_manager.find(sys._getframe(1).f_code.co_filename).name
        return apixis.is_registered(_handler_name(module, handler_name))

    get_event_runtime_status = staticmethod(apixis.get_event_runtime_status)

    async def start(self) -> None:
        """Create/start the shared core on its owner loop before module startup.

        Returns after RUNNING. Repeated starts preserve the live core and its
        subscriptions; a start after stop creates a fresh core. Upstream errors
        propagate. No module discovery is performed here.
        """
        apixis.create_core()
        await apixis.start_core()

    async def stop(self) -> None:
        """Stop consumption and close the core after module-owned cleanup.

        Returns after queued work is discarded, admitted work is cancelled and
        subscriptions are released. Safe before creation/on repeated calls.
        Close is attempted even when stopping consumption fails. Modules must
        finish their own cleanup first; upstream lifecycle errors propagate.
        """
        try:
            await apixis.stop_core()
        finally:
            await apixis.close_core()

    def get_version(self) -> str:
        """Return the installed Apixis version without creating a core."""
        return apixis.VERSION


bus = ComlinkBus()
