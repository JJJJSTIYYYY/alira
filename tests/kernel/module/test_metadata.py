"""One metadata authority serves source lookup and all manifest consumers."""

import json
from importlib import import_module
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from alira.kernel.comlink import ComlinkBus
from alira.kernel.module import DependencyError, ModuleLoadError
from alira.kernel.module.metadata import ModuleMetadataManager, module_metadata_manager


def module(directory, name):
    directory.mkdir(parents=True)
    (directory / "module.yaml").write_text(f"name: {name}\nversion: '1'\n")
    (directory / "main.py").write_text("raise AssertionError('entry imported')\n")
    return directory


def test_manifest_name_is_independent_of_directory_and_entry_import(tmp_path):
    root = module(tmp_path / "repository-checkout", "example")
    assert ModuleMetadataManager._new_for_tests().find(root / "src" / "worker.py").name == "example"


def test_directory_cache_serves_new_files_without_filesystem_access(tmp_path, monkeypatch):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    assert metadata.find(root / "first.py").name == "example"
    with monkeypatch.context() as patch:
        fail = Mock(side_effect=AssertionError("filesystem access on cache hit"))
        patch.setattr(Path, "resolve", fail)
        patch.setattr(Path, "is_file", fail)
        patch.setattr(Path, "read_text", fail)
        assert metadata.find(root / "second.py").name == "example"
        assert metadata.find(root / "src" / "shared" / "events.py").name == "example"


def test_cached_directory_prefix_does_not_match_sibling_names(tmp_path):
    first = module(tmp_path / "example", "first")
    second = module(tmp_path / "example_extra", "second")
    metadata = ModuleMetadataManager._new_for_tests()
    assert metadata.find(first / "worker.py").name == "first"
    assert metadata.find(second / "worker.py").name == "second"
    with pytest.raises(ModuleLoadError, match="No module.yaml owns"):
        metadata.find(tmp_path / "example_unknown" / "worker.py")


def test_unowned_lookup_is_not_cached(tmp_path):
    metadata = ModuleMetadataManager._new_for_tests()
    root = tmp_path / "late"
    with pytest.raises(ModuleLoadError, match="No module.yaml owns"):
        metadata.find(root / "worker.py")
    module(root, "late")
    assert metadata.find(root / "worker.py").name == "late"


def test_relative_paths_use_current_working_directory(tmp_path, monkeypatch):
    metadata = ModuleMetadataManager._new_for_tests()
    for name in ("first", "second"):
        root = module(tmp_path / name, name)
        monkeypatch.chdir(root)
        assert metadata.find("worker.py").name == name
    monkeypatch.chdir(tmp_path / "first")
    assert metadata.find("worker.py").name == "first"


def test_symlinked_source_finds_real_manifest_directory(tmp_path):
    root = module(tmp_path / "repository", "example")
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    metadata = ModuleMetadataManager._new_for_tests()
    assert metadata.find(alias / "src" / "worker.py").name == "example"
    assert metadata.find(root / "other.py").name == "example"


def test_metadata_snapshot_is_complete_and_shared_across_consumers(tmp_path, monkeypatch):
    root = module(tmp_path / "example", "example")
    (root / "module.yaml").write_text(
        "name: example\nversion: '1.2'\nauthor: Alex\nrequirements: [httpx>=0.28]\n"
    )
    metadata = module_metadata_manager
    spec = metadata.read(root)
    assert spec.version == "1.2"
    assert spec.author == "Alex"
    assert spec.requirements == ["httpx>=0.28"]
    (root / "module.yaml").write_text("name: changed\nversion: '2'\n")
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("metadata reloaded")))
    assert metadata.read(root) is spec
    assert ModuleMetadataManager().read(root) is spec
    assert module_metadata_manager.find(root / "second.py") is spec


def test_metadata_read_does_not_require_python_entry_or_validate_dependency_order(tmp_path):
    (tmp_path / "module.yaml").write_text(
        "name: example\nversion: '1'\nrequired_modules: [missing]\nrequired_kernel: '>=999'\n"
    )
    spec = ModuleMetadataManager._new_for_tests().read(tmp_path)
    assert spec.name == "example"
    assert spec.required_modules == ["missing"]
    assert spec.required_kernel == ">=999"
    assert not (tmp_path / "main.py").exists()


