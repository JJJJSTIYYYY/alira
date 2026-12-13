"""Plugins communicate through the kernel using the real Apixis event runtime."""

# ruff: noqa: S102 -- Fixed test sources emulate independent module repositories.

from importlib import import_module
from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest

from alira.kernel.comlink import (
    VERSION,
    ApixEvent,
    ComlinkBus,
    ComlinkData,
    NotificationDTO,
    ReqRespDTO,
    bus,
    check_event,
    get_request,
    get_result,
    method_comlink,
    set_request,
    set_result,
)
from alira.kernel.module import BaseModule, ModuleLoadError


@pytest.fixture(autouse=True)
def comlink_manager(module_manager_factory, monkeypatch):
    """Register this test's source directory as a runtime module."""
    directory = Path(__file__).resolve().parent
    manager = module_manager_factory(directory.parent)
    manager.register(BaseModule(directory.name, "1"))
    monkeypatch.setattr("alira.kernel.comlink.decorator.module_manager", manager)
    monkeypatch.setattr(import_module("alira.kernel.comlink.bus"), "module_manager", manager)
    return manager


async def test_lifecycle_delegates_to_apixis(monkeypatch):
    import apixis

    lifecycle = Mock()
    create, start, stop, close = Mock(), AsyncMock(), AsyncMock(), AsyncMock()
    for name, method in (
        ("create", create),
        ("start", start),
        ("stop", stop),
        ("close", close),
    ):
        lifecycle.attach_mock(method, name)
    monkeypatch.setattr(apixis, "create_core", create)
    monkeypatch.setattr(apixis, "close_core", close)
    monkeypatch.setattr(apixis, "start_core", start)
    monkeypatch.setattr(apixis, "stop_core", stop)
    core = ComlinkBus()
    await core.start()
    await core.stop()
    assert lifecycle.mock_calls == [
        call.create(),
        call.start(),
        call.stop(),
        call.close(),
    ]
    start.assert_awaited_once_with()
    stop.assert_awaited_once_with()
    close.assert_awaited_once_with()
    assert core.get_version() == VERSION


async def test_request_and_result_setters_preserve_the_other_field():
    original = {"value": 1}
    replacement = {"value": 4}
    payload = ReqRespDTO(request=original, result="initial")

    @bus.subscribe("request.replace", module="kernel")
    async def adjust(event):
        set_request(event, replacement)
        assert get_result(event) == "initial"
        set_result(event, 8)
        assert get_request(event) is replacement

    event = await bus.post_and_wait(
        event_name="request.replace", context=payload, time_out=1,
    )
    assert event.context is payload
    assert get_result(event) == 8
    assert original == {"value": 1}


@pytest.mark.parametrize("replace_request", [False, True])
async def test_plugins_can_modify_shared_requests_before_the_method_runs(replace_request):
    request = {"items": [1], "factor": 2}
    replacement = {"items": [3], "factor": 4}
    observed = []

    @bus.subscribe("request.mutable", module="kernel", priority=10)
    async def edit_request(event):
        data = get_request(event)
        data["items"].append(2)
        data["factor"] = 3
        if replace_request:
            set_request(event, replacement)

    @bus.subscribe("request.mutable", module="kernel")
    async def compute(event):
        data = get_request(event)
        observed.append((data["items"], data["factor"]))
        set_result(event, sum(data["items"]) * data["factor"])
    payload = ReqRespDTO(request=request)
    event = await bus.post_and_wait(
        event_name="request.mutable", context=payload, time_out=1,
    )
    expected = replacement if replace_request else request
    assert get_result(event) == (12 if replace_request else 9)
    assert get_request(event) is expected
    assert event.context is payload
    assert observed == [(expected["items"], expected["factor"])]
    assert observed[0][0] is expected["items"]
    assert request == {"items": [1, 2], "factor": 3}


