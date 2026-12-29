"""Module metadata and Python dependency change checks use cached startup state."""

import platform
from uuid import uuid4

import pytest

from alira._version import __version__
from alira.kernel.module import DependencyError
from alira.kernel.module.dependencies.requirements import requirements_hash
from alira.kernel.module.metadata import module_metadata_manager


def module_directory(root, name, *, requirements=()):
    directory = root / name
    directory.mkdir()
    (directory / "module.yaml").write_text(
        f"name: {name!r}\nversion: '1'\nrequirements: {list(requirements)!r}\n"
    )
    (directory / "main.py").write_text(
        "from alira.kernel.module import BaseModule\nclass Module(BaseModule): pass\n"
    )
    return directory


def lock(name, requirements, package, version):
    return {
        "format": 1,
        "generated-by": f"alira {__version__}",
        "inputs-hash": "sha256:example",
        "kernel": {"version": __version__, "python": platform.python_version()},
        "modules": {
            name: {
                "version": "1",
                "source": {"type": "builtin"},
                "source-sha256": "a" * 64,
                "required-modules": [],
                "requirements-hash": requirements_hash(requirements),
                "packages": [package],
            }
        },
        "packages": {
            package: {
                "name": package,
                "version": version,
                "sha256": "b" * 64,
                "wheels": [
                    {
                        "url": f"https://example.org/{package}-{version}-py3-none-any.whl",
                        "hashes": {"sha256": "c" * 64},
                    }
                ],
            }
        },
    }


async def test_module_changed_returns_changed_cached_snapshots(
    tmp_path,
    monkeypatch,
    module_manager_factory,
):
    package = f"changed_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    first = module_directory(root, "first")
    second = module_directory(root, "second")
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    manager.discover()
    assert manager.module_changed() == {}
    before_first = module_metadata_manager.read(first)
    before_second = module_metadata_manager.read(second)

    (first / "module.yaml").write_text(
        "name: first\nversion: '2'\ndescription: updated\n"
    )
    (second / "module.yaml").write_text("name: second\nversion: '1'\nalias: [other]\n")
    changes = manager.module_changed()
    assert list(changes) == ["first", "second"]
    assert changes["first"]["before"] is before_first
    assert changes["second"]["before"] is before_second
    assert changes["first"]["after"].version == "2"
    assert changes["first"]["after"].description == "updated"
    assert changes["second"]["after"].alias == ["other"]

    (first / "module.yaml").write_text("name: first\nversion: '1'\n")
    (second / "module.yaml").write_text("name: second\nversion: '1'\n")
    assert manager.module_changed() == {}


async def test_module_changed_propagates_invalid_current_manifest(
    tmp_path,
    monkeypatch,
    module_manager_factory,
):
    package = f"changed_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    directory = module_directory(root, "demo")
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    manager.discover()
    (directory / "module.yaml").write_text("invalid: [")
    with pytest.raises(DependencyError, match="Cannot read"):
        manager.module_changed()


@pytest.mark.parametrize(
    ("new_requirements", "expected"),
    [
        (["demo-pkg>=1.0"], False),
        (["demo-pkg>=2"], True),
        (["demo-pkg>=2; python_version < '3.0'"], False),
        (["demo-pkg[feature]>=1"], True),
        (["demo-pkg[feature]>=1; python_version < '3.0'"], False),
        (["demo-pkg @ https://example.org/demo_pkg-2.0-py3-none-any.whl"], True),
        (["missing-pkg"], True),
        ([], False),
    ],
)
async def test_pypkg_changed_checks_requirements_against_installed_versions(
    tmp_path,
    monkeypatch,
    module_manager_factory,
    new_requirements,
    expected,
):
    package = f"changed_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    directory = module_directory(root, "demo", requirements=["demo-pkg>=1"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1.0"})
    await manager.start()
    manager.discover()
    assert manager.pypkg_changed() is False
    (directory / "module.yaml").write_text(
        f"name: demo\nversion: '1'\nrequirements: {new_requirements!r}\n"
    )
    assert manager.pypkg_changed() is expected


