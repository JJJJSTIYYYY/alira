"""Module namespaces, subscription ownership and call-site capture on the real bus."""

# ruff: noqa: S102 -- Fixed test sources emulate independent module repositories.

import asyncio
from importlib import import_module
from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import NotificationDTO, ReqRespDTO, bus, get_result
from alira.kernel.module import BaseModule, ModuleLoadError


@pytest.fixture
def sources(tmp_path, module_manager_factory, monkeypatch):
    manager = module_manager_factory(tmp_path)
    for name in ("publisher", "consumer", "other"):
        manager.register(BaseModule(name, "1"))
        (tmp_path / name).mkdir()
    monkeypatch.setattr(import_module("alira.kernel.comlink.bus"), "module_manager", manager)

    def load(module, source, **values):
        namespace = {"bus": bus, "asyncio": asyncio, "NotificationDTO": NotificationDTO, "ReqRespDTO": ReqRespDTO, **values}
        path = tmp_path / module / "entry.py"
        path.write_text(source)
        exec(compile(source, str(path), "exec"), namespace)
        return namespace

    return manager, load


@pytest.mark.parametrize("scheduled", [False, True])
async def test_publication_captures_module_before_coroutine_execution(sources, scheduled):
    _, load = sources
    observed = []

    async def observe(event):
        observed.append(event)

    load("consumer", "bus.subscribe('ready', module='publisher')(observe)", observe=observe)
    producer = load("publisher", """
def publish(payload):
    request = bus.post_and_wait(event_name='ready', context=payload, time_out=1)
    return asyncio.create_task(request) if scheduled else request
""", scheduled=scheduled)
    payload = NotificationDTO({"value": 3})
    result = await producer["publish"](payload)
    assert result is observed[0]
    assert result.event_name == "publisher.ready"
    assert result.context == payload
    assert result.context is not payload
    assert result.context.data is not payload.data
    assert bus.get_handler_meta("observe", module="consumer")["group"] == "consumer"


@pytest.mark.parametrize("publication", ["post_event", "post_and_wait"])
async def test_notification_snapshot_is_taken_before_await_and_isolates_publications(sources, publication):
    _, load = sources
    producer = load("publisher", """
def publish(payload):
    return getattr(bus, publication)(event_name='snapshot', context=payload)
""", publication=publication)
    payload = NotificationDTO({"items": [{"value": 1}]})

    async with bus.expect_event("snapshot", module="publisher", point="processed", time_out=1) as waiter:
        pending = producer["publish"](payload)
        payload.data["items"][0]["value"] = 2
        await pending
        first = await waiter.wait()

    async with bus.expect_event("snapshot", module="publisher", point="processed", time_out=1) as waiter:
        await producer["publish"](payload)
        second = await waiter.wait()

    payload.data["items"][0]["value"] = 3
    assert first.context.data == {"items": [{"value": 1}]}
    assert second.context.data == {"items": [{"value": 2}]}
    assert first.context is not second.context
    assert first.context.data["items"] is not second.context.data["items"]


@pytest.mark.parametrize("publication", ["post_event", "post_and_wait"])
def test_notification_copy_errors_propagate_before_dispatch(sources, publication, monkeypatch):
    _, load = sources

    class Uncopyable:
        def __deepcopy__(self, memo):
            raise TypeError("notification data cannot be copied")

    dispatch = AsyncMock()
    monkeypatch.setattr("apixis." + publication, dispatch)
    producer = load("publisher", """
def publish(payload):
    return getattr(bus, publication)(event_name='snapshot', context=payload)
""", publication=publication)
    with pytest.raises(TypeError, match="notification data cannot be copied"):
        producer["publish"](NotificationDTO(Uncopyable()))
    dispatch.assert_not_called()


async def test_queue_publication_and_subscription_use_call_site_not_callback_file(sources):
    _, load = sources
    received = asyncio.Event()
    observed = []

    async def external_callback(event):
        observed.append(event.event_name)
        received.set()

    registration = load("consumer", """
def register(callback):
    return bus.subscribe('work.*', module='publisher', filter_event=['work.internal'])(callback)
""")
    assert registration["register"](external_callback) is external_callback
    producer = load("publisher", """
def publish(name):
    return bus.post_event(event_name=name, context=NotificationDTO())
""")
    await producer["publish"]("work.internal")
    await producer["publish"]("work.ready")
    await asyncio.wait_for(received.wait(), 1)
    assert observed == ["publisher.work.ready"]
    meta = bus.get_handler_meta("external_callback", module="consumer")
    assert meta["group"] == "consumer"
    assert meta["subscribe"] == ["publisher.work.*"]
    assert meta["filter_event"] == ["publisher.work.internal"]


