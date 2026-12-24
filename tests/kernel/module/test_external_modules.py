"""Independent repositories retain their locations across manager processes."""

import asyncio
import importlib
import sys
from types import ModuleType
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from alira.kernel.comlink import ApixEvent, subscribe, unsubscribe
from alira.kernel.module import DependencyError
from alira.kernel.module.metadata import module_metadata_manager


@pytest.fixture
def external_manager(tmp_path, monkeypatch, module_manager_factory):
    package = f"external_{uuid4().hex}"
    builtins = tmp_path / package
    builtins.mkdir()
    (builtins / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(builtins, package=package)
    monkeypatch.setattr(manager._dependencies, "install", AsyncMock())
    finders = sys.meta_path[:]
    yield manager
    sys.meta_path[:] = finders
    for name in list(sys.modules):
        if name == package or name.startswith(package + "."):
            del sys.modules[name]


def repository(path, name, *, required=()):
    (path / "src/shared").mkdir(parents=True)
    (path / "src/shared/events.py").write_text(f'EVENT = "{name}.ready"\n')
    (path / "main.py").write_text(
        "from alira.kernel.module import BaseModule\n"
        "class Module(BaseModule): pass\n"
    )
    (path / "module.yaml").write_text(
        f"name: {name!r}\nversion: '1.0'\nrequired_modules: {list(required)!r}\n"
    )
    return path


async def test_separate_repositories_load_relative_and_shared_imports_after_restart(
    external_manager, tmp_path, monkeypatch, module_manager_factory
):
    manager = external_manager
    base = repository(tmp_path / "repos/provider-checkout", "provider")
    child = repository(
        tmp_path / "another/consumer-repo", "consumer", required=["provider>=1"]
    )
    (base / "src/shared/events.py").write_text('EVENT = "provider.changed"\n')
    (child / "src/worker.py").write_text(
        f"from {manager.package}.provider.src.shared.events import EVENT\n"
        "from .shared.events import EVENT as OWN_EVENT\n"
    )
    await manager.add(str(child), str(base), no_sync=True)
    await manager.lock(check=True)
    records = manager._dependencies.ledger.read()["modules"]
    assert records["provider"]["source"]["path"] == str(base)
    assert records["consumer"]["source"]["path"] == str(child)
    assert not (manager.modules_dir / "provider").exists()
    assert not (base / "__init__.py").exists()

    monkeypatch.chdir(tmp_path / "repos")
    restarted = module_manager_factory(manager.modules_dir, package=manager.package)
    restarted._dependencies.ledger = manager._dependencies.ledger
    restarted.discover()
    await restarted._start_modules("consumer", verify_dependencies=False)
    assert restarted.loaded == {"provider", "consumer"}
    worker = importlib.import_module(f"{manager.package}.consumer.src.worker")
    assert worker.EVENT == "provider.changed"
    assert worker.OWN_EVENT == "consumer.ready"
    assert restarted.modules["consumer"].requirements == []
    await restarted.stop()


async def test_selected_manifests_precede_entry_imports_and_bind_declaration_groups(
    external_manager, tmp_path,
):
    from alira.kernel.comlink import bus

    manager = external_manager
    base = repository(tmp_path / "provider-repo", "provider")
    child = repository(tmp_path / "consumer-repo", "consumer", required=["provider"])
    unrelated = repository(manager.modules_dir / "unrelated", "unrelated")
    (unrelated / "module.yaml").write_text("invalid: [")
    (unrelated / "main.py").write_text("raise AssertionError('unselected entry imported')")
    (child / "src/listener.py").write_text(
        "from alira.kernel.comlink import bus\n"
        "@bus.subscriber\n"
        "class Listener:\n"
        "    @bus.handles('ready', module='provider')\n"
        "    async def receive(self, event): pass\n"
    )
    (base / "main.py").write_text(
        "from alira.kernel.module import BaseModule\n"
        f"from {manager.package}.consumer.src.listener import Listener\n"
        "class Provider(BaseModule): pass\n"
        "Alias = Provider\n"
    )
    await manager.add(str(child), str(base), no_sync=True)
    modules = manager.discover(names=["consumer"])
    assert list(modules) == ["provider", "consumer"]
    assert not manager.loaded
    listener = importlib.import_module(f"{manager.package}.consumer.src.listener").Listener()
    assert not bus.is_registered(listener.receive)
    bus.handle(listener)
    assert bus.get_handler_meta(listener.receive)["group"] == "consumer"
    await bus.aunhandle(listener)


def test_invalid_selected_manifest_prevents_any_import_and_can_be_retried(external_manager):
    manager = external_manager
    repository(manager.modules_dir / "valid", "valid")
    other = repository(manager.modules_dir / "other", "other")
    manifest = other / "module.yaml"
    manifest.write_text("name: wrong\nversion: '1'")
    with pytest.raises(DependencyError, match="does not match"):
        manager.discover(names=["valid", "other"])
    assert f"{manager.package}.valid.main" not in sys.modules
    assert not manager.modules
    manifest.write_text("name: other\nversion: '1'")
    assert set(manager.discover(names=["valid", "other"])) == {"valid", "other"}


async def test_manifest_initializes_all_runtime_fields(external_manager, tmp_path):
    manager = external_manager
    root = repository(tmp_path / "different-repo-name", "example")
    (root / "module.yaml").write_text("""name: example
version: '1.2'
description: demo
author: Alex
email: alex@example.org
repository: https://example.org/repo
issue: https://example.org/issues
requirements: ['httpx>=0.28']
required_kernel: '>=3'
""")
    module = manager._runtime.discover({"example": root})["example"]
    assert module.version == "1.2"
    assert module.description == "demo"
    assert module.author == "Alex"
    assert module.email == "alex@example.org"
    assert module.repository == "https://example.org/repo"
    assert module.issue == "https://example.org/issues"
    assert module.required_kernel == ">=3"
    assert module.requirements == ["httpx>=0.28"]


async def test_comlink_owner_is_available_without_discovery(external_manager, tmp_path):
    manager = external_manager
    root = repository(tmp_path / "independent-repository", "example")
    source = root / "src" / "worker.py"
    assert module_metadata_manager.find(source).name == "example"
    assert not manager.modules
    await manager.add(str(root), no_sync=True)
    manager.discover()
    assert module_metadata_manager.find(source).name == "example"


async def test_comlink_uses_manifest_ownership_during_startup(
    external_manager, tmp_path, monkeypatch,
):
    manager = external_manager
    provider = repository(tmp_path / "provider-checkout", "provider")
    consumer = repository(tmp_path / "consumer-checkout", "consumer", required=["provider"])
    (provider / "main.py").write_text(
        "from alira.kernel.module import BaseModule\n"
        "from alira.kernel.comlink import method_comlink\n"
        "@method_comlink('both')\n"
        "async def compute(value):\n"
        "    return value * 2\n"
        "class Module(BaseModule):\n"
        "    async def startup(self):\n"
        "        self.result = await compute(2)\n"
    )
    (consumer / "src/worker.py").write_text(
        "from alira.kernel.comlink import method_comlink\n"
        "@method_comlink('both')\n"
        "async def compute(value):\n"
        "    return value + 1\n"
    )
    (consumer / "main.py").write_text(
        "from alira.kernel.module import BaseModule\n"
        "class Module(BaseModule):\n"
        "    async def startup(self):\n"
        f"        from {manager.package}.provider.main import compute as provider_compute\n"
        "        from .src.worker import compute\n"
        "        self.result = (await provider_compute(3), await compute(4))\n"
    )
    await manager.add(str(provider), str(consumer), no_sync=True)
    events = []

    @subscribe("*.compute.*", group="external-comlink")
    async def record(event: ApixEvent):
        events.append(event.event_name)

    try:
        manager.discover()
        assert events == []
        monkeypatch.chdir(tmp_path)
        await manager._start_modules("consumer", verify_dependencies=False)
        assert manager.loaded == {"provider", "consumer"}
        assert manager.modules["provider"].result == 4
        assert manager.modules["consumer"].result == (6, 5)
        assert events == [
            "provider.compute.entry",
            "provider.compute.exit",
            "provider.compute.entry",
            "provider.compute.exit",
            "consumer.compute.entry",
            "consumer.compute.exit",
        ]
    finally:
        await manager.stop()
        unsubscribe(group="external-comlink")


async def test_remove_keeps_external_git_repository(external_manager, tmp_path):
    manager = external_manager
    root = await manager.init(tmp_path / "example")
    # No Python requirements means no resolver subprocess is needed here.
    await manager.add(str(root), no_sync=True)
    await manager.remove("example", no_sync=True)
    assert (root / ".git").is_dir()
    assert (root / "main.py").is_file()
    assert manager.list() == {}


async def test_duplicate_names_and_missing_local_repositories_are_rejected(
    external_manager, tmp_path
):
    manager = external_manager
    first = repository(tmp_path / "first", "same")
    second = repository(tmp_path / "second", "same")
    await manager.add(str(first), no_sync=True)
    before = manager._dependencies.ledger.snapshot()
    with pytest.raises(DependencyError, match="another source"):
        await manager.add(str(second), no_sync=True)
    assert manager._dependencies.ledger.snapshot() == before
    (first / "main.py").unlink()
    with pytest.raises(DependencyError, match="source is missing"):
        await manager.lock(check=True)
    with pytest.raises(DependencyError, match="source is missing"):
        manager.discover()


async def test_local_source_with_builtin_name_cannot_shadow_builtin(
    external_manager, tmp_path
):
    manager = external_manager
    repository(manager.modules_dir / "same", "same")
    external = repository(tmp_path / "other", "same")
    with pytest.raises(DependencyError, match="Duplicate module name"):
        await manager.add(str(external), no_sync=True)
    assert not manager.deployments


async def test_batch_rejects_repositories_declaring_the_same_name(
    external_manager, tmp_path
):
    first = repository(tmp_path / "first", "same")
    second = repository(tmp_path / "second", "same")
    with pytest.raises(DependencyError, match="Duplicate module name"):
        await external_manager.add(str(first), str(second), no_sync=True)
    assert not external_manager.deployments


async def test_adding_a_registered_name_is_independent_of_cwd(
    external_manager, tmp_path, monkeypatch
):
    root = repository(tmp_path / "example", "example")
    await external_manager.add(str(root), no_sync=True)
    monkeypatch.chdir(tmp_path)

    await external_manager.add("example", no_sync=True)

    assert external_manager.list() == {"example": "1.0"}


@pytest.mark.parametrize("operation", ["add", "install"])
async def test_local_source_paths_resolve_relative_to_cwd(
    external_manager, tmp_path, monkeypatch, operation
):
    manager = external_manager
    root = repository(tmp_path / "repos" / "example", "example")
    monkeypatch.chdir(tmp_path / "repos")

    await getattr(manager, operation)("./example", no_sync=True)

    assert manager.list() == {"example": "1.0"}
    record = manager._dependencies.ledger.read()["modules"]["example"]
    assert record["source"] == {"type": "directory", "path": str(root)}


async def test_existing_builtin_can_be_readded_by_its_absolute_location(
    external_manager,
):
    manager = external_manager
    root = repository(manager.modules_dir / "example", "example")
    await manager.add("example", no_sync=True)

    await manager.add(str(root), no_sync=True)

    assert manager.list() == {"example": "1.0"}
    assert manager._runtime.discover({"example": root})["example"].name == "example"


def test_failed_discovery_retries_release_import_hooks(external_manager, tmp_path):
    root = repository(tmp_path / "example", "example")
    (root / "main.py").write_text("raise RuntimeError('entry failed')\n")
    before = list(sys.meta_path)
    for _ in range(3):
        with pytest.raises(RuntimeError, match="entry failed"):
            external_manager._runtime.discover({"example": root})
        assert sys.meta_path == before


def test_existing_nonpackage_import_is_reported_as_a_module_conflict(
    external_manager, tmp_path, monkeypatch
):
    root = repository(tmp_path / "example", "example")
    fullname = f"{external_manager.package}.example"
    monkeypatch.setitem(sys.modules, fullname, ModuleType(fullname))

    with pytest.raises(DependencyError, match="already imported"):
        external_manager._runtime.discover({"example": root})


@pytest.mark.parametrize("no_sync", [False, True])
async def test_frozen_discovery_uses_locked_repository_locations(
    external_manager, tmp_path, monkeypatch, no_sync, module_kernel,
):
    from alira.cli import entrypoint

    manager = external_manager
    first = repository(tmp_path / "first", "example")
    second = repository(tmp_path / "second", "example")
    for root in (first, second):
        with (root / "module.yaml").open("a") as manifest:
            manifest.write(f"description: {root.name}\n")
    await manager.add(str(first), no_sync=True)
    ledger = manager._dependencies.ledger
    declaration = ledger.read()
    declaration["modules"]["example"]["source"]["path"] = str(second)
    ledger.write_declaration(declaration)

    monkeypatch.setattr("alira.cli.application.module_manager", manager)
    loaded = asyncio.Event()
    load = manager._start_modules

    async def loading(*names, **options):
        await load(*names, **options)
        loaded.set()

    monkeypatch.setattr(manager, "_start_modules", loading)
    arguments = ["run", "example", "--frozen"]
    if no_sync:
        arguments.append("--no-sync")
    task = asyncio.create_task(entrypoint.run(arguments))
    try:
        await asyncio.wait_for(loaded.wait(), 2)
        assert manager.modules["example"].description == "first"
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
