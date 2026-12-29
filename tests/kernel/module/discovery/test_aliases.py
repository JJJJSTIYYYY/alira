"""Module aliases resolve launch selections without changing canonical names."""

import shutil
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from alira.kernel.module import BaseModule, DependencyError, ModuleLoadError
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.metadata import ModuleMetadataManager


def entry(root, name, alias=()):
    directory = root / name
    directory.mkdir()
    (directory / "main.py").write_text("invalid syntax !!!")
    alias_line = f"alias: {list(alias)!r}\n" if alias else ""
    (directory / "module.yaml").write_text(
        f"name: {name!r}\nversion: '1'\n{alias_line}"
    )
    return directory


def test_manifest_reads_aliases_and_has_changes_compares_them(tmp_path):
    root = entry(tmp_path, "hotreload", ["reload"])
    metadata = ModuleMetadataManager._new_for_tests()
    spec = metadata.read(root)
    assert spec.alias == ["reload"]
    (root / "module.yaml").write_text(
        "name: hotreload\nversion: '1'\nalias: [reload, refresh]\n"
    )
    assert metadata.has_changes(root)


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("alias: reload\n", "list"),
        ("alias: [42]\n", "list"),
        ("alias: [bad-name]\n", "Invalid module name"),
        ("alias: [demo]\n", "duplicates the module name"),
        ("alias: [reload, reload]\n", "Duplicate module alias"),
    ],
)
def test_invalid_aliases_are_rejected_with_manifest_validation(tmp_path, extra, message):
    root = tmp_path / "demo"
    root.mkdir()
    (root / "module.yaml").write_text(f"name: demo\nversion: '1'\n{extra}")
    with pytest.raises(DependencyError, match=message):
        ModuleMetadataManager._new_for_tests().read(root)


def test_alias_resolution_maps_to_canonical_module_but_selection_is_canonical(
    tmp_path,
):
    entry(tmp_path, "hotreload", ["reload"])
    catalog = ModuleCatalog(tmp_path)
    assert catalog.resolve_names(["reload", "hotreload"]) == {
        "reload": "hotreload",
        "hotreload": "hotreload",
    }
    specs = catalog.select(["hotreload"])
    assert list(specs) == ["hotreload"]
    assert specs["hotreload"].alias == ["reload"]
    with pytest.raises(DependencyError, match="Module not found: reload"):
        catalog.select(["reload"])
    with pytest.raises(DependencyError, match="Module not found: missing"):
        catalog.select(["missing"])


def test_alias_cannot_shadow_another_module_name(tmp_path):
    entry(tmp_path, "other")
    entry(tmp_path, "demo", ["other"])
    with pytest.raises(DependencyError, match="conflicts with module name"):
        ModuleCatalog(tmp_path).select(["demo"])


def test_startup_name_resolution_uses_registered_and_source_aliases_without_imports(
    tmp_path, module_manager_factory,
):
    manager = module_manager_factory(tmp_path)
    module = BaseModule("running", "1", alias=["active"])
    manager.register(module)
    entry(tmp_path, "new", ["addon"])

    assert manager.resolve_names("active", "addon", "new", "unknown") == {
        "active": "running", "addon": "new", "new": "new", "unknown": "unknown",
    }
    assert manager.resolve_names("active", "unknown", frozen=True) == {
        "active": "running", "unknown": "unknown",
    }
    assert manager.modules == {"running": module}


def test_duplicate_aliases_are_rejected_within_the_namespace(tmp_path):
    entry(tmp_path, "first", ["shared"])
    entry(tmp_path, "second", ["shared"])
    catalog = ModuleCatalog(tmp_path)
    with pytest.raises(DependencyError, match="Duplicate module alias"):
        catalog.resolve_names(["shared"])
    with pytest.raises(DependencyError, match="Duplicate module alias"):
        catalog.select(["first", "second"])


def module_directory(root, name, alias):
    directory = root / name
    directory.mkdir()
    (directory / "module.yaml").write_text(
        f"name: {name!r}\nversion: '1'\nalias: {list(alias)!r}\n"
    )
    (directory / "main.py").write_text(
        "from alira.kernel.module import BaseModule\n"
        "class Module(BaseModule):\n"
        "    async def startup(self, *args, **kwargs): self.startup_arguments = (args, kwargs)\n"
        "    async def shutdown(self): pass\n"
    )
    return directory


