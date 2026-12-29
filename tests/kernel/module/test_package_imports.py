"""Observe runtime ownership against real imports from isolated distributions."""

import importlib
import os
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from uuid import uuid4

import pytest

from alira.kernel import BaseModule
from alira.kernel.module.dependencies import environment


@pytest.fixture
def local_packages(tmp_path, module_manager_factory, monkeypatch):
    root = tmp_path / "site"
    root.mkdir()
    monkeypatch.syspath_prepend(str(root))
    namespace = f"plugins_{uuid4().hex}"
    (root / namespace).mkdir()

    def install(name, *, requires=(), files=(), version="1"):
        info = root / f"{name.replace('-', '_')}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(
            f"Metadata-Version: 2.3\nName: {name}\nVersion: {version}\n"
            + "".join(f"Requires-Dist: {entry}\n" for entry in requires)
        )
        (info / "RECORD").write_text("".join(f"{namespace}/{path},,\n" for path in files))
        return info

    try:
        yield module_manager_factory(tmp_path), root / namespace, install
    finally:
        for key in tuple(sys.modules):
            if key.partition(".")[0] == namespace:
                del sys.modules[key]


async def test_runtime_closure_tracks_extras_cycles_shared_and_missing_packages(local_packages):
    manager, _, install = local_packages
    install("sample-bridge", requires=[
        "Shared.Pkg", "optional-child[feature]; extra == 'enabled'",
        "skipped; python_version < '0'",
    ])
    install("shared-pkg", requires=["sample-bridge"])
    install("optional-child", requires=["missing-pkg; extra == 'feature'"])
    manager.register(BaseModule(
        "first", "1", requirements=["sample_bridge", "Sample-Bridge[enabled]", "shared_pkg"],
    ))
    manager.register(BaseModule("second", "1", requirements=["shared-pkg"]))

    packages = manager.preview_unload("first").packages
    assert set(packages) == {"sample-bridge", "shared-pkg", "optional-child", "missing-pkg"}
    assert packages["optional-child"].modules == {"first"}
    assert packages["missing-pkg"].version is None
    assert packages["shared-pkg"].remaining_modules == {"second"}
    await manager.unload("first")
    assert set(manager.preview_unload("second").packages) == {"shared-pkg", "sample-bridge"}


async def test_last_owner_releases_only_matching_imports_after_install_files_disappear(
    local_packages,
):
    manager, namespace, install = local_packages
    install("sample-parent", requires=["shared-pkg"])
    info = install("shared-pkg", files=["implementation.py"])
    source = namespace / "implementation.py"
    source.write_text("VALUE = 1\n")
    (namespace / "peer.py").write_text("VALUE = 2\n")
    manager.register(BaseModule("first", "1", requirements=["sample-parent"]))
    manager.register(BaseModule("second", "1", requirements=["shared-pkg"]))
    owner = importlib.import_module(namespace.name)
    peer = importlib.import_module(f"{namespace.name}.peer")
    key = f"{namespace.name}.implementation"
    old = importlib.import_module(key)

    await manager.unload("first")
    assert importlib.import_module(key) is old
    source.unlink()
    (info / "RECORD").unlink()
    (info / "METADATA").unlink()
    info.rmdir()
    await manager.unload("second")
    assert key not in sys.modules
    assert not hasattr(owner, "implementation")
    assert importlib.import_module(peer.__name__) is peer
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(key)


async def test_upgraded_distribution_and_same_size_source_are_reimported(local_packages):
    manager, namespace, install = local_packages
    info = install("sample-lib", files=["impl.py"])
    source = namespace / "impl.py"
    source.write_text("VALUE = 1\n")
    timestamp = source.stat().st_mtime
    manager.register(BaseModule("demo", "1", requirements=["sample-lib==1"]))
    key = f"{namespace.name}.impl"
    original = importlib.import_module(key)
    assert original.VALUE == 1

    source.write_text("VALUE = 2\n")
    os.utime(source, (timestamp, timestamp))
    (info / "METADATA").write_text("Name: sample-lib\nVersion: 2\n")
    await manager.unload("demo")
    manager.register(BaseModule("demo", "2", requirements=["sample-lib==2"]))
    assert manager.preview_unload("demo").packages["sample-lib"].version == "1"
    assert importlib.import_module(key).VALUE == 2
    assert original.VALUE == 1


async def test_owners_registered_across_an_upgrade_keep_both_source_generations(local_packages):
    manager, namespace, install = local_packages
    info = install("provider", files=["old.py"])
    (namespace / "old.py").touch()
    manager.register(BaseModule("first", "1", requirements=["provider"]))
    original = importlib.import_module(f"{namespace.name}.old")

    (info / "METADATA").write_text("Name: provider\nVersion: 2\n")
    (info / "RECORD").write_text(f"{namespace.name}/new.py,,\n")
    (namespace / "new.py").touch()
    manager.register(BaseModule("second", "1", requirements=["provider"]))
    updated = importlib.import_module(f"{namespace.name}.new")

    await manager.unload("first")
    assert importlib.import_module(original.__name__) is original
    assert importlib.import_module(updated.__name__) is updated
    await manager.unload("second")
    assert original.__name__ not in sys.modules
    assert updated.__name__ not in sys.modules


