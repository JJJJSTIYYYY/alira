"""Plugins communicate through the kernel using the real Apixis event runtime."""

from pathlib import Path
from unittest.mock import AsyncMock, Mock, call

import pytest

from alira.kernel.comlink import (
    VERSION,
    ApixEvent,
    ApixisCore,
    ComlinkData,
    bus,
    method_comlink,
)
from alira.kernel.module import BaseModule, ModuleLoadError


@pytest.fixture(autouse=True)
def comlink_manager(module_manager_factory, monkeypatch):
    """Register this test's source directory as a runtime module."""
    directory = Path(__file__).resolve().parent
    manager = module_manager_factory(directory.parent)
    manager.register(BaseModule(directory.name, "1"))
    monkeypatch.setattr("alira.kernel.comlink.decorator.module_manager", manager)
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
    core = ApixisCore()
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


@pytest.mark.parametrize(
    "name",
    [
        "subscribe",
        "unsubscribe",
        "post_event",
        "post_and_wait",
        "expect_event",
        "wait_event",
        "get_handler_meta",
        "is_registered",
        "get_event_runtime_status",
    ],
)
def test_communication_interfaces_keep_upstream_signatures(name):
    import apixis

    assert getattr(bus, name) is getattr(apixis, name)


async def test_stop_closes_even_when_consumption_stop_fails(monkeypatch):
    import apixis

    close = AsyncMock()
    monkeypatch.setattr(
        apixis, "stop_core", AsyncMock(side_effect=RuntimeError("stop failed"))
    )
    monkeypatch.setattr(apixis, "close_core", close)
    with pytest.raises(RuntimeError, match="stop failed"):
        await ApixisCore().stop()
    close.assert_awaited_once_with()


async def test_comlink_modifies_arguments_and_return_value(monkeypatch):
    calls = []
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)

    @bus.subscribe("kernel.compute.entry", group="comlink-decorator")
    async def modify_entry(event: ApixEvent):
        assert isinstance(event.context, ComlinkData)
        assert event.context.point == "entry"
        calls.append(("entry", event.context.args, dict(event.context.kwargs)))
        event.context.args = (event.context.args[0] + 1,)
        event.context.kwargs["factor"] = 3

    @bus.subscribe("kernel.compute.exit", group="comlink-decorator")
    async def modify_exit(event: ApixEvent):
        assert event.context.point == "exit"
        calls.append(("exit", event.context.returns))
        event.context.returns *= 2

    @method_comlink("both")
    async def compute(value, *, factor=1):
        return value * factor

    try:
        assert await compute(1) == 12
    finally:
        bus.unsubscribe(group="comlink-decorator")

    assert calls == [("entry", (1,), {}), ("exit", 6)]
    assert debug.call_args_list == [
        call("Comlink entry extension point completed by: ['modify_entry']"),
        call("Comlink exit extension point completed by: ['modify_exit']"),
    ]


async def test_comlink_entry_refuse_returns_without_calling_function():
    calls = []

    @bus.subscribe("kernel.refused.entry", group="comlink-decorator")
    async def refuse_entry(event: ApixEvent):
        calls.append("entry")
        event.context.refuse = True
        event.context.returns = "refused"

    @bus.subscribe("kernel.refused.exit", group="comlink-decorator")
    async def record_exit(event: ApixEvent):
        calls.append("exit")

    @method_comlink("both")
    async def refused():
        calls.append("function")
        return "called"

    try:
        assert await refused() == "refused"
    finally:
        bus.unsubscribe(group="comlink-decorator")

    assert calls == ["entry"]


async def test_comlink_extension_points_run_only_where_selected():
    calls = []

    @bus.subscribe("kernel.entry_only.entry", group="comlink-decorator")
    async def record_entry(event: ApixEvent):
        calls.append(("entry", event.context.args))

    @bus.subscribe("kernel.exit_only.exit", group="comlink-decorator")
    async def record_exit(event: ApixEvent):
        calls.append(("exit", event.context.returns))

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
        bus.unsubscribe(group="comlink-decorator")

    assert calls == [("entry", (1,)), ("exit", 2)]


async def test_comlink_uses_named_extension_events():
    @bus.subscribe("kernel.named.entry", group="comlink-decorator")
    async def modify_entry(event: ApixEvent):
        event.context.args = (event.context.args[0] + 1,)

    @bus.subscribe("kernel.named.exit", group="comlink-decorator")
    async def modify_exit(event: ApixEvent):
        event.context.returns *= 2

    @method_comlink("both", extension_name="named")
    async def calculate(value):
        return value

    try:
        assert await calculate(1) == 4
    finally:
        bus.unsubscribe(group="comlink-decorator")


async def test_comlink_preserves_function_metadata():
    @method_comlink("exit")
    async def named(value: int) -> int:
        """Return the supplied value."""
        return value

    assert named.__name__ == "named"
    assert named.__doc__ == "Return the supplied value."
    assert await named(1) == 1


async def test_comlink_rejects_replaced_event_context():
    @bus.subscribe("kernel.replaced.entry", group="comlink-decorator")
    async def replace_context(event: ApixEvent):
        event.context = None

    @method_comlink("entry")
    async def replaced():
        return "called"

    try:
        with pytest.raises(TypeError, match="unexpected type"):
            await replaced()
    finally:
        bus.unsubscribe(group="comlink-decorator")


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
    monkeypatch.setattr("alira.kernel.comlink.decorator.post_and_wait", dispatch)
    with pytest.raises(ModuleLoadError, match="No registered module owns"):
        await namespace["operation"]()
    dispatch.assert_not_awaited()


async def test_comlink_unwraps_decorators_from_outside_the_owning_repository(
    tmp_path,
):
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

    @bus.subscribe("kernel.operation.entry", group="comlink-decorator")
    async def record(event: ApixEvent):
        events.append(event.event_name)

    @method_comlink("entry")
    @namespace["traced"]
    async def operation():
        return "ready"

    try:
        assert await operation() == "ready"
    finally:
        bus.unsubscribe(group="comlink-decorator")
    assert events == ["kernel.operation.entry"]


async def test_comlink_logs_extension_handler_failure(monkeypatch):
    warning = Mock()
    debug = Mock()
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.warning", warning)
    monkeypatch.setattr("alira.kernel.comlink.decorator.logger.debug", debug)

    @bus.subscribe("kernel.operation.entry", group="comlink-decorator")
    async def broken_entry(event: ApixEvent):
        raise ValueError("broken extension")

    @method_comlink("entry")
    async def operation():
        return "unused"

    try:
        assert await operation() == "unused"
    finally:
        bus.unsubscribe(group="comlink-decorator")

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
        "alira.kernel.comlink.decorator.post_and_wait", AsyncMock(return_value=None)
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
