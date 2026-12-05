"""Source ownership caching retains registration, path and isolation semantics."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from alira.kernel.module import BaseModule, ModuleLoadError


def test_repeated_source_lookup_skips_filesystem_resolution(
    module_manager_factory, tmp_path, monkeypatch,
):
    manager = module_manager_factory(tmp_path)
    manager.register(BaseModule("demo", "1"))
    source = tmp_path / "demo" / "worker.py"
    assert manager.module_name_for_path(source) == "demo"

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", Mock(side_effect=AssertionError("Cache miss")))
        assert manager.module_name_for_path(str(source)) == "demo"


def test_registering_nested_module_invalidates_cached_parent(
    module_manager_factory, tmp_path,
):
    manager = module_manager_factory(tmp_path)
    manager.register(BaseModule("outer", "1"))
    nested = tmp_path / "outer" / "nested"
    source = nested / "worker.py"
    assert manager.module_name_for_path(source) == "outer"

    manager._registry.register(BaseModule("inner", "1"), directory=nested)
    assert manager.module_name_for_path(source) == "inner"


def test_source_location_update_invalidates_previous_ownership(
    module_manager_factory, tmp_path,
):
    manager = module_manager_factory(tmp_path)
    module = BaseModule("demo", "1")
    manager.register(module)
    previous = tmp_path / "demo" / "worker.py"
    assert manager.module_name_for_path(previous) == "demo"

    current = tmp_path / "independent-repository"
    manager._registry.register(module, directory=current)
    with pytest.raises(ModuleLoadError):
        manager.module_name_for_path(previous)
    assert manager.module_name_for_path(current / "worker.py") == "demo"


def test_same_instance_registration_preserves_warm_index(
    module_manager_factory, tmp_path, monkeypatch,
):
    manager = module_manager_factory(tmp_path)
    module = BaseModule("demo", "1")
    manager.register(module)
    source = tmp_path / "demo" / "worker.py"
    assert manager.module_name_for_path(source) == "demo"
    manager.register(module)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "resolve", Mock(side_effect=AssertionError("Cache miss")))
        assert manager.module_name_for_path(source) == "demo"


def test_unowned_path_can_be_resolved_after_registration(module_manager_factory, tmp_path):
    manager = module_manager_factory(tmp_path)
    source = tmp_path / "late" / "worker.py"
    with pytest.raises(ModuleLoadError):
        manager.module_name_for_path(source)
    manager.register(BaseModule("late", "1"))
    assert manager.module_name_for_path(source) == "late"


def test_relative_path_cache_keys_include_working_directory(
    module_manager_factory, tmp_path, monkeypatch,
):
    manager = module_manager_factory(tmp_path)
    for name in ("first", "second"):
        (tmp_path / name).mkdir()
        manager.register(BaseModule(name, "1"))
        monkeypatch.chdir(tmp_path / name)
        assert manager.module_name_for_path("worker.py") == name
    monkeypatch.chdir(tmp_path / "first")
    assert manager.module_name_for_path("worker.py") == "first"


def test_symlink_parent_segments_are_resolved_before_owner_selection(
    module_manager_factory, tmp_path,
):
    manager = module_manager_factory(tmp_path)
    for name in ("first", "second"):
        (tmp_path / name / "nested").mkdir(parents=True)
        manager.register(BaseModule(name, "1"))
    alias = tmp_path / "first" / "alias"
    alias.symlink_to(tmp_path / "second" / "nested", target_is_directory=True)
    source = alias / ".." / "worker.py"
    assert manager.module_name_for_path(source) == "second"
    assert manager.module_name_for_path(source) == "second"


def test_registries_keep_independent_path_indexes(module_manager_factory, tmp_path):
    first = module_manager_factory(tmp_path)
    second = module_manager_factory(tmp_path)
    root = tmp_path / "shared-source"
    first._registry.register(BaseModule("first", "1"), directory=root)
    second._registry.register(BaseModule("second", "1"), directory=root)
    source = root / "worker.py"
    assert first.module_name_for_path(source) == "first"
    assert second.module_name_for_path(source) == "second"
    assert first.module_name_for_path(source) == "first"


def test_index_evicts_old_paths_and_keeps_recently_used_paths(
    module_manager_factory, tmp_path, monkeypatch,
):
    manager = module_manager_factory(tmp_path)
    manager.register(BaseModule("demo", "1"))
    root = tmp_path / "demo"
    cold, hot = root / "cold.py", root / "hot.py"
    manager.module_name_for_path(cold)
    manager.module_name_for_path(hot)
    capacity = manager._registry._source_module_index.cache_info().maxsize
    for index in range(capacity - 1):
        assert manager.module_name_for_path(root / f"worker-{index}.py") == "demo"
        assert manager.module_name_for_path(hot) == "demo"

    with monkeypatch.context() as patch:
        resolve = Mock(wraps=Path.resolve, side_effect=None)
        patch.setattr(Path, "resolve", lambda path: resolve(path))
        assert manager.module_name_for_path(hot) == "demo"
        resolve.assert_not_called()
        assert manager.module_name_for_path(cold) == "demo"
        resolve.assert_called_once_with(cold)
