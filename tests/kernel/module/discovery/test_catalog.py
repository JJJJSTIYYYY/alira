"""Management reads module.yaml without executing entry code."""

import pytest

from alira.kernel.module.dependencies import DependencyError
from alira.kernel.module.discovery.catalog import ModuleCatalog
from alira.kernel.module.metadata import ModuleMetadataManager, module_metadata_manager


def entry(root, name, manifest):
    folder = root / name
    folder.mkdir()
    (folder / "main.py").write_text("invalid syntax !!!")
    (folder / "module.yaml").write_text(manifest)
    return folder


def test_listing_does_not_parse_entries_or_dependencies(tmp_path):
    entry(tmp_path, "demo", "invalid yaml: [")
    entry(tmp_path, "pending", "")
    entry(tmp_path, ".staging", "")
    (tmp_path / "legacy").mkdir()
    (tmp_path / "legacy/main.py").touch()
    assert ModuleMetadataManager._new_for_tests().names(tmp_path) == ["demo", "pending"]


def test_metadata_is_read_without_parsing_entry_or_using_directory_name(tmp_path):
    folder = entry(tmp_path, "repository-commit", """name: demo
version: "1.0"
required_modules: [base]
requirements:
  - "httpx[socks]>=0.28,<1"
  - 'fastapi; python_version >= "3.12"'
""")
    spec = ModuleMetadataManager._new_for_tests().read(folder)
    assert spec.name == "demo"
    assert spec.required_modules == ["base"]
    assert spec.requirements == ["httpx[socks]>=0.28,<1", 'fastapi; python_version >= "3.12"']


@pytest.mark.parametrize(
    "manifest, message",
    [
        ("name: other\nversion: '1'", "does not match"),
        ("version: '1'", "name"),
        ("name: demo", "version"),
        ("name: demo\nversion: 1.0", "version"),
        ("name: demo\nversion: '1'\nrequired_modules: base", "list"),
        ("name: demo\nversion: '1'\nrequirements: deps.txt", "list"),
        ("name: demo\nversion: '1'\nrequirements: ['-r deps.txt']", "Invalid Python"),
        ("name: demo\nversion: '1'\nrequirements: [42]", "list"),
        ("name: demo\nversion: '1'\nemail: []", "email"),
        ("name: demo\nversion: '1'\nrequirements_txt: deps.txt", "Unknown"),
        ("name: demo\nname: other", "Duplicate"),
        ("name: !!python/object:os.system {}", "Cannot read"),
        ("[", "Cannot read"),
        ("[]", "mapping"),
    ],
)
def test_invalid_metadata_is_reported_before_execution(tmp_path, manifest, message):
    folder = entry(tmp_path, "demo", manifest)
    with pytest.raises(DependencyError, match=message):
        ModuleMetadataManager._new_for_tests().read(folder, name="demo")


def test_selection_reports_missing_prerequisites_and_cycles(tmp_path):
    entry(tmp_path, "a", "name: a\nversion: '1'\nrequired_modules: [b]")
    catalog = ModuleCatalog(tmp_path)
    with pytest.raises(DependencyError, match="Module not found: b"):
        catalog.select(["a"])
    entry(tmp_path, "b", "name: b\nversion: '1'\nrequired_modules: [a]")
    with pytest.raises(DependencyError, match="cycle"):
        catalog.select(["a"])


def test_excluded_branch_contributes_no_constraints_aliases_or_prerequisites(tmp_path):
    entry(tmp_path, "base", "name: base\nversion: '1'")
    entry(tmp_path, "unused", "name: unused\nversion: '1'\nalias: [base]")
    entry(tmp_path, "branch", "name: branch\nversion: '1'\nrequired_modules: [missing]")
    entry(
        tmp_path, "candidate",
        "name: candidate\nversion: '1'\nrequired_modules: [unused, base>=2, branch]",
    )
    selected = ModuleCatalog(tmp_path).select(["candidate", "base"], exclude={"missing"})
    assert list(selected) == ["base"]


def test_uncached_selection_reads_latest_transitive_declarations(tmp_path):
    consumer = entry(
        tmp_path, "consumer", "name: consumer\nversion: '1'\nrequired_modules: [base>=1]",
    )
    base = entry(tmp_path, "base", "name: base\nversion: '1'")
    catalog = ModuleCatalog(tmp_path)
    original = catalog.select(["consumer"])
    (consumer / "module.yaml").write_text(
        "name: consumer\nversion: '2'\nrequired_modules: [base>=2]\n"
    )
    (base / "module.yaml").write_text("name: base\nversion: '2'\n")

    current = catalog.select(["consumer"], use_cache=False)

    assert list(current) == ["base", "consumer"]
    assert {name: spec.version for name, spec in current.items()} == {
        "base": "2", "consumer": "2",
    }
    assert module_metadata_manager.read(consumer) is original["consumer"]
    assert module_metadata_manager.read(base) is original["base"]