async def test_method_adapter_keeps_subscription_owner_and_declared_event_name(sources):
    _, load = sources

    class Service:
        async def operation(self, *, value):
            return value + 1

    registration = load("consumer", """
from alira.kernel.comlink import as_event_handler
def register(method):
    bus.subscribe('job.create', module='publisher')(as_event_handler(method))
""")
    registration["register"](Service().operation)
    producer = load("publisher", """
def publish(arguments):
    return bus.post_and_wait(event_name='job.create', context=ReqRespDTO(request=arguments), time_out=1)
""")
    event = await producer["publish"]({"value": 3})
    assert not event.has_error
    assert event.event_name == "publisher.job.create"
    assert get_result(event) == 4
    meta = bus.get_handler_meta("operation", module="consumer")
    assert meta["group"] == "consumer"
    assert meta["subscribe"] == ["publisher.job.create"]


async def test_group_removal_is_owned_by_subscriber_and_keeps_other_modules(sources):
    _, load = sources

    async def first(event):
        pass

    async def second(event):
        pass

    consumer = load("consumer", """
bus.subscribe('ready', module='publisher')(first)
def stop():
    bus.unsubscribe()
""", first=first)
    other = load("other", """
bus.subscribe('ready', module='publisher')(second)
def remove():
    bus.unsubscribe('second', missing_ok=False)
""", second=second)
    consumer["stop"]()
    assert not bus.is_registered("first", module="consumer")
    assert bus.is_registered("second", module="other")
    other["remove"]()
    assert not bus.is_registered("second", module="other")


@pytest.mark.parametrize("shape", [str, list, set])
async def test_waiter_prefixes_patterns_and_filters_preserving_result_shape(sources, shape):
    _, load = sources
    producer = load("publisher", """
def publish(name, payload=None):
    return bus.post_and_wait(event_name=name, context=NotificationDTO(payload), time_out=1)
""")
    names = "job.*" if shape is str else shape(["job.one", "job.two"])
    predicate = lambda event: event.context.data == "accepted"
    async with bus.expect_event(
        names, module="publisher", point="processed",
        filter=["job.internal"], predicate=predicate, time_out=1,
    ) as waiter:
        await producer["publish"]("job.internal", "accepted")
        await producer["publish"]("job.one", "ignored")
        one = await producer["publish"]("job.one", "accepted")
        two = await producer["publish"]("job.two", "accepted")
        result = await waiter.wait()
    if shape is str:
        assert result is one
    else:
        assert result == {"publisher.job.one": one, "publisher.job.two": two}


async def test_wait_event_qualifies_source_and_keeps_predicate(sources, monkeypatch):
    native = object()
    wait = AsyncMock(return_value=native)
    monkeypatch.setattr("apixis.wait_event", wait)
    predicate = lambda event: True
    result = await bus.wait_event(
        {"ready", "done"}, module="publisher", point="processed",
        filter="internal.*", predicate=predicate, time_out=3,
    )
    assert result is native
    wait.assert_awaited_once_with(
        {"publisher.ready", "publisher.done"}, point="processed",
        filter="publisher.internal.*", predicate=predicate, time_out=3,
    )


async def test_source_module_glob_can_observe_multiple_publishers(sources):
    _, load = sources
    first = load("publisher", "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n")
    second = load("other", "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n")
    observed = []

    async def observe(event):
        observed.append(event.event_name)

    load("consumer", "bus.subscribe('ready', module='*')(observe)", observe=observe)
    await first["publish"]()
    await second["publish"]()
    assert observed == ["publisher.ready", "other.ready"]


async def test_nested_and_symlinked_repositories_use_real_innermost_owner(
    sources, tmp_path, monkeypatch,
):
    manager, _ = sources
    nested = tmp_path / "publisher" / "embedded"
    nested.mkdir()
    manager._registry.register(BaseModule("nested", "1"), directory=nested.resolve())
    alias = tmp_path / "alias"
    alias.symlink_to(nested, target_is_directory=True)
    source = "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n"
    (nested / "entry.py").write_text(source)
    namespace = {"bus": bus, "NotificationDTO": NotificationDTO, "__name__": "unrelated.package"}
    exec(compile(source, str(alias / "entry.py"), "exec"), namespace)
    monkeypatch.chdir(tmp_path.parent)
    result = await namespace["publish"]()
    assert result.event_name == "nested.ready"