async def test_late_install_before_startup_supplies_transitive_imports(local_packages):
    manager, namespace, install = local_packages
    manager.register(BaseModule("demo", "1", requirements=["sample-lib"]))
    install("sample-lib", requires=["child-lib"])
    install("child-lib", files=["child.py"])
    (namespace / "child.py").write_text("VALUE = 1\n")
    await manager.run("demo", no_sync=True)
    packages = manager.preview_unload("demo").packages
    assert packages["sample-lib"].version is None
    assert packages["child-lib"].modules == {"demo"}
    key = f"{namespace.name}.child"
    importlib.import_module(key)
    await manager.unload("demo")
    assert key not in sys.modules


async def test_upgrade_before_startup_replaces_unstarted_dependency_claims(local_packages):
    manager, namespace, install = local_packages
    provider = install("sample-provider", requires=["old-child"])
    install("old-child")
    install("new-child", files=["child.py"])
    (namespace / "child.py").write_text("VALUE = 2\n")
    key = f"{namespace.name}.child"

    class Consumer(BaseModule):
        async def startup(self):
            self.child = importlib.import_module(f"{namespace.name}.provider").child

    consumer = Consumer("first", "1", requirements=["sample-provider"])
    manager.register(consumer)
    assert "old-child" in manager.preview_unload("first").packages
    provider.rename(provider.with_suffix(".old"))
    install("sample-provider", version="2", requires=["new-child"], files=["provider.py"])
    (namespace / "provider.py").write_text("from . import child\n")
    manager.register(BaseModule("second", "1", requirements=["new-child"]))
    await manager.run("first", "second", no_sync=True)

    claims = manager.preview_unload("first").packages
    assert set(claims) == {"sample-provider", "new-child"}
    assert claims["sample-provider"].version == "1"
    assert claims["new-child"].remaining_modules == {"second"}
    await manager.unload("second")
    assert importlib.import_module(key) is consumer.child
    await manager.unload("first")
    assert key not in sys.modules


@pytest.mark.parametrize("moved", [False, True])
async def test_later_distribution_claim_prevents_removal_of_a_live_import(local_packages, moved):
    manager, namespace, install = local_packages
    first = install("original-owner", files=["shared.py"])
    (namespace / "shared.py").write_text("VALUE = 1\n")
    manager.register(BaseModule("first", "1", requirements=["original-owner"]))
    await manager.run("first", no_sync=True)

    if moved:
        (first / "RECORD").write_text("")
    install("next-owner", files=["shared.py"])
    manager.register(BaseModule("second", "1", requirements=["next-owner"]))
    await manager.run("second", no_sync=True, protect_running=True)
    key = f"{namespace.name}.shared"
    shared = importlib.import_module(key)
    await manager.unload("first")
    assert manager.loaded == {"second"}
    assert importlib.import_module(key) is shared
    await manager.unload("second")
    assert (key not in sys.modules) == moved


@pytest.mark.parametrize("missing_at", ["registration", "unload"])
async def test_incomplete_kernel_metadata_disables_only_import_removal(
    local_packages, monkeypatch, missing_at,
):
    manager, namespace, install = local_packages
    install("sample-lib", files=["impl.py"])
    (namespace / "impl.py").write_text("VALUE = 1\n")
    demo = BaseModule("demo", "1", requirements=["sample-lib"])
    if missing_at == "unload":
        manager.register(demo)
    with monkeypatch.context() as patch:
        available = [
            dist for name, dist in environment.installed_distributions()[0].items()
            if name != "alira-harness"
        ]
        patch.setattr(environment, "distributions", lambda: available)
        if missing_at == "registration":
            manager.register(demo)
        assert manager.preview_unload("demo").packages["sample-lib"].ref_count == 1
        key = f"{namespace.name}.impl"
        imported = importlib.import_module(key)
        if missing_at == "unload":
            await manager.unload("demo")
    if missing_at == "registration":
        await manager.unload("demo")
    assert not manager.modules
    assert importlib.import_module(key) is imported


async def test_unload_preserves_protected_ambiguous_and_native_distributions(local_packages):
    manager, namespace, install = local_packages
    (manager.modules_dir / "pyproject.toml").write_text(
        '[dependency-groups]\ndev = ["dev-pkg"]\n'
    )
    install("dev-pkg", requires=["dev-child"])
    install("dev-child", files=["dev.py"])
    install("sample-lib", files=["both.py", "own.py"])
    install("also-owner", files=["both.py"])
    install("mixed-lib", files=["mixed.py", "extension" + EXTENSION_SUFFIXES[0]])
    manager.register(BaseModule("demo", "1", requirements=[
        "dev-child", "sample-lib", "mixed-lib", "packaging",
    ]))
    packaging = importlib.import_module("packaging")
    for item in ("dev", "both", "mixed", "own"):
        (namespace / f"{item}.py").touch()
        importlib.import_module(f"{namespace.name}.{item}")
    await manager.unload("demo")
    assert sys.modules["packaging"] is packaging
    for item in ("dev", "both", "mixed"):
        assert f"{namespace.name}.{item}" in sys.modules
    assert f"{namespace.name}.own" not in sys.modules
