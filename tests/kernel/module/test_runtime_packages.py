"""Runtime package references follow module declarations, independently of startup."""

import asyncio
import os
import sys
from importlib import import_module
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from alira.kernel import (
    BaseModule,
    DependencyError,
    ModuleLoadError,
    ModuleUnloadPlan,
    RuntimePackageInfo,
    UnloadedModule,
)


@pytest.fixture
def package_modules(tmp_path, monkeypatch, module_manager_factory):
    package = f"packages_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    installed = Mock(return_value={"demo-pkg": "1", "other-pkg": "2"})
    monkeypatch.setattr(manager._dependencies, "installed", installed)

    def create(name, requirements=(), *, required=(), entry=None):
        directory = root / name
        directory.mkdir()
        (directory / "module.yaml").write_text(
            f"name: {name}\nversion: '1'\nrequirements: {list(requirements)!r}\n"
            f"required_modules: {list(required)!r}\n"
        )
        (directory / "main.py").write_text(
            entry if entry is not None else
            "from alira.kernel.module import BaseModule\nclass Module(BaseModule): pass\n"
        )
        return directory

    return manager, create, installed


async def test_shared_package_references_are_independent_and_preserve_versions(
    monkeypatch, module_manager_factory,
):
    manager = module_manager_factory()
    installed = Mock(return_value={"demo-pkg": "1.0", "other-pkg": "2.0"})
    monkeypatch.setattr(manager._dependencies, "installed", installed)
    await manager.start()

    assert manager._acquire_pkg("Demo_Pkg", "first") == 1
    assert manager._acquire_pkg("demo.pkg", "first") == 1
    assert manager._acquire_pkg("demo.pkg", "second") == 2
    with pytest.raises(ValueError):
        manager._release_pkg("demo-pkg", "third")
    assert manager._acquire_pkg("other-pkg", "first") == 1
    assert manager._release_pkg("DEMO-PKG", "second") == 1

    installed.return_value = {"demo-pkg": "3.0"}
    await manager.start()
    assert manager._release_pkg("demo-pkg", "first") == 0
    assert manager._runtime_packages["demo-pkg"].version == "1.0"
    assert manager._acquire_pkg("demo-pkg", "first") == 1
    assert manager._release_pkg("demo-pkg", "first") == 0
    assert manager._release_pkg("other-pkg", "first") == 0
    installed.assert_called_once_with()


async def test_release_cannot_make_reference_count_negative(
    monkeypatch, module_manager_factory,
):
    manager = module_manager_factory()
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1"})
    await manager.start()

    with pytest.raises(ValueError, match="no acquired references"):
        manager._release_pkg("demo-pkg", "first")
    assert manager._acquire_pkg("demo-pkg", "first") == 1
    assert manager._release_pkg("demo-pkg", "first") == 0
    with pytest.raises(ValueError, match="no acquired references"):
        manager._release_pkg("demo-pkg", "first")
    assert manager._acquire_pkg("demo-pkg", "first") == 1


@pytest.mark.parametrize("operation", ["_acquire_pkg", "_release_pkg"])
async def test_package_references_require_initialized_state(
    monkeypatch, module_manager_factory, operation,
):
    manager = module_manager_factory()
    installed = Mock(return_value={"demo-pkg": "1"})
    monkeypatch.setattr(manager._dependencies, "installed", installed)
    with pytest.raises(RuntimeError, match="start.*discover"):
        getattr(manager, operation)("demo-pkg", "first")
    installed.assert_not_called()

    await manager.start()
    assert manager._acquire_pkg("demo-pkg", "first") == 1
    installed.assert_called_once_with()


