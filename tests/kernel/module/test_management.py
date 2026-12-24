"""Declaration/lock orchestration preserves user intent across command modes."""

import asyncio
import hashlib
import json
import shutil
from unittest.mock import AsyncMock
from zipfile import ZipFile

import pytest

from alira.kernel.module import BaseModule
from alira.kernel.module.dependencies import DependencyError
from alira.kernel.module.dependencies.uv import EMPTY_LOCK
from alira.kernel.module.metadata import module_metadata_manager


def declare(root, name, *, required=(), version="1"):
    directory = root / name
    (directory / "src").mkdir(parents=True)
    (directory / "main.py").touch()
    (directory / "module.yaml").write_text(
        f"name: {name!r}\nversion: {version!r}\nrequired_modules: {list(required)!r}\n"
    )
    return directory


@pytest.fixture
def managed(tmp_path, module_manager_factory, monkeypatch):
    root = tmp_path / "modules"
    root.mkdir()
    manager = module_manager_factory(root)
    monkeypatch.setattr(manager._dependencies, "install", AsyncMock())
    monkeypatch.setattr(manager._dependencies, "uninstall_packages", AsyncMock())
    return manager


async def test_sync_preserves_removed_and_unselected_sources(managed):
    manager = managed
    declare(manager.modules_dir, "selected")
    declare(manager.modules_dir, "unselected")
    await manager.add("selected", no_sync=True)
    assert manager.deployments == {"selected"}
    await manager.remove("selected")
    await manager.sync()
    assert manager.deployments == set()
    assert (manager.modules_dir / "selected/main.py").is_file()
    assert (manager.modules_dir / "unselected/main.py").is_file()
    manager._dependencies.install.assert_awaited()
    assert manager._dependencies.ledger.read_lock()["modules"] == {}