@pytest.mark.parametrize("publication", ["post_event", "post_and_wait"])
@pytest.mark.parametrize("request_response", [False, True])
async def test_publication_waiting_and_payload_kind_are_independent(publication, request_response):
    payload = ReqRespDTO(request={"value": 3}) if request_response else NotificationDTO(3)

    @bus.subscribe("payload.kind", module="kernel")
    async def process(event):
        if request_response:
            set_result(event, get_request(event)["value"] + 1)
        else:
            assert event.context.data == 3

    async with bus.expect_event("payload.kind", module="kernel", point="processed", time_out=1) as waiter:
        await getattr(bus, publication)(event_name="payload.kind", context=payload)
        event = await waiter.wait()
    if request_response:
        assert event.context is payload
        assert get_result(event) == 4
    else:
        assert event.context == payload
        assert event.context is not payload


@pytest.mark.parametrize("publication", ["post_event", "post_and_wait"])
def test_publication_rejects_unmodelled_payloads(publication):
    with pytest.raises(TypeError, match="ReqRespDTO or NotificationDTO"):
        getattr(bus, publication)(event_name="invalid.payload", context={"value": 3})


async def test_request_response_accessors_reject_notifications():
    event = await bus.post_and_wait(
        event_name="notice", context=NotificationDTO("ready"), time_out=1,
    )
    for accessor, arguments in (
        (get_request, ()), (get_result, ()),
        (set_request, ({},)), (set_result, (None,)),
    ):
        with pytest.raises(TypeError, match="ReqRespDTO"):
            accessor(event, *arguments)


@pytest.mark.parametrize("result", [None, [], {}, False, 0])
async def test_method_handler_and_result_reader_preserve_empty_results(result):
    @bus.subscribe("empty.result", module="kernel")
    async def operation(event):
        set_result(event, result)
    event = await bus.post_and_wait(event_name="empty.result", context=ReqRespDTO(request={}), time_out=1)
    assert get_result(event) is result


async def test_method_handler_preserves_failed_request_and_all_error_details():
    async def operation(event):
        raise ValueError(f"invalid value: {get_request(event)['value']}")

    @bus.subscribe("method.failure", module="kernel", stop_when_error=False)
    async def another_failure(event):
        raise RuntimeError("second failure")

    bus.subscribe("method.failure", module="kernel", stop_when_error=False)(
        operation
    )
    request = {"value": 3}
    event = await bus.post_and_wait(
        event_name="method.failure", context=ReqRespDTO(request=request), time_out=1,
    )
    assert get_request(event) is request
    with pytest.raises(RuntimeError) as caught:
        get_result(event)
    message = str(caught.value)
    assert "kernel.method.failure" in message
    assert "invalid value: 3" in message
    assert "second failure" in message


def test_result_reader_propagates_cancelled_request():
    import asyncio

    with pytest.raises(asyncio.CancelledError):
        get_result(None)


def test_event_checker_ignores_response_and_accepted_signal():
    from alira.kernel.comlink import EventType

    event = ApixEvent(
        event_id="checked", event_type=EventType.DEFAULT,
        event_name="kernel.checked", timestamp=0,
        context=NotificationDTO("payload"),
    )
    event.accept()
    assert check_event(event) is event
    assert event.seen == []


def test_cancelled_event_diagnostics_take_precedence_over_handler_errors():
    import asyncio

    from alira.kernel.comlink import ApixEventError, EventType

    event = ApixEvent(
        event_id="cancelled", event_type=EventType.DEFAULT,
        event_name="kernel.cancelled", timestamp=0,
        context=ReqRespDTO(request={}, result="partial result"),
    )
    event.seen.append("kernel.operation")
    event.error_stack.append(ApixEventError(
        handler_name="kernel.operation", phase="core_func",
        exception_type="ValueError", message="recorded failure", traceback="",
    ))
    event.cancelled = True
    for accessor in (check_event, get_result):
        with pytest.raises(asyncio.CancelledError) as caught:
            accessor(event)
        diagnostic = str(caught.value)
        assert "kernel.cancelled" in diagnostic
        assert "seen=['kernel.operation']" in diagnostic
        assert "recorded failure" in diagnostic
        assert "cancelled=True" in diagnostic