async def test_unknown_package_references_preserve_missing_startup_version(
    monkeypatch, module_manager_factory,
):
    manager = module_manager_factory()
    installed = Mock(return_value={})
    monkeypatch.setattr(manager._dependencies, "installed", installed)
    await manager.start()
    with pytest.raises(KeyError, match="missing-pkg"):
        manager._release_pkg("missing_pkg", "first")
    assert manager._acquire_pkg("missing_pkg", "first") == 1
    assert manager._runtime_packages["missing-pkg"].version is None
    assert manager._release_pkg("missing-pkg", "first") == 0
    installed.assert_called_once_with()


async def test_empty_package_snapshot_is_captured_once(
    monkeypatch, module_manager_factory,
):
    manager = module_manager_factory()
    installed = Mock(return_value={})
    monkeypatch.setattr(manager._dependencies, "installed", installed)
    await manager.start()
    installed.return_value = {"new-pkg": "1"}
    await manager.start()
    assert manager._acquire_pkg("new-pkg", "first") == 1
    assert manager._runtime_packages["new-pkg"].version is None
    installed.assert_called_once_with()


async def test_discovery_counts_each_module_once_across_start_and_stop(package_modules):
    manager, create, _ = package_modules
    create("first", ["Demo_Pkg>=1", "demo-pkg[extra]<2", "other-pkg; python_version < '0'"])
    create("second", ["demo-pkg", "other-pkg"], required=["first"])
    manager.discover(names=["first"])
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    assert manager._runtime_packages["other-pkg"].ref_count == 0
    manager.discover(names=["second"], incremental=True)
    manager.discover(names=["second"], incremental=True)
    manager.discover()
    assert manager._runtime_packages["demo-pkg"].ref_count == 2
    assert manager._runtime_packages["other-pkg"].ref_count == 1

    await manager._start_modules(verify_dependencies=False)
    assert manager._runtime_packages["demo-pkg"].ref_count == 2
    await manager.stop()
    assert manager._runtime_packages["demo-pkg"].ref_count == 2
    assert manager._runtime_packages["other-pkg"].ref_count == 1


async def test_entry_without_lifecycle_holds_a_reference(package_modules):
    manager, create, _ = package_modules
    create("regular", ["demo-pkg"])
    create("entry_only", ["demo-pkg"], entry="")
    manager.discover()
    assert manager.unavailable == {"entry_only"}
    assert manager._runtime_packages["demo-pkg"].ref_count == 2
    manager.discover(names=["entry_only"], incremental=True)
    assert manager._runtime_packages["demo-pkg"].ref_count == 2
    await manager.stop()


async def test_failed_discovery_does_not_acquire_new_package_references(package_modules):
    manager, create, _ = package_modules
    create("existing", ["demo-pkg"])
    manager.discover(names=["existing"])
    create("pending", ["demo-pkg"])
    create("broken", ["demo-pkg"], entry="raise RuntimeError('entry failed')\n")
    with pytest.raises(RuntimeError, match="entry failed"):
        manager.discover(names=["pending", "broken"], incremental=True)
    assert set(manager.modules) == {"existing"}
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    await manager.stop()


async def test_failed_startup_and_retry_preserve_references(package_modules):
    manager, create, _ = package_modules
    create("demo", ["demo-pkg"])
    manager.discover()

    async def broken():
        raise RuntimeError("startup failed")

    demo = manager.modules["demo"]
    startup = demo.startup
    demo.startup = broken
    await manager._start_modules(verify_dependencies=False, protect_running=True)
    assert not manager.loaded
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    demo.startup = startup
    await manager._start_modules(verify_dependencies=False, protect_running=True)
    assert manager.loaded == {"demo"}
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    await manager.stop()


async def test_manual_registration_counts_once_before_startup(package_modules):
    manager, _, _ = package_modules
    module = BaseModule("manual", "1", requirements=["Demo_Pkg"])
    manager.register(module)
    manager.register(module)
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    await manager._start_modules(verify_dependencies=False)
    assert manager._runtime_packages["demo-pkg"].ref_count == 1
    await manager.stop()