async def test_tree_modes_preserve_or_refresh_deployment_without_installing(managed):
    directory = declare(managed.modules_dir, "demo")
    await managed.add("demo", no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()
    (directory / "README.md").write_text("Changed source fingerprint")

    with pytest.raises(DependencyError, match="outdated"):
        await managed.tree(locked=True)
    assert managed._dependencies.ledger.snapshot() == snapshot
    assert await managed.tree(frozen=True) == "demo v1"
    assert managed._dependencies.ledger.snapshot() == snapshot

    assert await managed.tree() == "demo v1"
    assert managed._dependencies.ledger.snapshot() != snapshot
    await managed.lock(check=True)
    managed._dependencies.install.assert_not_awaited()


async def test_tree_rejects_incompatible_options_before_writing(managed):
    snapshot = managed._dependencies.ledger.snapshot()
    with pytest.raises(ValueError, match="mutually exclusive"):
        await managed.tree(locked=True, frozen=True)
    assert managed._dependencies.ledger.snapshot() == snapshot


@pytest.mark.parametrize(
    ("operation", "no_sync"),
    [
        ("add", False),
        ("add", True),
        ("install", False),
        ("install", True),
        ("remove", False),
        ("remove", True),
        ("uninstall", False),
        ("lock", False),
        ("sync", False),
        ("tree", False),
    ],
)
async def test_management_updates_deployment_without_changing_running_modules(
    managed, monkeypatch, operation, no_sync
):
    directory = declare(managed.modules_dir, "demo")
    declare(managed.modules_dir, "another")
    await managed.add("demo", no_sync=True)
    module = BaseModule("demo", "1")
    module.startup = AsyncMock(return_value=None)
    module.shutdown = AsyncMock()
    managed.register(module)
    await managed._start_modules("demo", verify_dependencies=False)
    snapshot = managed._dependencies.ledger.snapshot()
    monkeypatch.setattr("send2trash.send2trash", shutil.rmtree)
    try:
        if operation in {"add", "install"}:
            await getattr(managed, operation)("another", no_sync=no_sync)
            expected = {"demo": "1", "another": "1"}
        elif operation == "remove":
            await managed.remove("demo", no_sync=no_sync)
            assert directory.exists()
            expected = {}
        elif operation == "uninstall":
            await managed.uninstall("demo")
            assert not directory.exists()
            expected = {}
        else:
            (directory / "README.md").write_text("Changed source fingerprint")
            result = await getattr(managed, operation)()
            if operation == "tree":
                assert result == "demo v1"
                assert await managed.tree(locked=True) == result
                assert await managed.tree(frozen=True) == result
            expected = {"demo": "1"}

        ledger = managed._dependencies.ledger
        assert ledger.snapshot() != snapshot
        assert managed.list() == expected
        assert set(ledger.read_lock()["modules"]) == set(expected)
        await managed.lock(check=True)
        assert managed.loaded == {"demo"}
        assert dict(managed.modules) == {"demo": module}
        module.startup.assert_awaited_once()
        module.shutdown.assert_not_awaited()
        if operation in {"add", "install", "remove", "sync", "uninstall"} and not no_sync:
            managed._dependencies.install.assert_awaited_once()
        else:
            managed._dependencies.install.assert_not_awaited()
        if operation in {"remove", "uninstall"} and not no_sync:
            managed._dependencies.uninstall_packages.assert_awaited_once()
        else:
            managed._dependencies.uninstall_packages.assert_not_awaited()
    finally:
        await managed.stop()
    module.shutdown.assert_awaited_once()


async def test_locked_check_and_frozen_preserve_state_on_changed_inputs(managed):
    manager = managed
    directory = declare(manager.modules_dir, "demo")
    await manager.add("demo", no_sync=True)
    ledger = manager._dependencies.ledger
    before = ledger.snapshot()
    await manager.lock(check=True)
    assert ledger.snapshot() == before
    # A changed requirements input makes the generated lock stale.
    manifest = directory / "module.yaml"
    original = manifest.read_text()
    manifest.write_text(original + "requirements: ['new-package==1']\n")
    for operation in (manager.lock(check=True), manager.sync(locked=True)):
        with pytest.raises(DependencyError, match="outdated"):
            await operation
        assert ledger.snapshot() == before
    # Frozen does not inspect a newer declaration; source files remain unchanged.
    manifest.write_text(original)
    declaration = ledger.read()
    declaration["requires-kernel"] = ">=99"
    ledger.write_declaration(declaration)
    changed = ledger.snapshot()
    await manager.sync(frozen=True)
    assert ledger.snapshot() == changed
    with pytest.raises(DependencyError, match="outdated"):
        await manager.sync(locked=True)


async def test_partial_batch_keeps_published_source_and_retries_without_extraction(
    managed, tmp_path, monkeypatch
):
    manager = managed
    archive = tmp_path / "first.zip"
    with ZipFile(archive, "w") as stream:
        stream.writestr("main.py", "")
        stream.writestr("module.yaml", "name: first\nversion: '1'")
        stream.writestr("src/__init__.py", "")
    ledger = manager._dependencies.ledger
    before = ledger.snapshot()
    with pytest.raises(DependencyError):
        await manager.add(str(archive), str(tmp_path / "missing.zip"), no_sync=True)
    assert (ledger.directory / "sources/first/main.py").is_file()
    assert ledger.snapshot() == before
    monkeypatch.setattr(
        "alira.kernel.module.sources.archive.prepare_module_source",
        AsyncMock(side_effect=AssertionError("Published source was extracted twice")),
    )
    await manager.add(str(archive), no_sync=True)
    assert manager.deployments == {"first"}
    assert ledger.read()["modules"]["first"]["source"]["type"] == "path"


async def test_cancelled_package_install_restores_files_but_retains_source(
    managed, monkeypatch
):
    manager = managed
    declare(manager.modules_dir, "before")
    await manager.add("before", no_sync=True)
    snapshot = manager._dependencies.ledger.snapshot()
    declare(manager.modules_dir, "after")
    monkeypatch.setattr(
        manager._dependencies, "install", AsyncMock(side_effect=asyncio.CancelledError)
    )
    with pytest.raises(asyncio.CancelledError):
        await manager.add("after")
    assert manager._dependencies.ledger.snapshot() == snapshot
    assert manager.deployments == {"before"}
    assert (manager.modules_dir / "after/main.py").is_file()


async def test_declared_version_mismatch_requires_explicit_add(managed):
    directory = declare(managed.modules_dir, "demo")
    await managed.add("demo", no_sync=True)
    original = module_metadata_manager.read(directory)
    snapshot = managed._dependencies.ledger.snapshot()
    (directory / "module.yaml").write_text("name: demo\nversion: '2'")
    with pytest.raises(DependencyError, match="declares version"):
        await managed.lock()
    assert managed._dependencies.ledger.snapshot() == snapshot
    await managed.add("demo", no_sync=True)
    assert managed._dependencies.ledger.read_lock()["modules"]["demo"]["version"] == "2"
    assert module_metadata_manager.read(directory) is original
    assert original.version == "1"


@pytest.mark.parametrize(
    "operation", ["add", "install", "lock", "sync", "tree", "remove", "uninstall", "prepare_run"],
)
async def test_management_rejects_latest_invalid_declaration_despite_runtime_cache(
    managed, operation,
):
    directory = declare(managed.modules_dir, "demo")
    declare(managed.modules_dir, "another")
    await managed.add("demo", "another", no_sync=True)
    original = module_metadata_manager.read(directory)
    snapshot = managed._dependencies.ledger.snapshot()
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['-r deps.txt']\n"
    )

    args = ("another",) if operation in {"add", "install", "remove", "uninstall"} else ()
    with pytest.raises(DependencyError, match="Invalid Python requirement"):
        await getattr(managed, operation)(*args)

    assert managed._dependencies.ledger.snapshot() == snapshot
    managed._dependencies.install.assert_not_awaited()
    assert module_metadata_manager.read(directory) is original