@pytest.mark.parametrize("selection", ["reload", "hotreload"])
async def test_run_starts_module_by_alias_and_canonical_name(
    tmp_path, monkeypatch, module_manager_factory, selection,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    await manager.add("hotreload", no_sync=True)
    try:
        await manager.run(
            selection,
            no_sync=True,
            module_args={selection: ["value"]},
            module_kwargs={selection: {"flag": True}},
        )
        assert manager.loaded == {"hotreload"}
        assert manager.modules["hotreload"].startup_arguments == (("value",), {"flag": True})
    finally:
        await manager.stop()


async def test_alias_argument_keys_are_resolved_for_canonical_selection(
    tmp_path, monkeypatch, module_manager_factory,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    await manager.add("hotreload", no_sync=True)
    try:
        await manager.run(
            "hotreload",
            no_sync=True,
            module_args={"reload": ["value"]},
            module_kwargs={"reload": {"flag": True}},
        )
        assert manager.modules["hotreload"].startup_arguments == (("value",), {"flag": True})
    finally:
        await manager.stop()


async def test_alias_and_canonical_selection_share_canonical_arguments(
    tmp_path, monkeypatch, module_manager_factory,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    await manager.add("hotreload", no_sync=True)
    with pytest.raises(ModuleLoadError, match="Arguments supplied more than once"):
        await manager.run(
            "reload",
            "hotreload",
            no_sync=True,
            module_args={"reload": ["first"], "hotreload": ["second"]},
        )
    assert not manager.loaded
    try:
        await manager.run(
            "reload",
            "hotreload",
            no_sync=True,
            module_args={"reload": ["only"]},
        )
        assert manager.loaded == {"hotreload"}
        assert manager.modules["hotreload"].startup_arguments == (("only",), {})
    finally:
        await manager.stop()


async def test_discover_accepts_a_module_alias(
    tmp_path, monkeypatch, module_manager_factory
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    await manager.add("hotreload", no_sync=True)
    assert list(manager.discover(names=["reload"])) == ["hotreload"]


async def test_load_and_health_accept_registered_module_aliases(
    tmp_path, module_manager_factory,
):
    manager = module_manager_factory(tmp_path)
    module = BaseModule("hotreload", "1", alias=["reload"])
    module.startup = AsyncMock(return_value=None)
    module.shutdown = AsyncMock()
    module.health = AsyncMock(return_value={"health": True, "message": "ready"})
    manager.register(module)
    await manager._start_modules("reload")
    assert manager.loaded == {"hotreload"}
    assert await manager.check_health("reload") == {
        "hotreload": {"health": True, "message": "ready"}
    }
    await manager.stop()


async def test_remove_accepts_module_alias(
    tmp_path, monkeypatch, module_manager_factory,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    await manager.add("hotreload", no_sync=True)
    assert manager.list() == {"hotreload": "1"}
    assert set(manager.deployments) == {"hotreload"}
    await manager.remove("reload", no_sync=True)
    assert manager.list() == {}
    assert manager.deployments == set()


@pytest.mark.parametrize("operation", ["add", "install"])
async def test_add_and_install_do_not_resolve_module_aliases(
    tmp_path, monkeypatch, module_manager_factory, operation,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    with pytest.raises(DependencyError, match="Module not found: reload"):
        await getattr(manager, operation)("reload", no_sync=True)
    assert manager.list() == {}


async def test_uninstall_accepts_module_alias(
    tmp_path, monkeypatch, module_manager_factory,
):
    package = f"alias_{uuid4().hex}"
    root = tmp_path / package
    root.mkdir()
    (root / "__init__.py").touch()
    directory = module_directory(root, "hotreload", ["reload"])
    monkeypatch.syspath_prepend(str(tmp_path))
    manager = module_manager_factory(root, package=package)
    monkeypatch.setattr(manager._dependencies, "install", AsyncMock())
    monkeypatch.setattr(manager._dependencies, "uninstall_packages", AsyncMock())
    monkeypatch.setattr("send2trash.send2trash", shutil.rmtree)
    await manager.add("hotreload", no_sync=True)
    await manager.uninstall("reload")
    assert manager.deployments == set()
    assert not directory.exists()