async def test_later_installation_keeps_missing_version_and_counts_module(package_modules):
    manager, create, installed = package_modules
    create("demo", ["later-pkg>=1"])
    await manager.start()
    installed.return_value = {"later-pkg": "3"}
    manager.discover()
    assert manager._runtime_packages["later-pkg"].ref_count == 1
    assert manager._runtime_packages["later-pkg"].version is None
    directory = manager.modules_dir / "demo"
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['later-pkg>=2']\n"
    )
    assert manager.pypkg_changed()
    installed.assert_called_once_with()
    await manager.stop()


async def test_preview_and_unload_recheck_running_dependents_and_preserve_peers(package_modules):
    manager, create, _ = package_modules
    base = create("base", ["Demo_Pkg", "other-pkg"])
    manifest = base / "module.yaml"
    manifest.write_text(manifest.read_text() + "alias: [core]\n")
    create("child", ["demo.pkg"], required=["base>=1"])
    create("leaf", required=["child"])
    create("peer", ["demo-pkg"])
    await manager.run("core", "peer", no_sync=True)
    peer = manager.modules["peer"]
    first = manager.preview_unload("core", "base")
    assert isinstance(first, ModuleUnloadPlan)
    assert first.targets == ("base",)
    assert not first.dependents
    assert first.packages["demo-pkg"] == RuntimePackageInfo(
        "1", frozenset({"base", "peer"}), frozenset({"peer"}),
    )
    assert first.packages["other-pkg"].remaining_ref_count == 0
    with pytest.raises(TypeError):
        first.packages["other-pkg"] = None

    await manager.run(
        "leaf", protect_running=True, no_sync=True,
        module_args={"child": ["example"]}, module_kwargs={"leaf": {"fast": True}},
    )
    calls = []
    for name, module in manager.modules.items():
        module.shutdown = AsyncMock(side_effect=lambda name=name: calls.append(name))
    plan = manager.preview_unload("core")
    assert plan.dependents == {"child", "leaf"}
    assert not calls
    assert first.packages["demo-pkg"].ref_count == 2

    assert plan.packages["demo-pkg"].ref_count == 3
    assert plan.packages["demo-pkg"].remaining_modules == {"peer"}
    removed = await manager.unload(*first.targets)
    assert tuple(removed) == ("base", "child", "leaf")
    assert all(isinstance(item, UnloadedModule) and item.was_loaded for item in removed.values())
    assert removed["base"].directory == base
    assert removed["child"].required_modules == ["base>=1"]
    assert removed["child"].args == ("example",)
    assert removed["leaf"].kwargs == {"fast": True}
    assert calls == ["leaf", "child", "base"]
    assert manager.loaded == {"peer"}
    assert manager.modules == {"peer": peer}
    assert manager.preview_unload("peer").packages["demo-pkg"].modules == {"peer"}
    await manager.stop()
    assert calls == ["leaf", "child", "base", "peer"]


async def test_unload_then_run_refreshes_only_target_metadata_and_references(package_modules):
    manager, create, installed = package_modules
    demo = create("demo", ["demo-pkg"], required=["base"])
    base = create("base", ["demo-pkg"])
    await manager.run("demo", no_sync=True)
    original = manager.modules["demo"]
    prerequisite = manager.modules["base"]
    prerequisite.startup = AsyncMock()
    finder_count = len(sys.meta_path)
    (demo / "module.yaml").write_text(
        "name: demo\nversion: '2'\nrequired_modules: [base]\nrequirements: [other-pkg]\n"
    )
    (base / "module.yaml").write_text("name: base\nversion: '3'\n")
    assert set(manager.module_changed()) == {"demo", "base"}
    assert manager.preview_unload("demo").packages["demo-pkg"].remaining_ref_count == 1
    removed = await manager.unload("demo")
    assert set(manager.module_changed()) == {"base"}
    assert manager.preview_unload("base").packages["demo-pkg"].ref_count == 1
    await manager.run(*removed, protect_running=True, no_sync=True)
    assert manager.modules["demo"] is not original
    assert manager.modules["demo"].version == "2"
    assert manager.modules["base"] is prerequisite
    prerequisite.startup.assert_not_awaited()
    assert set(manager.module_changed()) == {"base"}
    assert manager.loaded == {"base", "demo"}
    assert set(manager.preview_unload("demo").packages) == {"other-pkg"}
    assert len(sys.meta_path) == finder_count
    installed.assert_called_once_with()
    await manager.stop()