def test_runtime_status_remains_an_upstream_alias():
    import apixis

    assert bus.get_event_runtime_status is apixis.get_event_runtime_status


@pytest.mark.parametrize("state", ["missing", "cancelled", "failed"])
def test_event_checker_uses_custom_messages_and_keeps_diagnostics(state):
    import asyncio

    from alira.kernel.comlink import ApixEventError, EventType

    event = None
    if state != "missing":
        event = ApixEvent(
            event_id="custom", event_type=EventType.DEFAULT,
            event_name="kernel.custom", timestamp=0,
            context=ReqRespDTO(request={}), cancelled=state == "cancelled",
            seen=["kernel.operation"],
        )
        if state == "failed":
            event.error_stack.append(ApixEventError(
                handler_name="kernel.operation", phase="core_func",
                exception_type="ValueError", message="handler detail", traceback="",
            ))
    exception_type = RuntimeError if state == "failed" else asyncio.CancelledError
    with pytest.raises(exception_type) as caught:
        check_event(event, error_message="Custom failure", cancelled_message="Custom cancellation")
    diagnostic = str(caught.value)
    assert diagnostic.startswith("Custom failure" if state == "failed" else "Custom cancellation")
    if event is not None:
        assert "kernel.custom" in diagnostic
        assert "seen=['kernel.operation']" in diagnostic
        assert f"cancelled={event.cancelled}" in diagnostic
        if state == "failed":
            assert "handler detail" in diagnostic


async def test_stop_closes_even_when_consumption_stop_fails(monkeypatch):
    import apixis

    close = AsyncMock()
    monkeypatch.setattr(
        apixis, "stop_core", AsyncMock(side_effect=RuntimeError("stop failed"))
    )
    monkeypatch.setattr(apixis, "close_core", close)
    with pytest.raises(RuntimeError, match="stop failed"):
        await ComlinkBus().stop()
    close.assert_awaited_once_with()


async def test_comlink_modifies_arguments_and_return_value(monkeypatch):
    calls = []
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)

    @bus.subscribe("compute.entry", module="kernel")
    async def modify_entry(event: ApixEvent):
        assert isinstance(event.context, ReqRespDTO)
        assert isinstance(get_result(event), ComlinkData)
        assert get_result(event).point == "entry"
        calls.append(("entry", get_result(event).args, dict(get_result(event).kwargs)))
        get_result(event).args = (get_result(event).args[0] + 1,)
        get_result(event).kwargs["factor"] = 3

    @bus.subscribe("compute.exit", module="kernel")
    async def modify_exit(event: ApixEvent):
        assert get_result(event).point == "exit"
        calls.append(("exit", get_result(event).returns))
        get_result(event).returns *= 2

    @method_comlink("both")
    async def compute(value, *, factor=1):
        return value * factor

    try:
        assert await compute(1) == 12
    finally:
        bus.unsubscribe()

    assert calls == [("entry", (1,), {}), ("exit", 6)]
    assert debug.call_args_list == [
        call("Comlink entry extension point completed by: ['kernel.modify_entry']"),
        call("Comlink exit extension point completed by: ['kernel.modify_exit']"),
    ]


async def test_extension_observers_can_read_original_call_after_response_changes():
    observations = []

    @bus.subscribe("operation.entry", module="kernel")
    async def adjust_input(event):
        get_result(event).args = (2,)
        get_result(event).kwargs["factor"] = 3

    @bus.subscribe("operation.entry", module="kernel", priority=0)
    async def observe_input(event):
        observations.append(get_request(event))

    @bus.subscribe("operation.exit", module="kernel")
    async def adjust_output(event):
        get_result(event).returns = 12

    @bus.subscribe("operation.exit", module="kernel", priority=0)
    async def observe_output(event):
        observations.append(get_request(event))

    @method_comlink("both")
    async def operation(value, *, factor=1):
        return value * factor

    assert await operation(1, factor=2) == 12
    assert observations == [
        {"point": "entry", "args": (1,), "kwargs": {"factor": 2}},
        {"point": "exit", "args": (2,), "kwargs": {"factor": 3}, "returns": 6},
    ]