def test_uncached_reads_follow_disk_changes_without_replacing_runtime_snapshot(tmp_path):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    manifest = root / "module.yaml"
    for version in ("2", "3"):
        manifest.write_text(
            f"name: example\nversion: '{version}'\nrequirements: [package=={version}]\n"
        )
        current = metadata.read(root, name="example", use_cache=False)
        assert current.version == version
        assert current.requirements == [f"package=={version}"]
        assert current.directory == root.resolve()
        assert metadata.read(root) is original
        assert metadata.find(root / "worker.py") is original
        assert original.version == "1"
        assert original.requirements == []


def test_uncached_read_does_not_seed_a_runtime_snapshot(tmp_path):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    assert metadata.read(root, use_cache=False).version == "1"
    (root / "module.yaml").write_text("name: example\nversion: '2'\n")
    assert metadata.read(root).version == "2"


def test_uncached_read_reports_changed_invalid_or_missing_manifest(tmp_path):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    manifest = root / "module.yaml"
    manifest.write_text("name: renamed\nversion: '2'\n")
    with pytest.raises(DependencyError, match="does not match"):
        metadata.read(root, name="example", use_cache=False)
    manifest.write_text("name: example\nversion: '2'\nrequirements: ['-r deps.txt']\n")
    with pytest.raises(DependencyError, match="Invalid Python requirement"):
        metadata.read(root, use_cache=False)
    manifest.unlink()
    with pytest.raises(DependencyError, match="Module not found"):
        metadata.read(root, use_cache=False)
    assert metadata.read(root) is original
    assert metadata.find(root / "worker.py") is original


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("name", "renamed"),
        ("version", "2"),
        ("version", "0.5"),
        ("description", "Updated description"),
        ("required_modules", ["base>=2"]),
        ("required_kernel", ">=3.1"),
        ("requirements", ["package>=2"]),
        ("author", "Alex"),
        ("email", "alex@example.test"),
        ("repository", "https://example.test/repo"),
        ("issue", "https://example.test/issues"),
    ],
)
def test_has_changes_compares_metadata_without_updating_cache(tmp_path, field, value):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    data = {"name": "example", "version": "1", field: value}
    (root / "module.yaml").write_text(json.dumps(data))

    assert metadata.has_changes(root)
    assert metadata.has_changes(root)
    assert metadata.read(root) is original
    assert metadata.find(root / "worker.py") is original
    assert original.name == "example"
    assert original.version == "1"
    assert original.requirements == []


def test_has_changes_ignores_source_and_yaml_formatting_changes(tmp_path):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    assert not metadata.has_changes(root)
    (root / "main.py").write_text("raise AssertionError('new code imported')\n")
    (root / "README.md").write_text("Updated source documentation")
    (root / "module.yaml").write_text(
        "# Reformatted declaration\nversion: '1'\nname: example\nrequirements: []\n"
    )
    assert not metadata.has_changes(root)
    assert metadata.read(root) is original


def test_changes_returns_before_after_snapshots_keyed_by_cached_names(tmp_path):
    metadata = ModuleMetadataManager._new_for_tests()
    assert metadata.changes() == {}
    second = module(tmp_path / "second", "second")
    first = module(tmp_path / "first", "first")
    unchanged = module(tmp_path / "unchanged", "unchanged")
    before_second = metadata.read(second)
    before_first = metadata.read(first)
    metadata.read(unchanged)
    assert metadata.changes() == {}

    (first / "module.yaml").write_text("name: renamed\nversion: '2'\n")
    (second / "module.yaml").write_text("name: second\nversion: '2'\n")
    for _ in range(2):
        changes = metadata.changes()
        assert list(changes) == ["first", "second"]
        for name, before in (("first", before_first), ("second", before_second)):
            assert set(changes[name]) == {"before", "after"}
            assert changes[name]["before"] is before
            assert changes[name]["after"].directory == before.directory
            assert changes[name]["after"].version == "2"
            assert metadata.read(before.directory) is before
            assert before.version == "1"
        assert changes["first"]["after"].name == "renamed"
        assert changes["second"]["after"].name == "second"


def test_has_changes_requires_a_cached_snapshot_without_creating_one(tmp_path):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    metadata.read(root, use_cache=False)
    with pytest.raises(DependencyError, match="not cached"):
        metadata.has_changes(root)
    (root / "module.yaml").write_text("name: example\nversion: '2'\n")
    assert metadata.read(root).version == "2"