async def test_unload_unstarted_unavailable_and_manual_modules(package_modules):
    manager, create, _ = package_modules
    create("entry_only", ["missing-pkg"], entry="")
    create("ready", ["missing-pkg"])
    manager.discover()
    manual = BaseModule("manual", "1", requirements=["missing-pkg"])
    manual.shutdown = AsyncMock()
    manager.register(manual)
    for names in ((), ("manual", "unknown")):
        with pytest.raises(ModuleLoadError):
            await manager.unload(*names)
    plan = manager.preview_unload("manual", "entry_only")
    package = plan.packages["missing-pkg"]
    assert package.version is None
    assert package.ref_count == 3
    assert package.remaining_modules == {"ready"}
    snapshots = await manager.unload(*plan.targets)
    assert snapshots["manual"].directory is None
    assert snapshots["entry_only"].directory == manager.modules_dir / "entry_only"
    assert not any(item.was_loaded for item in snapshots.values())
    manual.shutdown.assert_not_awaited()
    assert not manager.unavailable
    assert set(manager.modules) == {"ready"}
    with pytest.raises(ModuleLoadError):
        manager.preview_unload("entry_only")
    manager.register(BaseModule("manual", "2"))
    assert manager.modules["manual"].version == "2"
    await manager.stop()
    with pytest.raises(RuntimeError, match="after application stop"):
        await manager.unload("ready")


@pytest.mark.parametrize("cancel", [True, False])
async def test_interrupted_unload_preserves_ownership_and_retry_skips_completed_hooks(
    package_modules, cancel,
):
    manager, create, _ = package_modules
    create("base", ["demo-pkg"])
    create("child", ["demo-pkg"], required=["base"])
    await manager.run("child", no_sync=True)
    base, child = manager.modules["base"], manager.modules["child"]
    targets = ("base",)
    if cancel:
        entered, finish = asyncio.Event(), asyncio.Event()

        async def shutdown():
            entered.set()
            await finish.wait()

        child.shutdown = AsyncMock(side_effect=shutdown)
        unloading = asyncio.create_task(manager.unload(*targets))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            unloading.cancel()
            await asyncio.sleep(0)
            unloading.cancel()
            await asyncio.sleep(0)
            assert not unloading.done()
        finally:
            finish.set()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(unloading, 2)
    else:
        child.shutdown = AsyncMock()
        base.shutdown = AsyncMock(side_effect=RuntimeError("busy"))
        with pytest.raises(ModuleLoadError, match="busy"):
            await manager.unload(*targets)
        base.shutdown = AsyncMock()

    assert manager.loaded == {"base"}
    assert manager.modules == {"base": base, "child": child}
    assert manager.preview_unload(*targets).packages["demo-pkg"].ref_count == 2
    snapshots = await manager.unload(*targets)
    assert snapshots["child"].was_loaded
    assert not manager.modules
    assert not manager.loaded
    await manager.stop()
    child.shutdown.assert_awaited_once()


async def test_unload_last_module_keeps_deployment_for_normal_run(package_modules):
    manager, create, _ = package_modules
    create("demo")
    await manager.add("demo", no_sync=True)
    await manager.run("demo")
    original = manager.modules["demo"]
    try:
        targets = await manager.unload("demo")
        assert manager.deployments == {"demo"}
        assert not manager.loaded
        assert not manager.modules
        await manager.run(*targets, protect_running=True)
        assert manager.loaded == {"demo"}
        assert manager.modules["demo"] is not original
    finally:
        await manager.stop()


