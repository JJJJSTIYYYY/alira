"""Generated modules follow the documented structure and declaration contract."""

import asyncio
import subprocess
import sys
from importlib import import_module
from pathlib import Path
from typing import get_type_hints
from uuid import uuid4

import pytest

from alira.kernel.module import BaseModule, DependencyError, ModuleStatus
from alira.kernel.module.metadata import ModuleMetadataManager


@pytest.fixture
def manager(tmp_path, monkeypatch, module_manager_factory):
    package = f"modules_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    monkeypatch.syspath_prepend(str(tmp_path))
    return module_manager_factory(root, package=package)


@pytest.mark.parametrize("name", ["demo", "sample_module", "_1", "模块"])
async def test_init_creates_importable_minimal_module_without_deployment(manager, name):
    ledger = manager._dependencies.ledger
    ledger.path.parent.mkdir(parents=True)
    ledger.path.write_text("{broken records")

    directory = await manager.init(manager.modules_dir / name)

    assert directory == manager.modules_dir / name
    assert {
        path.relative_to(directory).as_posix()
        for path in directory.rglob("*")
        if path.is_file() and ".git" not in path.parts
    } == {
        "__init__.py",
        "main.py",
        "module.yaml",
        "README.md",
        "src/__init__.py",
        "src/shared/__init__.py",
        "src/shared/events.py",
        "src/shared/model/__init__.py",
        ".gitignore",
    }
    assert not (directory / "requirements.txt").exists()
    assert ledger.path.read_text() == "{broken records"
    assert not ledger.lockfile.exists()
    assert (directory / ".git").is_dir()
    assert not manager.modules and not manager.loaded
    assert f"{manager.package}.{name}.main" not in sys.modules

    spec = ModuleMetadataManager._new_for_tests().read(directory, name=name)
    assert spec.name == name
    assert spec.required_modules == []
    assert spec.requirements == []
    ledger.path.unlink()
    assert manager.list() == {}
    module = manager.discover()[name]
    assert isinstance(module, BaseModule)
    assert module.name == name and module.version == "0.1.0"
    assert f"{manager.package}.{name}.src" not in sys.modules
    await module.startup()
    assert "health" in type(module).__dict__
    assert get_type_hints(module.health)["return"] is ModuleStatus
    assert (await manager.check_health(name))[name] == {
        "health": False,
        "message": "Health check is not implemented.",
    }
    await module.shutdown()


async def test_scaffold_shared_reexports_events_from_the_configured_package(manager):
    directory = await manager.init(manager.modules_dir / "demo")
    (directory / "src/shared/events.py").write_text('EVENT_NAME = "demo_received"\n')

    shared = import_module(f"{manager.package}.demo.src.shared")
    events = import_module(f"{manager.package}.demo.src.shared.events")

    assert shared.EVENT_NAME == events.EVENT_NAME == "demo_received"


async def test_scaffold_entry_accepts_initialized_module_and_startup_arguments(
    manager, capsys
):
    await manager.init(manager.modules_dir / "demo")
    await manager.load(
        "demo",
        module_args={"demo": ["describe"]},
        module_kwargs={"demo": {"mode": "serve", "verbose": True}},
    )
    entry = import_module(f"{manager.package}.demo.main")
    assert get_type_hints(entry.module_entry)["module"] is type(manager.modules["demo"])
    assert manager.loaded == {"demo"}
    assert capsys.readouterr().out == "modules load success: demo\n"
    await manager.stop()


@pytest.mark.parametrize("name", ["bad-name", "class", "__hidden"])
async def test_init_rejects_invalid_names_without_creating_sources(manager, name):
    with pytest.raises(DependencyError):
        await manager.init(manager.modules_dir / name)
    assert list(manager.modules_dir.iterdir()) == [manager.modules_dir / "__init__.py"]


@pytest.mark.parametrize("path", ["demo", "nested/demo"])
async def test_init_resolves_relative_destination_from_the_working_directory(
    manager, tmp_path, monkeypatch, path
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)

    directory = await manager.init(path)

    expected = (workspace / path).resolve()
    assert directory == expected
    assert (directory / "main.py").is_file()
    assert (directory / ".git").is_dir()


@pytest.mark.parametrize("kind", ["directory", "file", "symlink"])
async def test_init_preserves_existing_sources(manager, tmp_path, kind):
    destination = manager.modules_dir / "demo"
    if kind == "directory":
        destination.mkdir()
        (destination / "local.txt").write_text("Keep this file")
    elif kind == "file":
        destination.write_text("Keep this file")
    else:
        target = tmp_path / "external"
        target.mkdir()
        (target / "local.txt").write_text("Keep this file")
        destination.symlink_to(target, target_is_directory=True)

    with pytest.raises(DependencyError):
        await manager.init(destination)
    sentinel = destination if kind == "file" else destination / "local.txt"
    assert sentinel.read_text() == "Keep this file"
    assert not (destination / "main.py").exists()


async def test_init_write_failure_does_not_publish_partial_module(manager, monkeypatch):
    write = Path.write_text

    def fail_events(path, *args, **kwargs):
        if path.name == "events.py":
            raise OSError("No space left on device")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_events)
    with pytest.raises(OSError, match="No space left"):
        await manager.init(manager.modules_dir / "demo")
    assert list(manager.modules_dir.iterdir()) == [manager.modules_dir / "__init__.py"]


async def test_init_creates_a_missing_module_root(manager):
    manager.modules_dir = manager.modules_dir / "new_root"
    directory = await manager.init(manager.modules_dir / "demo")
    assert (directory / "src/shared/events.py").is_file()


async def test_init_rejects_a_dangling_destination_symlink(manager, tmp_path):
    target = tmp_path / "outside"
    destination = manager.modules_dir / "example"
    destination.symlink_to(target, target_is_directory=True)

    with pytest.raises(DependencyError):
        await manager.init(destination)

    assert destination.is_symlink()
    assert not target.exists()


async def test_init_does_not_reuse_git_environment_paths(
    manager, tmp_path, monkeypatch
):
    outside = tmp_path / "outside.git"
    monkeypatch.setenv("GIT_DIR", str(outside))
    directory = await manager.init(manager.modules_dir / "example")

    assert (directory / ".git").is_dir()
    assert not outside.exists()
    monkeypatch.delenv("GIT_DIR")
    result = await asyncio.to_thread(
        subprocess.run,
        ["git", "-C", str(directory), "rev-parse", "--show-toplevel"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert Path(result.stdout.strip()).resolve() == directory.resolve()