@pytest.mark.parametrize("locked", [False, True])
@pytest.mark.parametrize("start_first", [False, True])
async def test_pypkg_changed_keeps_startup_versions_after_environment_updates(
    tmp_path,
    monkeypatch,
    module_manager_factory,
    locked,
    start_first,
):
    package = f"changed_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    directory = module_directory(root, "demo", requirements=["demo-pkg>=1"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    if locked:
        manager._dependencies.ledger.write_lock(
            lock("demo", ["demo-pkg>=1"], "demo-pkg", "1.0")
        )
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1.0"})
    if start_first:
        await manager.start()
    manager.discover()
    assert manager._acquire_pkg("demo-pkg", "first") == 2
    if locked:
        manager._dependencies.ledger.write_lock(
            lock("demo", ["demo-pkg>=2"], "demo-pkg", "2.0")
        )
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "2.0"})
    await manager.start()
    manager.discover(names=[], incremental=True)
    assert manager._release_pkg("demo-pkg", "first") == 1
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['demo-pkg>=0.5']\n"
    )
    assert manager.pypkg_changed() is False
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['demo-pkg>=2']\n"
    )
    assert manager.pypkg_changed() is True


async def test_pypkg_changed_requires_startup_snapshot_for_cached_only_metadata(
    tmp_path,
    module_manager_factory,
):
    directory = module_directory(tmp_path, "demo", requirements=["demo-pkg>=1"])
    module_metadata_manager.read(directory)
    manager = module_manager_factory(tmp_path)
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['demo-pkg>=2']\n"
    )
    with pytest.raises(RuntimeError, match="start.*discover"):
        manager.pypkg_changed()


@pytest.mark.parametrize(
    ("original", "current", "expected"),
    [
        (["demo-pkg[feature]>=1"], ["demo-pkg[feature]>=1.0"], False),
        (["demo-pkg[Feature_X]>=1"], ["Demo_Pkg[feature-x]>=1"], False),
        (["demo-pkg[feature]>=1"], ["demo-pkg>=1"], False),
        (
            ["demo-pkg[one]>=1", "Demo_Pkg[two]>=1"],
            ["demo-pkg[one,two]>=1"],
            False,
        ),
        (
            ["demo-pkg @ https://example.org/old.whl"],
            ["demo-pkg @ https://example.org/new.whl"],
            True,
        ),
        (
            ["demo-pkg @ https://example.org/same.whl", "other-pkg>=1"],
            ["demo-pkg @ https://example.org/same.whl"],
            False,
        ),
    ],
)
async def test_pypkg_changed_handles_sources_and_extras(
    tmp_path,
    monkeypatch,
    module_manager_factory,
    original,
    current,
    expected,
):
    directory = module_directory(tmp_path, "demo", requirements=original)
    manager = module_manager_factory(tmp_path)
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1.0"})
    await manager.start()
    module_metadata_manager.read(directory)
    (directory / "module.yaml").write_text(
        f"name: demo\nversion: '1'\nrequirements: {current!r}\n"
    )
    assert manager.pypkg_changed() is expected


async def test_pypkg_changed_uses_installed_startup_version_when_lock_disagrees(
    tmp_path,
    monkeypatch,
    module_manager_factory,
):
    directory = module_directory(tmp_path, "demo", requirements=["demo-pkg>=1"])
    manager = module_manager_factory(tmp_path)
    manager._dependencies.ledger.write_lock(
        lock("demo", ["demo-pkg>=1"], "demo-pkg", "2.0")
    )
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1.0"})
    await manager.start()
    module_metadata_manager.read(directory)
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '1'\nrequirements: ['demo-pkg>=2']\n"
    )
    assert manager.pypkg_changed() is True


async def test_pypkg_changed_ignores_unrelated_module_changes(
    tmp_path,
    monkeypatch,
    module_manager_factory,
):
    package = f"changed_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    directory = module_directory(root, "demo", requirements=["demo-pkg>=1"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    monkeypatch.setattr(manager._dependencies, "installed", lambda: {"demo-pkg": "1.0"})
    manager.discover()
    (directory / "module.yaml").write_text(
        "name: demo\nversion: '2'\ndescription: changed\n"
        "requirements: ['demo-pkg>=1']\n"
    )
    assert list(manager.module_changed()) == ["demo"]
    assert manager.pypkg_changed() is False
