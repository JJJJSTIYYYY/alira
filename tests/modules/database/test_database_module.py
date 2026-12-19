"""Built-in declaration discovery and ownership of the store lifecycle."""

import subprocess
import sys
import threading
from pathlib import Path

import pytest

from alira._version import __version__
from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.kernel.module.metadata import ModuleMetadataManager
from alira.modules.agent.src.shared.events import (
    AGENT_GENERATION_CREATE,
    GenerationCreateRequest,
)
from alira.modules.database.main import DatabaseModule
from alira.modules.database.src import StoreManager
from alira.modules.database.src.services.database import DatabaseConnection


@pytest.fixture
async def store(tmp_path, monkeypatch):
    from alira.modules.database.src import database_host as host_module

    manager = StoreManager(
        db_path=tmp_path / "store.sqlite3",
    )
    host = host_module.DatabaseHost(manager)
    monkeypatch.setattr(host_module, "DatabaseHost", lambda: host)
    try:
        yield manager
    finally:
        await manager.stop()


def test_declaration_is_static_and_does_not_import_or_start_business_services():
    script = """
import sys
import threading
from alira.kernel.lifespan import auto_init

threads = set(threading.enumerate())
from alira.kernel.module import module_manager
modules = module_manager.discover(names=["agent"])
module, agent = modules["database"], modules["agent"]
assert module.name == "database"
assert agent.required_modules == ["database"]
assert module.required_modules == []
assert module._runtime is None
assert auto_init._services == []
assert set(threading.enumerate()) == threads
assert 'alira.modules.database.src' not in sys.modules
assert 'alira.modules.database.config' not in sys.modules
assert 'alira.modules.agent.src' not in sys.modules
assert not any(name in sys.modules for name in ('sqlalchemy', 'my_llm', 'pydantic'))
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )
    directory = Path(__file__).resolve().parents[3] / "src/alira/modules/database"
    spec = ModuleMetadataManager._new_for_tests().read(directory, name="database")
    assert spec.version == __version__
    assert "aiosqlite>=0.21.0" in spec.requirements
    assert spec.required_modules == []


def test_shared_store_event_can_be_imported_without_business_implementations():
    script = """
import sys
from alira.modules.database.src.shared.events import DATABASE_QUERY
assert DATABASE_QUERY == "store.query"
assert 'alira.modules.database.src.manager' not in sys.modules
assert 'alira.modules.database.config' not in sys.modules
assert 'alira.modules.agent.src' not in sys.modules
assert not any(name in sys.modules for name in ('sqlalchemy', 'my_llm', 'pydantic'))
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )


def test_declarations_import_is_lightweight_and_manager_construction_is_inert():
    script = """
import sys
import threading
from alira.modules.database.src.services.base import get_service_definitions, query, service

assert get_service_definitions() == ()
assert not any(name in sys.modules for name in ("sqlalchemy", "my_llm", "pydantic"))
assert "alira.modules.database.src.services.account" not in sys.modules

threads = set(threading.enumerate())
from alira.modules.database.src import StoreManager
manager = StoreManager(db_path=":memory:")
assert manager._state is None
assert set(threading.enumerate()) == threads
"""
    subprocess.run(
        [sys.executable, "-c", script],
        check=True,
        capture_output=True,
        text=True,
    )


async def test_builtin_discovery_load_health_and_kernel_shutdown(
    store,
    core_lifecycle,
    module_manager_factory,
    kernel_lifecycle,
):
    manager = module_manager_factory()
    manager.discover(names=["database"])
    core_lifecycle.register(manager)
    async with kernel_lifecycle.lifespan():
        assert "database" in manager.modules
        assert "database" not in manager.unavailable
        assert not store.is_running
        assert not (await manager.check_health("database"))["database"]["health"]
        assert store._state is None
        # Package deployment is covered by kernel tests; use the dependencies
        # already installed for the database integration suite.
        await manager.load("database", verify_dependencies=False)
        assert manager.loaded == {"database"}
        assert manager.modules["database"]._runtime._store is store
        assert store.is_running
        assert (await manager.check_health("database"))["database"]["health"]
        result = await store.query(
            "account.create_user",
            {"user_name": "module-user", "password": "test-password"},
        )
        assert result["code"] == 0
        assert result["messages"]["user_name"] == "module-user"
        state = store._state
        assert state.thread.is_alive()
    assert not manager.loaded
    assert not state.thread.is_alive()
    assert state.loop.is_closed()
    assert store._state is None
    assert not store.is_running
    assert manager.modules["database"]._runtime is None
    assert not (await manager.check_health("database"))["database"]["health"]


async def test_failed_startup_cleans_partial_store_and_reports_unhealthy(
    store,
    tmp_path,
    monkeypatch,
    module_manager_factory,
):
    async def fail_start(_):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(DatabaseConnection, "start", fail_start)
    manager = module_manager_factory(tmp_path)
    module = DatabaseModule("database", "1")
    manager.register(module)
    try:
        await manager.load("database", verify_dependencies=False)
        assert not manager.loaded
        assert module._runtime is None
        assert not (await module.health())["health"]
        assert not store.is_running
        assert store._state is None
        assert not any(
            thread.name == f"alira-store-{id(store):x}"
            for thread in threading.enumerate()
        )
        assert not (tmp_path / "cache.json").exists()
    finally:
        await manager.stop()


async def test_loading_agent_starts_database_before_generation_requests(
    store,
    core_lifecycle,
    module_manager_factory,
    kernel_lifecycle,
    comlink_test_sources,
):
    manager = module_manager_factory()
    comlink_test_sources(Path(__file__).resolve().parent, "caller")
    core_lifecycle.register(manager)
    async with kernel_lifecycle.lifespan():
        await manager.load("agent", verify_dependencies=False)
        assert manager.loaded == {"agent", "database"}
        assert store.is_running
        user = (
            await store.query(
                "account.create_user",
                {"user_name": "agent-user", "password": "test-password"},
            )
        )["messages"]
        conversation = (
            await store.query(
                "account.create_conversation",
                {"user_uid": user["user_uid"]},
            )
        )["messages"]
        event = await bus.post_and_wait(
            event_name=AGENT_GENERATION_CREATE,
            context=ReqRespDTO(
                request=GenerationCreateRequest(
                    config={"sandbox": None},
                    identity={
                        "id": user["user_uid"],
                        "name": user["user_name"],
                        "platform": "test",
                        "conversation_uid": conversation["conversation_uid"],
                    },
                )
            ),
            time_out=2,
        )
        assert get_result(event).generation.status == "pending"
        database_host = manager.modules["database"]._runtime
        agent_host = manager.modules["agent"]._runtime
        assert bus.is_registered(database_host.handle_query)
        assert bus.is_registered(agent_host.handle_generation_create)
    assert not store.is_running
    assert not bus.is_registered(database_host.handle_query)
    assert not bus.is_registered(agent_host.handle_generation_create)