async def test_method_extensions_allow_request_edits_and_keep_response_control():
    seen = []

    @bus.subscribe("mutable.entry", module="kernel", priority=10)
    async def plugin(event):
        request = get_request(event)
        request["kwargs"]["factor"] = 99
        set_request(event, {**request, "plugin": "adjusted"})
        response = get_result(event)
        response.args = (2,)

    @bus.subscribe("mutable.entry", module="kernel", priority=0)
    async def observe(event):
        seen.append((event.event_name, get_request(event), get_result(event)))

    @method_comlink("entry")
    async def mutable(value, *, factor):
        return value * factor

    assert await mutable(1, factor=3) == 6
    event_name, request, response = seen[0]
    assert event_name == "kernel.mutable.entry"
    assert request["kwargs"] == {"factor": 99}
    assert request["plugin"] == "adjusted"
    assert response.args == (2,)
    assert response.kwargs == {"factor": 3}


async def test_comlink_entry_refuse_returns_without_calling_function():
    calls = []

    @bus.subscribe("refused.entry", module="kernel")
    async def refuse_entry(event: ApixEvent):
        calls.append("entry")
        get_result(event).refuse = True
        get_result(event).returns = "refused"

    @bus.subscribe("refused.exit", module="kernel")
    async def record_exit(event: ApixEvent):
        calls.append("exit")

    @method_comlink("both")
    async def refused():
        calls.append("function")
        return "called"

    try:
        assert await refused() == "refused"
    finally:
        bus.unsubscribe()

    assert calls == ["entry"]


async def test_comlink_extension_points_run_only_where_selected():
    calls = []

    @bus.subscribe("entry_only.entry", module="kernel")
    async def record_entry(event: ApixEvent):
        calls.append(("entry", get_result(event).args))

    @bus.subscribe("exit_only.exit", module="kernel")
    async def record_exit(event: ApixEvent):
        calls.append(("exit", get_result(event).returns))

    @method_comlink("entry")
    async def entry_only(value):
        return value

    @method_comlink("exit")
    async def exit_only(value):
        return value

    try:
        assert await entry_only(1) == 1
        assert await exit_only(2) == 2
    finally:
        bus.unsubscribe()

    assert calls == [("entry", (1,)), ("exit", 2)]


async def test_comlink_uses_named_extension_events():
    @bus.subscribe("named.entry", module="kernel")
    async def modify_entry(event: ApixEvent):
        get_result(event).args = (get_result(event).args[0] + 1,)

    @bus.subscribe("named.exit", module="kernel")
    async def modify_exit(event: ApixEvent):
        get_result(event).returns *= 2

    @method_comlink("both", extension_name="named")
    async def calculate(value):
        return value

    try:
        assert await calculate(1) == 4
    finally:
        bus.unsubscribe()


async def test_comlink_preserves_function_metadata():
    @method_comlink("exit")
    async def named(value: int) -> int:
        """Return the supplied value."""
        return value

    assert named.__name__ == "named"
    assert named.__doc__ == "Return the supplied value."
    assert await named(1) == 1


async def test_comlink_rejects_replaced_event_context():
    @bus.subscribe("replaced.entry", module="kernel")
    async def replace_context(event: ApixEvent):
        event.context = None

    @method_comlink("entry")
    async def replaced():
        return "called"

    try:
        with pytest.raises(TypeError, match="unexpected type"):
            await replaced()
    finally:
        bus.unsubscribe()


def test_comlink_validates_extension_point_and_async_function():
    with pytest.raises(ValueError, match="extension_point"):
        method_comlink("before")
    with pytest.raises(TypeError, match="async"):
        method_comlink("both")(lambda: None)