async def test_locked_operations_reject_a_lock_pointing_to_a_different_repository(
    managed, tmp_path
):
    source = declare(tmp_path / "external", "demo")
    await managed.add(str(source), no_sync=True)
    ledger = managed._dependencies.ledger
    lock = ledger.read_lock()
    lock["modules"]["demo"]["source"]["path"] = str(tmp_path / "other-repository")
    ledger.write_lock(lock)
    before = ledger.snapshot()

    with pytest.raises(DependencyError, match="outdated"):
        await managed.lock(check=True)
    with pytest.raises(DependencyError, match="outdated"):
        await managed.sync(locked=True)

    assert ledger.snapshot() == before
    assert not (tmp_path / "other-repository").exists()
    managed._dependencies.install.assert_not_awaited()


async def test_migration_reuses_old_artifacts_without_resolving(
    managed, tmp_path, monkeypatch
):
    manager = managed
    declare(manager.modules_dir, "demo")
    home = tmp_path / "legacy"
    home.mkdir()
    manager._home = home
    (home / "pylock.toml").write_bytes(EMPTY_LOCK)
    previous = {
        "format": 1,
        "lock_hash": hashlib.sha256(EMPTY_LOCK).hexdigest(),
        "modules": {"demo": {"packages": {}}},
    }
    (home / "modules.json").write_text(json.dumps(previous))
    monkeypatch.setattr(
        manager._dependencies,
        "resolve",
        AsyncMock(side_effect=AssertionError("Migration resolved packages")),
    )
    old = {path: path.read_bytes() for path in home.iterdir()}
    module = BaseModule("demo", "1")
    module.startup = AsyncMock(return_value=None)
    module.shutdown = AsyncMock()
    manager.register(module)
    await manager._start_modules("demo", verify_dependencies=False)
    try:
        await manager.migrate()
        assert manager.deployments == {"demo"}
        for path, content in old.items():
            assert path.read_bytes() == content
            assert path.with_name(path.name + ".v1.bak").read_bytes() == content
        manager._dependencies.install.assert_not_awaited()
        await manager.lock(check=True)
        assert manager.loaded == {"demo"}
        assert dict(manager.modules) == {"demo": module}
        module.startup.assert_awaited_once()
        module.shutdown.assert_not_awaited()
    finally:
        await manager.stop()
    module.shutdown.assert_awaited_once()