@pytest.mark.parametrize("missing", [False, True])
def test_has_changes_reports_invalid_or_missing_current_declaration(tmp_path, missing):
    root = module(tmp_path / "example", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    manifest = root / "module.yaml"
    if missing:
        manifest.unlink()
    else:
        manifest.write_text("name: example\nversion: '2'\nrequirements: ['-r deps.txt']\n")
    with pytest.raises(DependencyError, match="Module not found|Invalid Python requirement"):
        metadata.has_changes(root)
    assert metadata.read(root) is original


def test_has_changes_matches_relative_and_symlinked_directories(tmp_path, monkeypatch):
    root = module(tmp_path / "example", "example")
    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    metadata = ModuleMetadataManager._new_for_tests()
    original = metadata.read(root)
    (root / "module.yaml").write_text("name: example\nversion: '2'\n")
    monkeypatch.chdir(tmp_path)
    assert metadata.has_changes("example")
    assert metadata.has_changes(alias)
    assert metadata.read(alias) is original


def test_independent_metadata_managers_have_independent_snapshots(tmp_path):
    root = module(tmp_path / "example", "first")
    first = ModuleMetadataManager._new_for_tests()
    spec = first.read(root)
    (root / "module.yaml").write_text("name: second\nversion: '2'\n")
    assert ModuleMetadataManager._new_for_tests().read(root).name == "second"
    assert first.read(root) is spec
    assert spec.name == "first"


def test_invalid_manifest_is_reported_and_can_be_fixed_before_retry(tmp_path):
    root = module(tmp_path / "example", "example")
    (root / "module.yaml").write_text("name: invalid\nname: duplicate\nversion: '1'\n")
    metadata = ModuleMetadataManager._new_for_tests()
    with pytest.raises(ModuleLoadError, match="Duplicate"):
        metadata.find(root / "worker.py")
    (root / "module.yaml").write_text("name: repaired\nversion: '1'\n")
    assert metadata.find(root / "worker.py").name == "repaired"


def test_registry_and_comlink_share_the_same_complete_snapshot(
    tmp_path, monkeypatch, module_manager_factory,
):
    package = f"metadata_{uuid4().hex}"
    root = module(tmp_path / package / "example", "example")
    (root.parent / "__init__.py").touch()
    (root / "main.py").write_text(
        "from alira.kernel.module import BaseModule\nclass Module(BaseModule): pass\n"
    )
    (root / "worker.py").write_text(
        "def subscribed(bus):\n    return bus.is_registered('unused')\n"
    )
    monkeypatch.syspath_prepend(str(tmp_path))
    metadata = module_metadata_manager
    manager = module_manager_factory(root.parent, package=package)
    comlink = ComlinkBus()
    spec = metadata.read(root)
    monkeypatch.setattr(Path, "read_text", Mock(side_effect=AssertionError("metadata reloaded")))
    modules = manager._runtime.discover({"example": root})
    assert modules["example"].name == spec.name
    assert modules["example"].version == spec.version
    assert module_metadata_manager.find(root / "worker.py") is spec
    worker = import_module(f"{package}.example.worker")
    assert not worker.subscribed(comlink)


def test_cached_metadata_still_checks_the_selected_source_name(tmp_path):
    root = module(tmp_path / "repository", "example")
    metadata = ModuleMetadataManager._new_for_tests()
    spec = metadata.read(root)
    with pytest.raises(DependencyError, match="does not match"):
        metadata.read(root, name="wrong")
    assert metadata.read(root, name="example") is spec


def test_normal_construction_preserves_the_singleton_metadata(tmp_path):
    metadata = ModuleMetadataManager()
    assert metadata is module_metadata_manager
    root = module(tmp_path / "example", "example")
    spec = metadata.read(root)
    assert ModuleMetadataManager() is metadata
    assert ModuleMetadataManager().read(root) is spec


def test_isolated_test_factory_preserves_the_process_singleton(tmp_path):
    singleton = ModuleMetadataManager()
    first = ModuleMetadataManager._new_for_tests()
    second = ModuleMetadataManager._new_for_tests()
    assert first is not second
    assert first is not singleton
    root = module(tmp_path / "example", "first")
    spec = first.read(root)
    (root / "module.yaml").write_text("name: second\nversion: '2'\n")
    assert second.read(root).name == "second"
    assert first.read(root) is spec
    assert ModuleMetadataManager() is singleton