async def test_comlink_can_bind_after_registration(module_manager_factory, monkeypatch):
    directory = Path(__file__).resolve().parent
    manager = module_manager_factory(directory.parent)
    monkeypatch.setattr("alira.kernel.comlink.decorator.module_manager", manager)

    @method_comlink("both")
    async def operation():
        return "ready"

    with pytest.raises(ModuleLoadError, match="No registered module owns"):
        await operation()
    manager.register(BaseModule(directory.name, "1"))
    assert await operation() == "ready"


async def test_comlink_rejects_unowned_source_before_dispatch(tmp_path, monkeypatch):
    namespace = {"__name__": "alira.modules.kernel.fake"}
    exec(
        compile(
            "from alira.kernel.comlink import method_comlink\n"
            "@method_comlink('entry')\n"
            "async def operation():\n"
            "    raise AssertionError('unowned function was called')\n",
            str(tmp_path / "outside.py"),
            "exec",
        ),
        namespace,
    )
    dispatch = AsyncMock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.bus._post_and_wait", dispatch)
    with pytest.raises(ModuleLoadError, match="No registered module owns"):
        await namespace["operation"]()
    dispatch.assert_not_awaited()


@pytest.mark.parametrize("definition", ["other", "library"])
async def test_comlink_ownership_follows_the_decorating_module(
    definition, module_manager_factory, monkeypatch, tmp_path
):
    manager = module_manager_factory(tmp_path)
    manager.register(BaseModule("owner", "1"))
    manager.register(BaseModule("other", "1"))
    monkeypatch.setattr("alira.kernel.comlink.decorator.module_manager", manager)
    events = []

    @bus.subscribe("operation.entry", module="owner")
    async def record(event: ApixEvent):
        events.append(event.event_name)

    filename = (
        tmp_path / "other" / "module.py"
        if definition == "other"
        else tmp_path / "library.py"
    )
    namespace = {}
    exec(
        compile("async def operation():\n    return 'ready'\n", str(filename), "exec"),
        namespace,
    )
    decorating = {"operation": namespace["operation"]}
    exec(
        compile(
            "from alira.kernel.comlink import method_comlink\n"
            "decorated = method_comlink('entry')(operation)\n",
            str(tmp_path / "owner" / "main.py"),
            "exec",
        ),
        decorating,
    )
    try:
        assert await decorating["decorated"]() == "ready"
    finally:
        bus.unsubscribe()
    assert events == ["owner.operation.entry"]


async def test_comlink_stacks_with_decorators_from_outside_the_repository(tmp_path):
    namespace = {}
    exec(
        compile(
            "from functools import wraps\n"
            "def traced(func):\n"
            "    @wraps(func)\n"
            "    async def wrapper(*args, **kwargs):\n"
            "        return await func(*args, **kwargs)\n"
            "    return wrapper\n",
            str(tmp_path / "tracing.py"),
            "exec",
        ),
        namespace,
    )
    events = []

    @bus.subscribe("operation.entry", module="kernel")
    async def record(event: ApixEvent):
        events.append(event.event_name)

    @method_comlink("entry")
    @namespace["traced"]
    async def operation():
        return "ready"

    try:
        assert await operation() == "ready"
    finally:
        bus.unsubscribe()
    assert events == ["kernel.operation.entry"]


async def test_comlink_logs_extension_handler_failure(monkeypatch):
    warning = Mock()
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.warning", warning)
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)

    @bus.subscribe("operation.entry", module="kernel")
    async def broken_entry(event: ApixEvent):
        raise ValueError("broken extension")

    @method_comlink("entry")
    async def operation():
        return "unused"

    try:
        assert await operation() == "unused"
    finally:
        bus.unsubscribe()

    warning.assert_called_once()
    error = warning.call_args.args[0]
    assert isinstance(error, RuntimeError)
    assert "broken extension" in str(error)
    debug.assert_not_called()


