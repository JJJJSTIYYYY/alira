"""Declarative discovery, constructor injection, namespaced dispatch and ownership."""

import asyncio
from concurrent.futures import Future

import pytest

from alira.modules.database.src.runtime import _StoreRuntime
from alira.modules.database.src.services import base as declarations
from alira.modules.database.src.services.base import query, service


@pytest.fixture
def registry(monkeypatch):
    monkeypatch.setattr(declarations, "_registry", {})


def runtime():
    return _StoreRuntime(db_path=":memory:", cache_max_size=8, worker_count=1)


async def execute_query(store, action, payload=None):
    result = Future()
    store.submit(result, action, {} if payload is None else payload)
    return await asyncio.wrap_future(result)


def test_declaration_is_inert_and_names_and_aliases_are_unique(registry):
    constructed = []

    @service(name="named")
    class Named:
        def __init__(self):
            constructed.append(self)

        @query(name="alias")
        async def python_name(self, payload):
            return {"success": True, "messages": payload}

    assert not constructed
    (definition,) = declarations.get_service_definitions()
    assert definition.cls is Named
    assert definition.handlers == {"alias": "python_name"}
    with pytest.raises(ValueError, match="Duplicate service name"):
        service(name="named")(Named)
    with pytest.raises(ValueError, match="Duplicate service handler"):

        @service(name="duplicate")
        class Duplicate:
            @query(name="same")
            async def first(self, payload): ...
            @query(name="same")
            async def second(self, payload): ...


@pytest.mark.parametrize("name", ["", "service.handler", "with space"])
def test_invalid_names_are_rejected(name, registry):
    with pytest.raises(ValueError):
        service(name=name)

    async def operation(payload): ...

    with pytest.raises(ValueError):
        query(name=name)(operation)


def test_handlers_require_async_functions():
    with pytest.raises(TypeError, match="must be async"):
        query(lambda payload: payload)


def test_inherited_handlers_and_undecorated_overrides(registry):
    class Parent:
        @query
        async def visible(self, payload): ...
        @query
        async def hidden(self, payload): ...

    @service(name="child")
    class Child(Parent):
        async def hidden(self, payload): ...

    (definition,) = declarations.get_service_definitions()
    assert definition.handlers == {"visible": "visible"}


async def test_constructor_dependencies_alias_dispatch_and_instance_scope(registry):
    @service(name="dependency")
    class Dependency:
        pass

    @service(name="first")
    class Consumer:
        def __init__(self, dependency: Dependency):
            self.dependency = dependency

        @query(name="lookup")
        async def python_name(self, payload):
            return {"success": True, "messages": payload}

        async def private(self, payload):
            raise AssertionError("must not expose undecorated method")

    @service(name="second")
    class Second:
        @query(name="lookup")
        async def other(self, payload):
            return {"success": True, "messages": "second"}

    one, two = runtime(), runtime()
    assert one.get_service("first").dependency is one.get_service("dependency")
    assert one.get_service("dependency") is not two.get_service("dependency")
    await one.start()
    try:
        assert await execute_query(one, "first.lookup", {"value": 1}) == {
            "success": True,
            "code": 0,
            "messages": {"value": 1},
        }
        assert (await execute_query(one, "second.lookup"))["messages"] == "second"
        for action in (
            "lookup",
            "first.python_name",
            "first.private",
            "missing.lookup",
            "first.lookup.extra",
        ):
            assert (await execute_query(one, action))["code"] == 1002
    finally:
        await one.stop()
        await two.stop()


def test_missing_and_circular_dependencies_fail_before_startup(registry):
    class Missing:
        pass

    @service(name="consumer")
    class Consumer:
        def __init__(self, dependency: Missing): ...

    with pytest.raises(ValueError, match="Unregistered dependency Consumer.dependency"):
        runtime()
    declarations._registry.clear()

    @service(name="first")
    class First:
        def __init__(self, dependency): ...

    @service(name="second")
    class Second:
        def __init__(self, dependency: First): ...

    First.__init__.__annotations__["dependency"] = Second
    with pytest.raises(
        ValueError, match="Circular service dependency: First -> Second -> First"
    ):
        runtime()


async def test_partial_startup_and_failed_cleanup_close_dependencies(registry):
    events = []

    @service(name="base")
    class Base:
        async def start(self):
            events.append("base-start")

        async def stop(self):
            events.append("base-stop")

    @service(name="dependent")
    class Dependent:
        def __init__(self, dependency: Base):
            self.dependency = dependency

        async def start(self):
            events.append("dependent-start")
            raise RuntimeError("startup failed")

        async def stop(self):
            events.append("dependent-stop")
            raise RuntimeError("cleanup failed")

    store = runtime()
    with pytest.raises(RuntimeError, match="startup failed"):
        await store.start()
    with pytest.raises(ExceptionGroup, match="Store shutdown failed"):
        await store.stop()
    assert events == ["base-start", "dependent-start", "dependent-stop", "base-stop"]
    await store.stop()


async def test_real_grouped_services_share_resources_and_runtime_restarts_cleanly():
    store = runtime()
    connection = store.get_service("database")
    cache = store.get_service("cache")
    assert set(store._services) == {
        "database",
        "cache",
        "account",
        "context",
        "integration",
        "schedule",
        "files",
    }
    for name in ("account", "context", "integration", "schedule"):
        assert store.get_service(name).connection is connection
    for name in ("account", "context", "integration"):
        assert store.get_service(name).cache is cache
    await store.start()
    try:
        assert (
            await execute_query(
                store,
                "account.create_user",
                {"user_name": "alice", "password": "test-password"},
            )
        )["code"] == 0
        cache.set("temporary", 1)
    finally:
        await store.stop()
    assert connection.engine is None
    assert len(cache) == 0
    await store.start()
    try:
        assert (await execute_query(store, "account.list_all_user"))["messages"] == []
    finally:
        await store.stop()


async def test_cancelled_service_cleanup_still_closes_dependencies(registry):
    closed = []

    @service(name="base")
    class Base:
        async def start(self):
            pass

        async def stop(self):
            closed.append("base")

    @service(name="dependent")
    class Dependent:
        def __init__(self, dependency: Base):
            self.dependency = dependency

        async def start(self):
            pass

        async def stop(self):
            raise asyncio.CancelledError

    store = runtime()
    await store.start()
    with pytest.raises(asyncio.CancelledError):
        await store.stop()
    assert closed == ["base"]
    await store.stop()