async def test_retry_after_failed_discovery_uses_repaired_declarations_and_imports(
    package_modules,
):
    manager, create, _ = package_modules
    base = create("base")
    create("peer")
    await manager.add("base", "peer", no_sync=True)
    await manager.run("base", "peer")
    peer = manager.modules["peer"]
    await manager.unload("base")
    imported = create("temporary")
    create("bad", required=["temporary"], entry="raise RuntimeError('broken entry')\n")
    (base / "module.yaml").write_text(
        "name: base\nversion: '2'\nrequired_modules: [bad]\n"
    )
    await manager.add("base", no_sync=True)
    before = list(sys.meta_path)
    with pytest.raises(RuntimeError, match="broken entry"):
        await manager.run("base", protect_running=True)
    assert sys.meta_path == before
    assert manager.modules == {"peer": peer}
    assert f"{manager.package}.temporary.main" not in sys.modules
    assert not hasattr(sys.modules[manager.package], "temporary")

    (base / "module.yaml").write_text("name: base\nversion: '3'\n")
    (imported / "main.py").write_text("raise RuntimeError('obsolete dependency')\n")
    await manager.add("base", no_sync=True)
    await manager.run("base", protect_running=True)
    assert manager.modules["base"].version == "3"
    assert manager.modules["peer"] is peer
    assert manager.loaded == {"peer", "base"}
    await manager.stop()


async def test_failed_discovery_preserves_new_imports_of_running_prerequisite(package_modules):
    manager, create, _ = package_modules
    base = create("base")
    shared = base / "src" / "shared"
    shared.mkdir(parents=True)
    (shared / "__init__.py").write_text(
        "def __getattr__(name):\n"
        "    if name == 'Model':\n"
        "        from .dto import Model\n"
        "        globals()['Model'] = Model\n"
        "        return Model\n"
        "    raise AttributeError(name)\n"
    )
    (shared / "dto.py").write_text("class Model: pass\n")
    create(
        "broken", required=["base"],
        entry="from ..base.src.shared import Model\nraise RuntimeError('broken entry')\n",
    )
    await manager.run("base", no_sync=True)
    public = import_module(f"{manager.package}.base.src.shared")
    with pytest.raises(RuntimeError, match="broken entry"):
        await manager.run("broken", protect_running=True, no_sync=True)
    assert manager.loaded == {"base"}
    assert public.Model is import_module(f"{public.__name__}.dto").Model
    await manager.stop()


@pytest.mark.parametrize("failure", ["package", "entry", "startup"])
async def test_repaired_import_retries_with_same_size_and_timestamp(package_modules, failure):
    manager, create, _ = package_modules
    entry = "from alira.kernel import BaseModule\nclass Module(BaseModule):\n    pass\n"
    if failure == "startup":
        entry += "    async def startup(self): from . import worker\n"
    elif failure == "entry":
        entry += "from . import worker\n"
    directory = create("demo", entry=entry)
    source = directory / ("__init__.py" if failure == "package" else "worker.py")
    broken = "raise ImportError('broken import')\n"
    source.write_text(broken)
    timestamp = source.stat().st_mtime
    if failure == "startup":
        await manager.run("demo", no_sync=True)
        assert not manager.loaded
    else:
        with pytest.raises(ImportError, match="broken import"):
            await manager.run("demo", no_sync=True)

    source.write_text("pass".ljust(len(broken) - 1) + "\n")
    os.utime(source, (timestamp, timestamp))
    await manager.run("demo", protect_running=True, no_sync=True)
    assert manager.loaded == {"demo"}
    await manager.stop()