async def test_external_module_does_not_require_a_builtin_source_root(
    tmp_path, module_manager_factory
):
    manager = module_manager_factory(tmp_path / "absent")
    source = declare(tmp_path / "repositories", "demo")
    await manager.add(str(source), no_sync=True)
    await manager.lock(check=True)
    assert manager.deployments == {"demo"}
    assert not manager.modules_dir.exists()


async def test_remove_rejects_required_module_without_state_or_source_changes(managed):
    declare(managed.modules_dir, "base")
    declare(managed.modules_dir, "child", required=["base>=1"])
    await managed.add("child", no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()
    with pytest.raises(DependencyError, match="requires a removed"):
        await managed.remove("base", purge=True)
    assert managed._dependencies.ledger.snapshot() == snapshot
    assert (managed.modules_dir / "base/main.py").is_file()


async def test_purge_cannot_delete_a_retained_nested_repository(
    managed, tmp_path, monkeypatch
):
    outer = declare(tmp_path, "outer")
    inner = declare(outer, "inner")
    await managed.add(str(outer), str(inner), no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()
    monkeypatch.setattr("send2trash.send2trash", shutil.rmtree)

    with pytest.raises(DependencyError, match="retained module inner"):
        await managed.remove("outer", purge=True)

    assert managed._dependencies.ledger.snapshot() == snapshot
    assert (outer / "main.py").is_file()
    assert (inner / "main.py").is_file()
    managed._dependencies.install.assert_not_awaited()


@pytest.mark.parametrize("names", [("outer", "inner"), ("inner", "outer")])
@pytest.mark.parametrize("failure_stage", [None, "resolve", "install"])
async def test_purge_nested_repositories_removes_the_outer_tree_once(
    managed, tmp_path, monkeypatch, names, failure_stage
):
    outer = declare(tmp_path, "outer")
    inner = declare(outer, "inner")
    await managed.add(str(outer), str(inner), no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()
    removed = []

    def trash(path):
        removed.append(path)
        shutil.rmtree(path)

    monkeypatch.setattr("send2trash.send2trash", trash)
    if failure_stage:
        failing = AsyncMock(side_effect=OSError("operation failed"))
        if failure_stage == "resolve":
            monkeypatch.setattr(managed, "_resolve", failing)
        else:
            monkeypatch.setattr(managed._dependencies, "install", failing)
        with pytest.raises(OSError, match="operation failed"):
            await managed.remove(*names, purge=True)
        assert managed._dependencies.ledger.snapshot() == snapshot
        assert (outer / "main.py").is_file()
        assert (inner / "main.py").is_file()
    else:
        await managed.remove(*names, purge=True)
        assert not outer.exists()
        assert managed.list() == {}

    assert removed == [str(outer)]


async def test_purging_a_nested_source_keeps_the_retained_parent_lock_current(
    managed, tmp_path, monkeypatch
):
    outer = declare(tmp_path, "outer")
    inner = declare(outer, "inner")
    await managed.add(str(outer), str(inner), no_sync=True)
    monkeypatch.setattr("send2trash.send2trash", shutil.rmtree)

    await managed.remove("inner", purge=True, no_sync=True)

    assert managed.list() == {"outer": "1"}
    assert not inner.exists()
    await managed.lock(check=True)


@pytest.mark.parametrize("operation", ["remove", "uninstall"])
@pytest.mark.parametrize("confirmed", [False, True])
async def test_purge_requires_confirmation_when_trash_is_unavailable(
    managed, monkeypatch, operation, confirmed,
):
    for name in ("one", "two"):
        declare(managed.modules_dir, name)
    await managed.add("one", "two", no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()
    confirmations = []

    def unavailable(path):
        raise OSError("trash unavailable")

    def confirm(directory):
        confirmations.append(directory)
        return confirmed

    monkeypatch.setattr("send2trash.send2trash", unavailable)
    arguments = {"confirm_delete": confirm}
    if operation == "remove":
        arguments["purge"] = True
    if confirmed:
        await getattr(managed, operation)("one", "two", **arguments)
        assert managed.deployments == set()
        for name in ("one", "two"):
            assert not (managed.modules_dir / name).exists()
        managed._dependencies.install.assert_awaited_once()
        managed._dependencies.uninstall_packages.assert_awaited_once()
    else:
        with pytest.raises(DependencyError, match="cancelled"):
            await getattr(managed, operation)("one", "two", **arguments)
        assert managed._dependencies.ledger.snapshot() == snapshot
        for name in ("one", "two"):
            assert (managed.modules_dir / name / "main.py").is_file()
        managed._dependencies.install.assert_not_awaited()
        managed._dependencies.uninstall_packages.assert_not_awaited()
    assert confirmations == [managed.modules_dir / "one"]


async def test_purge_restores_permanently_deleted_sources_when_package_removal_fails(
    managed, monkeypatch
):
    directory = declare(managed.modules_dir, "demo")
    (directory / "data.txt").write_text("original")
    await managed.add("demo", no_sync=True)
    snapshot = managed._dependencies.ledger.snapshot()

    def unavailable(path):
        raise OSError("trash unavailable")

    monkeypatch.setattr("send2trash.send2trash", unavailable)
    managed._dependencies.uninstall_packages.side_effect = OSError("removal failed")
    with pytest.raises(OSError, match="removal failed"):
        await managed.uninstall("demo", confirm_delete=lambda path: path == directory)
    assert managed._dependencies.ledger.snapshot() == snapshot
    assert (directory / "main.py").is_file()
    assert (directory / "data.txt").read_text() == "original"


@pytest.mark.parametrize("remove_parent", [False, True])
async def test_locked_sync_restores_missing_source_before_loading_and_checks_selection(
    managed, tmp_path, remove_parent
):
    source = declare(tmp_path / "external", "demo")
    archive = tmp_path / "demo.zip"
    with ZipFile(archive, "w") as stream:
        stream.write(source / "main.py", "main.py")
        stream.write(source / "module.yaml", "module.yaml")
        stream.writestr("src/__init__.py", "")
    await managed.add(str(archive), no_sync=True)
    import shutil

    installed = managed._dependencies.ledger.directory / "sources/demo"
    shutil.rmtree(installed.parent if remove_parent else installed)
    declare(managed.modules_dir, "rogue")
    with pytest.raises(DependencyError, match="not declared"):
        await managed.prepare_run("rogue", locked=True)
    assert not (installed / "main.py").exists()
    await managed.prepare_run("demo", locked=True)
    assert (installed / "main.py").is_file()
    await managed.lock(check=True)


async def test_run_preparation_repairs_a_stale_journal(managed, monkeypatch):
    manager = managed
    declare(manager.modules_dir, "demo")
    await manager.add("demo", no_sync=True)
    ledger = manager._dependencies.ledger
    sync = AsyncMock()
    sync.side_effect = lambda **_: ledger.journal.unlink(missing_ok=True)
    ledger.journal.write_text("stale")
    monkeypatch.setattr(manager, "sync", sync)

    await manager.prepare_run("demo")

    assert sync.await_args_list[0].kwargs["repair"] is True


async def test_run_retries_a_concurrent_state_replacement_once(managed, monkeypatch):
    declare(managed.modules_dir, "demo")
    await managed.add("demo", no_sync=True)
    ledger = managed._dependencies.ledger
    read_lock = ledger.read_lock
    calls = 0

    def racing_read():
        nonlocal calls
        calls += 1
        if calls == 1:
            # Model an atomic writer commit after prepare_run checked journal.
            declaration = ledger.read()
            declaration["requires-kernel"] = ">=3"
            ledger.write_declaration(declaration)
            raise DependencyError("read conflicted with writer")
        return read_lock()

    monkeypatch.setattr(ledger, "read_lock", racing_read)
    monkeypatch.setattr(managed, "sync", AsyncMock())
    await managed.prepare_run("demo")
    assert calls == 2
    managed.sync.assert_awaited_once()


async def test_frozen_run_routes_incompatible_kernel_through_install_validation(
    managed, monkeypatch
):
    declare(managed.modules_dir, "demo")
    await managed.add("demo", no_sync=True)
    ledger = managed._dependencies.ledger
    lock = ledger.read_lock()
    lock["kernel"]["version"] = "0"
    ledger.write_lock(lock)
    monkeypatch.setattr(managed, "sync", AsyncMock())
    await managed.prepare_run("demo", frozen=True)
    managed.sync.assert_awaited_once_with(
        locked=False, frozen=True, background=True, prune=False, repair=True
    )


@pytest.mark.parametrize("existing_backup", [False, True])
async def test_migration_failure_preserves_old_files_and_existing_backups(
    managed, tmp_path, monkeypatch, existing_backup
):
    manager = managed
    home = tmp_path / "legacy-state"
    home.mkdir()
    manager._home = home
    (home / "pylock.toml").write_bytes(EMPTY_LOCK)
    (home / "modules.json").write_text(
        json.dumps(
            {
                "format": 1,
                "lock_hash": hashlib.sha256(EMPTY_LOCK).hexdigest(),
                "modules": {},
            }
        )
    )
    if existing_backup:
        (home / "modules.json.v1.bak").write_bytes(b"a previous migration backup")
    before = {path.name: path.read_bytes() for path in home.iterdir()}
    ledger = manager._dependencies.ledger
    original_write = ledger.atomic_write

    def fail_second_backup(path, content):
        if path.name == "pylock.toml.v1.bak":
            raise OSError("backup destination unavailable")
        original_write(path, content)

    monkeypatch.setattr(type(ledger), "atomic_write", staticmethod(fail_second_backup))
    with pytest.raises((DependencyError, OSError)):
        await manager.migrate()
    assert {path.name: path.read_bytes() for path in home.iterdir()} == before
    assert not ledger.path.exists()
    assert not ledger.lockfile.exists()


def test_state_directory_is_fixed_under_home(tmp_path, monkeypatch):
    from alira.kernel.module import ModuleManager
    from alira.shared.application import config

    home = tmp_path / "home"
    root = tmp_path / "modules"
    monkeypatch.setattr(config, "ALIRA_HOME", str(home / ".alira"))
    monkeypatch.setattr(config, "ALIRA_HOME_PROJECTS", str(home / ".alira/projects"))
    monkeypatch.setenv("ALIRA_HOME", str(tmp_path / "ignored-home"))
    manager = ModuleManager._new_for_tests()
    manager.modules_dir = root
    identity = hashlib.sha256(str(config.deployment_directory()).encode()).hexdigest()[:16]
    assert manager._dependencies.ledger.directory == home / ".alira/projects" / identity
    assert manager._home == home / ".alira"
    assert not home.exists()


def test_changing_discovery_directory_preserves_deployment_state(tmp_path, module_manager_factory):
    manager = module_manager_factory(tmp_path / 'first-sources')
    ledger = manager._dependencies.ledger
    ledger.write_declaration({'format': 2, 'requires-kernel': '', 'modules': {}})
    manager.modules_dir = tmp_path / 'other-sources'
    assert manager._dependencies.ledger is ledger
    assert manager._dependencies.ledger.path.is_file()
