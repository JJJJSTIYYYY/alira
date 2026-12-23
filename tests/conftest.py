"""Isolate application graphs and asynchronous work through core closure."""

import asyncio
import importlib
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
import pytest_asyncio
from apixis import close_core
from apixis.core.graph import NodeGraph

from alira.kernel import auto_init
from alira.kernel.comlink import ComlinkBus
from alira.kernel.lifespan import AutoInit
from alira.kernel.lifespan.resource_cleaner import ResourceCleaner
from alira.kernel.module import ModuleManager
from alira.kernel.module.dependencies.ledger import DependencyLedger
from alira.kernel.module.metadata import (
    ModuleSpec,
    module_metadata_manager,
)
from alira.shared.application import config
from alira.shared.logger import logger


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def computer_pool():
    """Share real child processes across tests that explicitly need computation."""
    from alira.shared.computer import Computer

    instance = Computer._new_for_tests()
    try:
        await instance.start()
        yield instance
    finally:
        await instance.stop()


@pytest.fixture
def database_computer(computer_pool, monkeypatch):
    """Use the isolated calculation pool for database services and integrations."""
    for name in ("account", "context", "files"):
        module = importlib.import_module(
            f"alira.modules.database.src.services.{name}.service"
        )
        monkeypatch.setattr(module, "computer", computer_pool)
    return computer_pool


@pytest.fixture(scope="session", autouse=True)
def runtime_log_directory(tmp_path_factory):
    """Keep process-global diagnostic output out of the user's data directory."""
    writer = logger._writer
    original = writer.root
    writer.root = tmp_path_factory.mktemp("runtime-logs")
    try:
        yield
    finally:
        writer.stop()
        writer.root = original


@pytest.fixture(scope="session", autouse=True)
def runtime_temporary_directory(tmp_path_factory):
    """Keep kernel temporary work out of the user's application directory."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            config, "ALIRA_HOME_TMP", str(tmp_path_factory.mktemp("runtime-tmp") / "tmp")
        )
        yield


@pytest.fixture(autouse=True)
def runtime_projects_directory(tmp_path, monkeypatch):
    """Isolate state namespaces and publication receipts for each test."""
    monkeypatch.setattr(config, "ALIRA_HOME_PROJECTS", str(tmp_path / "projects"))


@pytest.fixture(autouse=True)
def metadata_manager(monkeypatch):
    """Each test starts with an empty process metadata snapshot."""
    monkeypatch.setattr(module_metadata_manager, "_modules", {})
    return module_metadata_manager


@pytest.fixture
def module_manager_factory(tmp_path):
    sequence = 0

    def create(modules_dir=None, *, package="alira.modules"):
        nonlocal sequence
        state_dir = tmp_path / f"module-state-{sequence}"
        sequence += 1
        manager = ModuleManager._new_for_tests()
        manager._dependencies.ledger = DependencyLedger(state_dir)
        manager.modules_dir = (
            Path(modules_dir) if modules_dir is not None else manager.modules_dir
        )
        manager.package = package
        return manager

    return create


@pytest.fixture
def comlink_test_sources(monkeypatch):
    """Give test-owned source files a module namespace without a module manager."""

    def assign(directory: Path, name: str):
        spec = ModuleSpec(name=name, version="1", directory=directory)
        find = module_metadata_manager.find

        def lookup(source):
            if Path(source).is_relative_to(directory):
                return spec
            return find(source)

        monkeypatch.setattr(module_metadata_manager, "find", lookup)

    return assign


@pytest.fixture
def auto_init_factory():
    return AutoInit._new_for_tests


@pytest.fixture
def resource_cleaner_factory():
    return ResourceCleaner._new_for_tests


@pytest_asyncio.fixture
async def core_lifecycle(auto_init_factory):
    """Use real core services without starting unrelated application storage."""

    registry = auto_init_factory()
    registry.register(logger)
    registry.register(ComlinkBus())
    try:
        yield registry
    finally:
        await registry.stop()


@pytest.fixture
def kernel_lifecycle(core_lifecycle):
    @asynccontextmanager
    async def lifecycle():
        await core_lifecycle.start()
        try:
            yield core_lifecycle
        finally:
            await core_lifecycle.stop()

    return lifecycle


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def cleanup_event_runtime(event_runtime_capacity, monkeypatch):
    """Retire graphs and managers, close the core, then cancel test-owned tasks."""
    if event_runtime_capacity is not None:
        loop_module = importlib.import_module("apixis.core.event.event_loop")
        monkeypatch.setattr(
            loop_module, "EVENT_LOOP_BACKPRESSURE", event_runtime_capacity
        )
    graphs = []
    managers = []
    original_services = list(auto_init._services)
    original_init = NodeGraph.__init__

    def track_graph(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        graphs.append(self)

    monkeypatch.setattr(NodeGraph, "__init__", track_graph)
    # Collection imports the tool implementation for tool/agent test suites.
    # Pure kernel tests must not import optional business dependencies for cleanup.
    tool_module = sys.modules.get("alira.modules.tool.src.utils.manager")
    if tool_module is not None:
        original_manager_init = tool_module.ToolManager.__init__

        def track_manager(self, *args, **kwargs):
            original_manager_init(self, *args, **kwargs)
            managers.append(self)

        monkeypatch.setattr(tool_module.ToolManager, "__init__", track_manager)
    baseline = asyncio.all_tasks()
    await ComlinkBus().start()
    try:
        yield
    finally:
        for graph in reversed(graphs):
            graph.decompose(force=True)
        for manager in reversed(managers):
            await manager.stop()
        auto_init._services[:] = original_services
        await close_core()
        tasks = asyncio.all_tasks() - baseline - {asyncio.current_task()}
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture
def event_runtime_capacity():
    """Use ordinary runtime limits unless a boundary test requests a new core."""
    return