async def test_cascade_refreshes_source_and_nested_imports_on_same_timestamp(
    package_modules,
):
    manager, create, _ = package_modules
    base = create("base")
    child = create(
        "child", required=["base"],
        entry=(
            "from alira.kernel import BaseModule\n"
            "from .value import VALUE\n"
            "class Module(BaseModule):\n"
            "    async def startup(self): self.value = (1, VALUE)\n"
        ),
    )
    (child / "value.py").write_text("VALUE = 1\n")
    await manager.run("child", no_sync=True)
    old = manager.modules["child"]
    assert old.value == (1, 1)
    for path in (child / "main.py", child / "value.py"):
        timestamp = path.stat().st_mtime
        path.write_text(path.read_text().replace("1", "2"))
        os.utime(path, (timestamp, timestamp))
    removed = await manager.unload("base")
    assert removed["base"].directory == base
    await manager.run(*removed, no_sync=True, protect_running=True)
    assert manager.modules["child"].value == (2, 2)
    assert old.value == (1, 1)
    await manager.stop()


async def test_alias_conflict_with_retained_version_is_rejected_before_import(package_modules):
    manager, create, _ = package_modules
    first, second = create("first"), create("second")

    def declarations(version, left, right):
        for directory, alias in ((first, left), (second, right)):
            (directory / "module.yaml").write_text(
                f"name: {directory.name}\nversion: '{version}'\nalias: [{alias}]\n"
            )

    declarations(1, "aa", "bb")
    await manager.add("first", "second", no_sync=True)
    await manager.run("first", "second")
    await manager.unload("second")
    declarations(2, "bb", "aa")
    await manager.add("first", "second", no_sync=True)
    with pytest.raises(ModuleLoadError, match="Duplicate module alias"):
        await manager.run("second", protect_running=True)
    assert manager.preview_unload("aa").targets == ("first",)
    assert manager.loaded == {"first"}
    await manager.unload("first")
    await manager.run("first", "second", protect_running=True)
    assert manager.preview_unload("aa").targets == ("second",)
    assert manager.preview_unload("bb").targets == ("first",)
    await manager.stop()


async def test_invalid_transitive_marker_does_not_publish_a_partial_batch(package_modules, tmp_path):
    manager, create, _ = package_modules
    create("existing", ["demo-pkg"])
    manager.discover(names=["existing"])
    create("valid", ["demo-pkg"])
    info = tmp_path / "marker_parent-1.dist-info"
    info.mkdir()
    (info / "METADATA").write_text(
        'Name: marker-parent\nVersion: 1\nRequires-Dist: demo; "example" in dependency_groups\n'
    )
    invalid = create("invalid", ["marker-parent"])
    with pytest.raises(DependencyError, match="requirement"):
        manager.discover(names=["valid", "invalid"], incremental=True)
    assert set(manager.modules) == {"existing"}
    assert manager.preview_unload("existing").packages["demo-pkg"].modules == {"existing"}
    (invalid / "module.yaml").write_text("name: invalid\nversion: '2'\n")
    manager.discover(names=["valid", "invalid"], incremental=True)
    assert manager.modules["invalid"].version == "2"
    assert manager.preview_unload("valid").packages["demo-pkg"].ref_count == 2
    await manager.stop()


async def test_transaction_serializes_composed_operations_and_releases_on_error(package_modules):
    manager, create, _ = package_modules
    create("demo")
    create("peer")
    entered = asyncio.Event()

    async def concurrent_load():
        entered.set()
        with pytest.raises(RuntimeError, match="transaction"):
            manager.discover(names=["peer"], incremental=True)
        await manager.run("peer", protect_running=True, no_sync=True)

    async with asyncio.timeout(5):
        await manager.run("demo", no_sync=True)
        with pytest.raises(ModuleLoadError, match="Unknown"):
            async with manager.transaction():
                await manager.unload("demo")
                task = asyncio.create_task(concurrent_load())
                await entered.wait()
                assert not task.done()
                await manager.run("demo", protect_running=True, no_sync=True)
                assert manager.loaded == {"demo"}
                await manager.unload("unknown")
        await task
        assert manager.loaded == {"demo", "peer"}
    await manager.stop()