async def test_comlink_keeps_original_data_when_event_is_cancelled(monkeypatch):
    exception = Mock()
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.exception", exception)
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)
    monkeypatch.setattr(
        "alira.kernel.comlink.decorator.bus._post_and_wait", AsyncMock(return_value=None)
    )

    @method_comlink("both")
    async def compute(value):
        return value + 1

    assert await compute(1) == 2
    assert exception.call_count == 2
    messages = [str(logged.args[0]) for logged in exception.call_args_list]
    assert all(
        isinstance(logged.args[0], RuntimeError) for logged in exception.call_args_list
    )
    assert all("cancelled" in message for message in messages)
    assert any("entry" in message for message in messages)
    assert any("exit" in message for message in messages)
    debug.assert_not_called()


async def test_comlink_uses_fallback_for_events_marked_cancelled(monkeypatch):
    from alira.kernel.comlink import EventType

    exception = Mock()
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.exception", exception)
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)
    events = [
        ApixEvent(
            event_id=point, event_type=EventType.WORKFLOW,
            event_name=f"kernel.compute.{point}", timestamp=0, cancelled=True,
            context=ReqRespDTO(
                request={}, result=ComlinkData(point, args=(999,), returns=999),
            ),
        )
        for point in ("entry", "exit")
    ]
    monkeypatch.setattr(
        "alira.kernel.comlink.decorator.bus._post_and_wait", AsyncMock(side_effect=events),
    )

    @method_comlink("both")
    async def compute(value):
        return value + 1

    assert await compute(1) == 2
    assert exception.call_count == 2
    for point, logged in zip(("entry", "exit"), exception.call_args_list):
        diagnostic = str(logged.args[0])
        assert f"Comlink {point} extension point was cancelled" in diagnostic
        assert "cancelled=True" in diagnostic
    debug.assert_not_called()


async def test_comlink_keeps_modified_response_after_logging_execution_failure(monkeypatch):
    warning = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.warning", warning)

    @bus.subscribe("operation.exit", module="kernel")
    async def failing(event):
        event.context.result.returns = "modified"
        raise ValueError("extension failed after modification")

    @method_comlink("exit")
    async def operation():
        return "original"

    assert await operation() == "modified"
    warning.assert_called_once()
    diagnostic = str(warning.call_args.args[0])
    assert "Comlink exit extension point failed" in diagnostic
    assert "extension failed after modification" in diagnostic
    assert "seen=['kernel.failing']" in diagnostic
    assert "cancelled=False" in diagnostic


async def test_typed_request_replacement_preserves_shared_data_and_response():
    from dataclasses import dataclass, replace

    from alira.kernel.comlink import Request, Response

    @dataclass(slots=True)
    class AddRequest(Request):
        values: list[int]
        increment: int = 1

    @dataclass(slots=True)
    class AddResponse(Response):
        total: int

    request = AddRequest([1])
    payload = ReqRespDTO[AddRequest, AddResponse](request=request)

    @bus.subscribe("typed.add", module="kernel", priority=10)
    async def plugin(event):
        current: AddRequest = get_request(event)
        current.values.append(2)
        set_request(event, replace(current, increment=4))

    @bus.subscribe("typed.add", module="kernel")
    async def add(event):
        current: AddRequest = get_request(event)
        set_result(event, AddResponse(sum(current.values) + current.increment))

    event = await bus.post_and_wait(event_name="typed.add", context=payload, time_out=1)
    response: AddResponse = get_result(event)
    assert response.total == 7
    assert payload.result is response
    assert get_request(event) is payload.request
    assert payload.request is not request
    assert payload.request.values is request.values
    assert request.values == [1, 2]
    assert request.increment == 1


async def test_typed_notification_keeps_its_type_and_published_snapshot():
    from dataclasses import dataclass

    from alira.kernel.comlink import Notification

    @dataclass(frozen=True, slots=True)
    class Changed(Notification):
        names: list[str]

    source = Changed(["first"])
    publication = bus.post_and_wait(
        event_name="typed.changed", context=NotificationDTO[Changed](source), time_out=1,
    )
    source.names.append("later")
    event = await publication
    received: Changed = event.context.data
    assert isinstance(received, Changed)
    assert received.names == ["first"]
    assert received is not source