@pytest.mark.parametrize("operation", [
    "bus.post_event(event_name='ready', context=NotificationDTO())",
    "bus.post_and_wait(event_name='ready', context=NotificationDTO())",
    "bus.subscribe('ready', module='publisher')",
    "bus.unsubscribe()",
    "bus.unsubscribe('handler')",
    "bus.get_handler_meta('handler')",
    "bus.is_registered('handler')",
])
def test_unregistered_source_fails_before_dispatch(sources, tmp_path, monkeypatch, operation):
    dispatch = AsyncMock()
    monkeypatch.setattr("apixis.post_event", dispatch)
    monkeypatch.setattr("apixis.post_and_wait", dispatch)
    with pytest.raises(ModuleLoadError, match="No registered module owns"):
        exec(compile(operation, str(tmp_path / "unowned.py"), "exec"), {"bus": bus, "NotificationDTO": NotificationDTO})
    dispatch.assert_not_called()


def test_module_registration_can_be_retried_without_stale_ownership(sources, tmp_path):
    manager, _ = sources
    namespace = {"bus": bus}
    exec(compile(
        "def registration():\n    return bus.subscribe('ready', module='publisher')\n",
        str(tmp_path / "late" / "entry.py"), "exec",
    ), namespace)
    with pytest.raises(ModuleLoadError):
        namespace["registration"]()
    manager.register(BaseModule("late", "1"))

    async def handler(event):
        pass

    namespace["registration"]()(handler)
    assert bus.get_handler_meta("handler", module="late")["group"] == "late"


def test_group_and_publishing_owner_cannot_be_supplied_manually():
    with pytest.raises(TypeError, match="group"):
        bus.subscribe("ready", module="publisher", group="manual")
    with pytest.raises(TypeError, match="group"):
        bus.unsubscribe(group="manual")
    with pytest.raises(TypeError, match="module"):
        bus.post_event(event_name="ready", context=NotificationDTO(), module="manual")


@pytest.mark.parametrize("explicit_name", [False, True])
async def test_identical_local_names_in_different_modules_do_not_replace_or_remove_each_other(
    sources, explicit_name,
):
    _, load = sources
    seen = []
    source = """
@bus.subscribe('ready', module='publisher', exist_ok=False, **options)
async def handle(event):
    seen.append(label)
def remove():
    bus.unsubscribe(local_name, missing_ok=False)
def inspect():
    return bus.get_handler_meta(handler_name=local_name), bus.is_registered(handler_name=local_name)
"""
    options = {"name": "context.load"} if explicit_name else {}
    local_name = "context.load" if explicit_name else "handle"
    consumer = load("consumer", source, seen=seen, label="consumer", options=options, local_name=local_name)
    other = load("other", source, seen=seen, label="other", options=options, local_name=local_name)
    producer = load("publisher", "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n")
    for module, namespace in (("consumer", consumer), ("other", other)):
        meta, registered = namespace["inspect"]()
        assert registered
        assert meta["name"] == f"{module}.{local_name}"
        assert meta["group"] == module
        assert namespace["handle"].__name__ == "handle"
    await producer["publish"]()
    assert seen == ["consumer", "other"]
    consumer["remove"]()
    assert consumer["inspect"]() == (None, False)
    assert other["inspect"]()[1]
    seen.clear()
    await producer["publish"]()
    assert seen == ["other"]


async def test_deferred_decorator_and_default_name_keep_subscription_call_site(sources):
    _, load = sources
    registration = load("consumer", "decorator = bus.subscribe('ready', module='publisher')")
    callback = load("other", """
async def callback(event):
    pass
registered = decorator(callback)
""", decorator=registration["decorator"])
    assert callback["registered"] is callback["callback"]
    assert bus.get_handler_meta("callback", module="consumer")["name"] == "consumer.callback"
    assert not bus.is_registered("callback", module="other")


@pytest.mark.parametrize("boundaries", [("first", "last"), (None, "last"), ("first", None)])
async def test_relative_handler_placement_uses_local_names(sources, boundaries):
    _, load = sources
    seen = []
    load("consumer", """
@bus.subscribe('ready', module='publisher', name='first')
async def first(event):
    seen.append('first')
@bus.subscribe('ready', module='publisher', name='last')
async def last(event):
    seen.append('last')
@bus.subscribe('ready', module='publisher', name='middle', between_handlers=boundaries)
async def middle(event):
    seen.append('middle')
""", seen=seen, boundaries=boundaries)
    producer = load("publisher", "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n")
    await producer["publish"]()
    assert seen == ["first", "middle", "last"]
    meta = bus.get_handler_meta("middle", module="consumer")
    assert meta["between_handlers"] == tuple(None if name is None else f"consumer.{name}" for name in boundaries)


@pytest.mark.parametrize("name", ["", 0])
def test_invalid_local_handler_names_are_rejected_before_qualification(sources, name):
    _, load = sources
    with pytest.raises((TypeError, ValueError)):
        load("consumer", "bus.subscribe('ready', module='publisher', name=name)", name=name)
