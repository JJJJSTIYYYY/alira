"""Module namespaces, subscription ownership and call-site capture on the real bus."""

# ruff: noqa: S102 -- Fixed test sources emulate independent module repositories.

import asyncio
from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import NotificationDTO, ReqRespDTO, bus, get_result
from alira.kernel.module import ModuleLoadError


@pytest.fixture
def sources(tmp_path):
    for name in ("publisher", "consumer", "other"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "module.yaml").write_text(f"name: {name}\nversion: '1'\n")
        (directory / "main.py").touch()

    def load(module, source, **values):
        namespace = {"bus": bus, "asyncio": asyncio, "NotificationDTO": NotificationDTO, "ReqRespDTO": ReqRespDTO, **values}
        path = tmp_path / module / "entry.py"
        path.write_text(source)
        exec(compile(source, str(path), "exec"), namespace)
        return namespace

    return tmp_path, load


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


async def test_standard_handler_keeps_subscription_owner_and_declared_event_name(sources):
    _, load = sources

    class Service:
        async def operation(self, event):
            from alira.kernel.comlink import get_request, set_result
            set_result(event, get_request(event)["value"] + 1)

    registration = load("consumer", """
def register(method):
    bus.subscribe('job.create', module='publisher')(method)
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


async def test_symlinked_repository_uses_manifest_owner(sources, tmp_path, monkeypatch):
    directory = tmp_path / "publisher"
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    source = "def publish():\n    return bus.post_and_wait(event_name='ready', context=NotificationDTO())\n"
    (directory / "entry.py").write_text(source)
    namespace = {"bus": bus, "NotificationDTO": NotificationDTO, "__name__": "unrelated.package"}
    exec(compile(source, str(alias / "entry.py"), "exec"), namespace)
    monkeypatch.chdir(tmp_path.parent)
    result = await namespace["publish"]()
    assert result.event_name == "publisher.ready"


@pytest.mark.parametrize("operation", [
    "bus.post_event(event_name='ready', context=NotificationDTO())",
    "bus.post_and_wait(event_name='ready', context=NotificationDTO())",
    "bus.subscribe('ready', module='publisher')",
    "bus.unsubscribe()",
    "bus.unsubscribe('handler')",
    "bus.get_handler_meta('handler')",
    "bus.is_registered('handler')",
])
def test_source_without_manifest_fails_before_dispatch(sources, tmp_path, monkeypatch, operation):
    dispatch = AsyncMock()
    monkeypatch.setattr("apixis.post_event", dispatch)
    monkeypatch.setattr("apixis.post_and_wait", dispatch)
    with pytest.raises(ModuleLoadError, match="No module.yaml owns"):
        exec(compile(operation, str(tmp_path / "unowned.py"), "exec"), {"bus": bus, "NotificationDTO": NotificationDTO})
    dispatch.assert_not_called()


def test_missing_manifest_can_be_created_before_retry(sources, tmp_path):
    namespace = {"bus": bus}
    exec(compile(
        "def registration():\n    return bus.subscribe('ready', module='publisher')\n",
        str(tmp_path / "late" / "entry.py"), "exec",
    ), namespace)
    with pytest.raises(ModuleLoadError):
        namespace["registration"]()
    directory = tmp_path / "late"
    directory.mkdir()
    (directory / "main.py").touch()
    (directory / "module.yaml").write_text("name: late\nversion: '1'\n")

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


async def test_object_declarations_qualify_patterns_filters_and_group_at_the_declaration(sources):
    _, load = sources
    seen = []
    consumer = load("consumer", """
@bus.subscriber
class Worker:
    @bus.handles('job.*', module='publisher', filter_event=['job.internal'])
    async def process(self, event):
        seen.append(event.event_name)
worker = Worker()
""", seen=seen)
    worker = consumer["worker"]
    assert not bus.is_registered(worker.process)
    registration = load("other", "def register(worker):\n    bus.handle(worker)\n")
    registration["register"](worker)
    original = bus.get_handler_meta(worker.process)
    assert original["group"] == "consumer"
    assert original["subscribe"] == ["publisher.job.*"]
    assert original["filter_event"] == ["publisher.job.internal"]
    registration["register"](worker)
    assert bus.get_handler_meta(worker.process)["name"] == original["name"]
    producer = load("publisher", """
def publish(name):
    return bus.post_and_wait(event_name=name, context=NotificationDTO(), time_out=1)
""")
    await producer["publish"]("job.internal")
    await producer["publish"]("job.ready")
    assert seen == ["publisher.job.ready"]
    bus.unhandle(worker.process)
    assert not bus.is_registered(worker.process)
    bus.handle(worker.process)
    assert bus.is_registered(worker.process)
    await bus.aunhandle(worker)
    assert bus.get_handler_meta(worker.process) is None


def test_unowned_declaration_fails_at_import(sources, tmp_path):
    with pytest.raises(ModuleLoadError, match="No module.yaml owns"):
        exec(compile(
            "@bus.handles('ready', module='publisher')\nasync def process(self, event): pass",
            str(tmp_path / "late" / "entry.py"), "exec",
        ), {"bus": bus})


@pytest.mark.parametrize("automatic", [False, True])
async def test_object_inheritance_preserves_declaration_owners_and_callbacks(sources, automatic):
    _, load = sources
    seen = []
    parent = load("consumer", """
@bus.subscriber(init=True)
class Parent:
    def __init__(self):
        self.ready = False
    @bus.handles('ready', module='publisher', priority=10)
    async def inherited(self, event):
        assert self.ready
        seen.append('inherited')
    @bus.handles('ready', module='publisher')
    async def removed(self, event):
        seen.append('removed')
""", seen=seen)
    child = load("other", """
@bus.subscriber(init=automatic)
class Child(Parent):
    def __init__(self):
        super().__init__()
        self.ready = True
    async def removed(self, event):
        pass
    async def on_error(self, event, error):
        seen.append(str(error))
    @bus.handles('ready', module='publisher', on_error=on_error)
    async def own(self, event):
        assert self.ready
        raise ValueError('child failure')
worker = Child()
""", Parent=parent["Parent"], automatic=automatic, seen=seen)
    worker = child["worker"]
    assert bus.is_registered(worker.own) is automatic
    if not automatic:
        bus.handle(worker)
    assert bus.get_handler_meta(worker.inherited)["group"] == "consumer"
    assert bus.get_handler_meta(worker.own)["group"] == "other"
    assert not bus.is_registered(worker.removed)
    producer = load("publisher", """
def publish():
    return bus.post_and_wait(event_name='ready', context=NotificationDTO(), time_out=1)
""")
    await producer["publish"]()
    assert seen == ["inherited", "child failure"]


async def test_declared_and_manual_handler_boundaries_support_names_and_methods(sources):
    _, load = sources
    seen = []
    consumer = load("consumer", """
@bus.subscribe('ready', module='publisher', name='first')
async def first(event):
    seen.append('first')
@bus.subscribe('ready', module='publisher', name='last')
async def last(event):
    seen.append('last')
@bus.subscriber
class Worker:
    @bus.handles('ready', module='publisher', between_handlers=('first', 'last'))
    async def middle(self, event):
        seen.append('middle')
    @bus.handles('ready', module='publisher', between_handlers=(middle, None))
    async def after(self, event):
        seen.append('after')
worker = Worker()
bus.handle(worker)
@bus.subscribe('ready', module='publisher', between_handlers=(worker.middle, worker.after))
async def plugin(event):
    seen.append('plugin')
""", seen=seen)
    producer = load("publisher", """
def publish():
    return bus.post_and_wait(event_name='ready', context=NotificationDTO(), time_out=1)
""")
    await producer["publish"]()
    assert seen == ["first", "middle", "plugin", "after", "last"]
    meta = bus.get_handler_meta(consumer["worker"].middle)
    assert meta["between_handlers"] == ("consumer.first", "consumer.last")


async def test_async_group_removal_captures_caller_and_drains_object_handlers(sources):
    _, load = sources
    entered = asyncio.Event()
    release = asyncio.Event()
    consumer = load("consumer", """
@bus.subscriber
class Worker:
    @bus.handles('ready', module='publisher')
    async def process(self, event):
        entered.set()
        await release.wait()
worker = Worker()
bus.handle(worker)
def stop():
    return bus.aunsubscribe()
""", entered=entered, release=release)
    load("other", """
@bus.subscribe('ready', module='publisher')
async def independent(event):
    pass
""")
    producer = load("publisher", """
def publish():
    return bus.post_and_wait(event_name='ready', context=NotificationDTO(), time_out=1)
""")
    pending = asyncio.create_task(producer["publish"]())
    await asyncio.wait_for(entered.wait(), 1)
    stopping = asyncio.create_task(consumer["stop"]())
    try:
        await asyncio.sleep(0)
        assert not stopping.done()
        assert not bus.is_registered(consumer["worker"].process)
        assert bus.is_registered("independent", module="other")
    finally:
        release.set()
        await pending
        await stopping


def test_object_subscription_group_is_automatic():
    with pytest.raises(TypeError, match="group"):
        bus.handles("ready", module="publisher", group="manual")


@pytest.mark.parametrize("publication", ["post_event", "post_and_wait"])
async def test_important_retry_preserves_payload_and_waits_for_acceptance(sources, publication):
    from alira.kernel.comlink import EventType

    _, load = sources
    attempts = []
    callbacks = []
    once = AsyncMock()
    blocked = AsyncMock()

    async def retry(event):
        attempts.append(event)
        event.context.request["attempts"] += 1
        if len(attempts) == 2:
            event.accept()

    async def accepted(event):
        await asyncio.sleep(0)
        callbacks.append(event)

    load("consumer", """
bus.subscribe('retry', module='publisher', idempotent='depends_on')(retry)
bus.subscribe('retry', module='publisher', name='once', priority=2)(once)
bus.subscribe('retry', module='publisher', depends_on='missing')(blocked)
bus.subscribe('retry', module='publisher', depends_on='consumer.retry',
              idempotent='depends_on', on_accepted=accepted)(observer)
""", retry=retry, accepted=accepted, observer=AsyncMock(), once=once, blocked=blocked)
    producer = load("publisher", """
def publish(payload):
    return getattr(bus, publication)(event_name='retry', context=payload,
        event_type={EventType.IMPORTANT, EventType.TRANSIENT})
""", publication=publication, EventType=EventType)
    payload = ReqRespDTO(request={"attempts": 0})
    async with bus.expect_event("retry", module="publisher", point="processed", time_out=1) as waiter:
        result = await producer["publish"](payload)
        completed = await waiter.wait()
    assert len(attempts) == 2
    assert attempts[0] is attempts[1] is completed
    assert completed.context is payload
    assert payload.request == {"attempts": 2}
    assert completed.accepted
    assert completed.is_type(EventType.IMPORTANT)
    assert completed.is_type(EventType.TRANSIENT)
    assert callbacks == [completed]
    once.assert_awaited_once()
    blocked.assert_not_awaited()
    if publication == "post_and_wait":
        assert result is completed


@pytest.mark.parametrize("declaration", ["subscribe", "handles"])
@pytest.mark.parametrize("reference", ["name", "method"])
@pytest.mark.parametrize("predecessor_module", ["consumer", "other"])
async def test_depends_on_preserves_full_names_and_cross_module_method_references(
    sources, declaration, reference, predecessor_module,
):
    _, load = sources
    observed = []
    predecessor = load(predecessor_module, """
@bus.subscriber
class Predecessor:
    @bus.handles('dependency', module='publisher', priority=2)
    async def prepare(self, event):
        observed.append('prepare')
predecessor = Predecessor()
async def prepare(event):
    observed.append('prepare')
if reference == 'name':
    bus.subscribe('dependency', module='publisher', name='prepare', priority=2)(prepare)
else:
    bus.handle(predecessor)
""", observed=observed, reference=reference)["predecessor"]
    dependency = f"{predecessor_module}.prepare" if reference == "name" else predecessor.prepare
    namespace = load("consumer", """
if declaration == 'subscribe':
    @bus.subscribe('dependency', module='publisher', depends_on=dependency, idempotent='depends_on')
    async def consume(event):
        observed.append('consume')
else:
    @bus.subscriber
    class Consumer:
        @bus.handles('dependency', module='publisher', depends_on=dependency, idempotent='depends_on')
        async def consume(self, event):
            observed.append('consume')
    consumer = Consumer()
    bus.handle(consumer)
""", observed=observed, dependency=dependency, declaration=declaration)
    producer = load("publisher", """
def publish():
    return bus.post_and_wait(event_name='dependency', context=NotificationDTO(), time_out=1)
""")
    event = await producer["publish"]()
    assert not event.has_error
    assert observed == ["prepare", "consume"]
    target = "consume" if declaration == "subscribe" else namespace["consumer"].consume
    meta = bus.get_handler_meta(target, module="consumer") if isinstance(target, str) else bus.get_handler_meta(target)
    assert meta["idempotent"] == "depends_on"
    if reference == "name":
        assert meta["depends_on"] == dependency
    else:
        assert meta["depends_on"] == bus.get_handler_meta(predecessor.prepare)["name"]
