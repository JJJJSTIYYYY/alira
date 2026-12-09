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
    as_event_handler,
    bus,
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


@pytest.mark.parametrize("bound", [False, True])
async def test_method_handler_supports_functions_and_bound_methods(bound):
    calls = []

    async def compute(value, *, factor=3):
        """Compute a result using an optional factor."""
        calls.append((value, factor))
        return value * factor

    class Service:
        async def compute(self, value, *, factor=3):
            return await compute(value, factor=factor)

    method = Service().compute if bound else compute
    handler = as_event_handler(method)
    assert handler.__name__ == method.__name__
    assert handler.__doc__ == method.__doc__
    bus.subscribe("method.custom", module="kernel")(handler)
    observations = []

    @bus.subscribe("method.custom", module="kernel", priority=0)
    async def observe_after_method(event):
        observations.append((get_request(event), get_result(event), event.context))

    request = {"value": 2}
    payload = ReqRespDTO(request=request)
    event = await bus.post_and_wait(
        event_name="method.custom", context=payload, time_out=1,
    )
    assert event.event_name == "kernel.method.custom"
    assert get_result(event) == 6
    assert calls == [(2, 3)]
    assert request == {"value": 2}
    assert get_request(event) is request
    assert event.context is payload
    assert observations == [(request, 6, payload)]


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

    async def compute(*, items, factor):
        observed.append((items, factor))
        return sum(items) * factor

    bus.subscribe("request.mutable", module="kernel")(as_event_handler(compute))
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


async def test_multiple_bound_methods_keep_their_arguments_and_results_separate():
    class Service:
        def __init__(self, prefix):
            self.prefix = prefix

        async def add(self, value, *, increment=1):
            return value + increment

        async def label(self, *, text):
            return f"{self.prefix}:{text}"

    service = Service("result")
    bus.subscribe("math.add", module="kernel")(as_event_handler(service.add))
    bus.subscribe("text.label", module="kernel")(as_event_handler(service.label))
    for name, arguments, result in (
        ("math.add", {"value": 3, "increment": 4}, 7),
        ("text.label", {"text": "ready"}, "result:ready"),
    ):
        event = await bus.post_and_wait(event_name=name, context=ReqRespDTO(request=arguments), time_out=1)
        assert event.event_name == f"kernel.{name}"
        assert get_result(event) == result


@pytest.mark.parametrize("result", [None, [], {}, False, 0])
async def test_method_handler_and_result_reader_preserve_empty_results(result):
    async def operation():
        return result

    bus.subscribe("empty.result", module="kernel")(as_event_handler(operation))
    event = await bus.post_and_wait(event_name="empty.result", context=ReqRespDTO(request={}), time_out=1)
    assert get_result(event) is result


async def test_method_handler_preserves_failed_request_and_all_error_details():
    async def operation(*, value):
        raise ValueError(f"invalid value: {value}")

    @bus.subscribe("method.failure", module="kernel", stop_when_error=False)
    async def another_failure(event):
        raise RuntimeError("second failure")

    bus.subscribe("method.failure", module="kernel", stop_when_error=False)(
        as_event_handler(operation)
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


async def test_method_handler_uses_python_argument_validation():
    async def operation(*, required):
        return required

    bus.subscribe("method.arguments", module="kernel")(as_event_handler(operation))
    event = await bus.post_and_wait(event_name="method.arguments", context=ReqRespDTO(request={}), time_out=1)
    with pytest.raises(RuntimeError, match="required"):
        get_result(event)


def test_result_reader_propagates_cancelled_request():
    import asyncio

    with pytest.raises(asyncio.CancelledError):
        get_result(None)


def test_runtime_status_remains_an_upstream_alias():
    import apixis

    assert bus.get_event_runtime_status is apixis.get_event_runtime_status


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
