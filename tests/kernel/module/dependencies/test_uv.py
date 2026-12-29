"""Exercise the real uv resolver and installer against offline local wheels."""

import asyncio
import importlib
import os
import shutil
import subprocess
import sys
from importlib.metadata import distributions
from uuid import uuid4
from zipfile import ZipFile

import pytest

from alira.kernel.module import BaseModule
from alira.kernel.module.dependencies import DependencyError
from alira.kernel.module.dependencies import environment as package_environment
from alira.kernel.module.dependencies.uv import resolve_requirements, run_uv
from alira.kernel.module.metadata import module_metadata_manager

deployment_module = importlib.import_module(
    "alira.kernel.module.dependencies.deployment"
)


def wheel(directory, name, version, dependencies=(), extras=(), *, source=""):
    normalized = name.replace("-", "_")
    info = f"{normalized}-{version}.dist-info"
    path = directory / f"{normalized}-{version}-py3-none-any.whl"
    metadata = f"Metadata-Version: 2.3\nName: {name}\nVersion: {version}\n"
    metadata += "".join(f"Provides-Extra: {extra}\n" for extra in extras)
    metadata += "".join(f"Requires-Dist: {dependency}\n" for dependency in dependencies)
    with ZipFile(path, "w") as archive:
        archive.writestr(f"{normalized}/__init__.py", source)
        archive.writestr(f"{info}/METADATA", metadata)
        archive.writestr(
            f"{info}/WHEEL",
            "Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        )
        archive.writestr(
            f"{info}/RECORD",
            "".join(
                f"{entry},,\n" for entry in [*archive.namelist(), f"{info}/RECORD"]
            ),
        )
    return path


class Service(BaseModule):
    def __init__(self, name):
        super().__init__(name, "1.0")
        self.running = False

    async def startup(self):
        self.running = True

    async def shutdown(self):
        self.running = False


@pytest.fixture
def environment(tmp_path, monkeypatch):
    uv = shutil.which("uv")
    assert uv is not None, "uv is required for module dependency integration tests"
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("UV_OFFLINE", "1")
    virtualenv = tmp_path / "environment"
    subprocess.run(
        [uv, "venv", "--python", sys.executable, str(virtualenv)],
        check=True,
        capture_output=True,
    )
    interpreter = virtualenv / "bin" / "python"
    site = next((virtualenv / "lib").glob("python*/site-packages"))
    scripts = tmp_path / "bin"
    scripts.mkdir()
    executable = scripts / "uv"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import os, sys\n"
        "arguments = sys.argv[1:]\n"
        "if arguments[:2] == ['pip', 'compile']:\n"
        f"    arguments.extend(['--no-index', '--find-links', {str(tmp_path / 'wheels')!r}])\n"
        f"arguments[arguments.index('--python') + 1] = {str(interpreter)!r}\n"
        f"os.execv({uv!r}, [{uv!r}, *arguments])\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(scripts) + os.pathsep + os.environ["PATH"])
    # Let deployment and runtime see the same isolated kernel and managed wheels.
    kernel = tmp_path / "kernel" / "alira_harness-1.dist-info"
    kernel.mkdir(parents=True)
    (kernel / "METADATA").write_text("Name: alira-harness\nVersion: 1\n")
    monkeypatch.setattr(
        package_environment, "distributions",
        lambda: distributions(path=[str(kernel.parent), str(site)]),
    )
    packages = tmp_path / "wheels"
    packages.mkdir()
    wheel(packages, "shared-pkg", "1.0")
    wheel(packages, "shared-pkg", "2.0")
    wheel(packages, "left-pkg", "1.0", ["shared-pkg>=1,<3"])
    wheel(packages, "right-pkg", "1.0", ["shared-pkg<2"])
    wheel(packages, "leaf-pkg", "1.0")
    wheel(packages, "extra-pkg", "1.0", ['leaf-pkg; extra == "feature"'], ["feature"])
    return tmp_path, packages, site


def add_module(manager, wheelhouse, name, requirements):
    directory = manager.modules_dir / name
    directory.mkdir()
    (directory / "module.yaml").write_text(
        f"name: {name}\nversion: '1.0'\nrequirements: {requirements.splitlines()!r}\n"
    )
    (directory / "src").mkdir()
    (directory / "main.py").touch()
    module = Service(name)
    module.requirements = requirements.splitlines()
    manager.register(module)
    return module


def installed(site):
    return {
        distribution.metadata["Name"]: distribution.version
        for distribution in distributions(path=[str(site)])
    }


async def test_runtime_reload_imports_upgraded_and_reinstalled_wheels(
    environment, module_manager_factory, monkeypatch,
):
    root, packages, site = environment
    package = f"modules_{uuid4().hex}"
    dependency = f"runtime_{uuid4().hex}"
    project = dependency.replace("_", "-")
    monkeypatch.syspath_prepend(str(site))
    monkeypatch.syspath_prepend(str(root))
    modules = root / package
    demo = modules / "demo"
    demo.mkdir(parents=True)
    (modules / "__init__.py").touch()
    manager = module_manager_factory(modules, package=package)

    def publish(version):
        wheel(packages, project, version, source=f"VERSION = {version!r}\n")
        (demo / "module.yaml").write_text(
            f"name: demo\nversion: '{version}'\nrequirements: ['{project}=={version}']\n"
        )
        (demo / "main.py").write_text(
            "from alira.kernel import BaseModule\n"
            "class Module(BaseModule):\n"
            "    async def startup(self):\n"
            f"        import {dependency} as library\n"
            f"        self.versions = ({version!r}, library.VERSION)\n"
        )

    try:
        publish("1.0")
        await manager.add("demo")
        await manager.run("demo")
        assert manager.modules["demo"].versions == ("1.0", "1.0")
        publish("2.0")
        await manager.add("demo")
        assert installed(site) == {project: "2.0"}
        await manager.unload("demo")
        await manager.run("demo", protect_running=True)
        assert manager.modules["demo"].versions == ("2.0", "2.0")

        await manager.remove("demo")
        assert installed(site) == {}
        await manager.unload("demo")
        assert dependency not in sys.modules
        await manager.add("demo", no_sync=True)
        await manager.run("demo", protect_running=True)
        assert installed(site) == {project: "2.0"}
        assert manager.modules["demo"].versions == ("2.0", "2.0")
        await manager.unload("demo")
    finally:
        await manager.stop()


@pytest.mark.parametrize(
    ("operation", "source_kind"),
    [("add", "name"), ("add", "directory"), ("add", "manifest"), ("install", "manifest")],
)
async def test_runtime_management_installs_latest_declarations_without_refreshing_modules(
    environment, module_manager_factory, monkeypatch, operation, source_kind,
):
    root, packages, site = environment
    sources = root / "modules"
    sources.mkdir()
    manager = module_manager_factory(sources)
    base = add_module(manager, packages, "base", "leaf-pkg==1.0")
    demo = add_module(manager, packages, "demo", "shared-pkg==1.0")
    demo.required_modules = ["base>=1"]
    manifest = sources / "demo/module.yaml"
    manifest.write_text(manifest.read_text() + "required_modules: [base>=1]\n")
    original = {
        name: module_metadata_manager.read(sources / name) for name in ("base", "demo")
    }
    await manager.add("demo")
    await manager._start_modules("demo")
    try:
        assert base.running and demo.running
        assert installed(site) == {"leaf-pkg": "1.0", "shared-pkg": "1.0"}
        (sources / "base/module.yaml").write_text(
            "name: base\nversion: '2.0'\nrequirements: [leaf-pkg==1.0]\n"
        )
        manifest.write_text(
            "name: demo\nversion: '2.0'\nrequired_modules: [base>=2]\n"
            "requirements: [shared-pkg==2.0]\n"
        )

        if source_kind == "manifest":
            package = root / "package.yml"
            package.write_text(
                f"modules:\n  - source: {sources / 'base'}\n  - source: {sources / 'demo'}\n"
            )
            await getattr(manager, operation)(manifest=package)
        else:
            selected = (
                ["base", "demo"] if source_kind == "name"
                else [str(sources / name) for name in ("base", "demo")]
            )
            await manager.add(*selected)

        assert installed(site) == {"leaf-pkg": "1.0", "shared-pkg": "2.0"}
        assert manager.list() == {"base": "2.0", "demo": "2.0"}
        lock = manager._dependencies.ledger.read_lock()
        assert lock["modules"]["demo"]["required-modules"] == ["base>=2"]
        assert lock["packages"]["shared-pkg"]["version"] == "2.0"
        assert dict(manager.modules) == {"base": base, "demo": demo}
        assert manager.loaded == {"base", "demo"}
        assert base.running and demo.running
        assert base.version == demo.version == "1.0"
        assert demo.requirements == ["shared-pkg==1.0"]
        assert demo.required_modules == ["base>=1"]
        for name, snapshot in original.items():
            assert module_metadata_manager.read(sources / name) is snapshot
            assert snapshot.version == "1.0"

        async def unexpected_sync(*args, **kwargs):
            raise AssertionError("Prepared deployment needed another package synchronization")

        monkeypatch.setattr(manager, "sync", unexpected_sync)
        await manager.prepare_run("demo", locked=True)
    finally:
        await manager.stop()
    assert not base.running and not demo.running


@pytest.mark.parametrize("builtin_exists", [False, True])
async def test_external_repository_installs_without_a_builtin_directory(
    environment, module_manager_factory, builtin_exists
):
    root, _, site = environment
    builtin = root / "optional/builtins"
    if builtin_exists:
        builtin.mkdir(parents=True)
    manager = module_manager_factory(builtin)
    repository = root / "external"
    (repository / "src").mkdir(parents=True)
    (repository / "main.py").touch()
    (repository / "module.yaml").write_text(
        "name: example\nversion: '1'\nrequirements: [left-pkg==1.0]\n"
    )
    await manager.add(str(repository))

    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    assert manager.list() == {"example": "1"}
    assert builtin.exists() == builtin_exists


async def test_shared_transitive_packages_resolve_once_and_uninstall_at_last_reference(
    environment, module_manager_factory
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    left = add_module(manager, packages, "left", "Left_Pkg>=1\nleft-pkg>=1")
    right = add_module(manager, packages, "right", "right-pkg>=1")
    await manager.add("left", "right")
    await manager._start_modules()
    assert left.running and right.running
    # A separate solve of left would choose shared 2.0; joint solving must find 1.0.
    assert installed(site) == {
        "left-pkg": "1.0",
        "right-pkg": "1.0",
        "shared-pkg": "1.0",
    }
    assert manager.dependencies["shared-pkg"].ref_count == 2
    await manager.stop()
    assert not left.running and not right.running
    assert installed(site) == {
        "left-pkg": "1.0",
        "right-pkg": "1.0",
        "shared-pkg": "1.0",
    }
    await manager.remove("left")
    assert installed(site) == {"right-pkg": "1.0", "shared-pkg": "1.0"}
    assert manager.dependencies["shared-pkg"].modules == {"right"}
    await manager.remove(*manager.deployments)
    assert installed(site) == {}
    assert not manager.dependencies


async def test_conflicting_versions_fail_before_environment_or_startup_changes(
    environment, module_manager_factory
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    first = add_module(manager, packages, "a", "shared-pkg==1.0")
    second = add_module(manager, packages, "b", "shared-pkg==2.0")
    with pytest.raises(DependencyError, match="No solution found"):
        await manager.add("a", "b")
    assert not first.running and not second.running
    assert not manager.dependencies
    assert installed(site) == {}


async def test_inline_extras_markers_and_reference_counts(
    environment, module_manager_factory
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    add_module(
        manager,
        packages,
        "extra",
        'extra-pkg[feature]==1.0\nmissing-pkg; python_version < "2"',
    )
    add_module(manager, packages, "leaf", "leaf-pkg")
    await manager.add("extra", "leaf")
    await manager._start_modules()
    assert installed(site) == {"extra-pkg": "1.0", "leaf-pkg": "1.0"}
    assert manager.dependencies["leaf-pkg"].ref_count == 2
    await manager.stop()
    await manager.remove("extra")
    assert installed(site) == {"leaf-pkg": "1.0"}
    await manager.remove(*manager.deployments)
    assert installed(site) == {}


async def test_kernel_packages_are_pinned_and_never_removed(
    environment, module_manager_factory, monkeypatch
):
    root, packages, site = environment
    await run_uv(
        "install",
        "--no-index",
        "--find-links",
        str(packages),
        "shared-pkg==1.0",
        cwd=root,
    )
    monkeypatch.setattr(
        deployment_module, "kernel_packages", lambda: {"shared-pkg": "1.0"}
    )
    manager = module_manager_factory(root)
    add_module(manager, packages, "a", "left-pkg")
    await manager.add("a")
    await manager._start_modules()
    assert "shared-pkg" not in manager.dependencies
    await manager.stop()
    add_module(manager, packages, "incompatible", "shared-pkg==2.0")
    with pytest.raises(DependencyError, match="No solution found"):
        await manager.add("incompatible")
    await manager.remove("a")
    assert installed(site) == {"shared-pkg": "1.0"}


async def test_removal_preserves_dev_packages_and_their_transitive_dependencies(
    environment, module_manager_factory
):
    root, packages, site = environment
    wheel(packages, "dev-pkg", "1.0", ["shared-pkg==1.0", "extra-pkg[feature]"])
    project = root / "pyproject.toml"
    project.write_text(
        '[dependency-groups]\ndev = [{include-group = "testing"}]\n'
        'testing = ["dev-pkg"]\n'
    )
    before = project.read_bytes()
    await run_uv(
        "install",
        "--no-index",
        "--find-links",
        str(packages),
        "dev-pkg",
        "right-pkg",
        cwd=root,
    )
    manager = module_manager_factory(root)
    add_module(manager, packages, "a", "left-pkg\ndev-pkg")
    await manager.add("a")
    assert installed(site) == {
        "dev-pkg": "1.0",
        "extra-pkg": "1.0",
        "leaf-pkg": "1.0",
        "shared-pkg": "1.0",
        "left-pkg": "1.0",
        "right-pkg": "1.0",
    }

    await manager.remove("a")
    retained = {
        "dev-pkg": "1.0",
        "extra-pkg": "1.0",
        "leaf-pkg": "1.0",
        "shared-pkg": "1.0",
        "right-pkg": "1.0",
    }
    assert installed(site) == retained
    assert not manager.deployments
    assert not manager.dependencies
    assert project.read_bytes() == before

    await manager.sync()
    assert installed(site) == {
        name: version for name, version in retained.items() if name != "right-pkg"
    }


async def test_uv_cancellation_reaps_process(tmp_path, monkeypatch):
    executable = tmp_path / "uv"
    pid_file = tmp_path / "pid"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import os, time\nfrom pathlib import Path\n"
        f"Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(60)\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    task = asyncio.create_task(run_uv("compile", cwd=tmp_path))

    async def wait_started():
        while not pid_file.is_file():
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(wait_started(), 3)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    with pytest.raises(ProcessLookupError):
        os.kill(int(pid_file.read_text()), 0)


async def test_failed_startup_preserves_deployment_until_explicit_removal(
    environment, module_manager_factory, capsys
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    module = add_module(manager, packages, "broken", "left-pkg")

    async def fail():
        raise RuntimeError("business startup failed")

    module.startup = fail
    await manager.add("broken")
    await manager._start_modules()
    assert "business startup failed" in capsys.readouterr().err
    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    await manager.stop()
    await manager.remove("broken")
    assert installed(site) == {}
    assert not manager.dependencies
    assert not manager.loaded


async def test_discovery_and_unselected_modules_never_install_packages(
    environment, module_manager_factory
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    selected = add_module(manager, packages, "selected", "left-pkg")
    inactive = add_module(manager, packages, "inactive", "unavailable-pkg==99")
    inactive.required_modules = ["missing"]
    assert manager.list() == {}
    assert installed(site) == {}
    assert not selected.running and not inactive.running
    await manager.add("selected")
    assert manager.list() == {"selected": "1.0"}
    await manager._start_modules("selected")
    assert selected.running and not inactive.running
    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    await manager.stop()
    await manager.remove(*manager.deployments)
    assert installed(site) == {}


async def test_real_resolver_upgrades_managed_packages_after_restart(
    environment, module_manager_factory, monkeypatch
):
    root, packages, site = environment
    first = module_manager_factory(root)
    add_module(first, packages, "a", "shared-pkg==1.0")
    await first.add("a")
    assert installed(site) == {"shared-pkg": "1.0"}
    state_dir = first._dependencies.ledger.directory

    from alira.kernel.module import ModuleManager

    # Model the next process without changing any production constructor.
    monkeypatch.setattr(module_metadata_manager, "_modules", {})
    second = ModuleManager._new_for_tests()
    second.modules_dir = root
    second._dependencies.ledger = type(first._dependencies.ledger)(state_dir)
    module = Service("a")
    module.requirements = ["shared-pkg>=2.0"]
    second.register(module)
    assert second.deployments == {"a"}
    (root / "a/module.yaml").write_text(
        "name: a\nversion: '1.0'\nrequirements: [shared-pkg>=2.0]\n"
    )
    await second.add("a")
    assert installed(site) == {"shared-pkg": "2.0"}
    await second._start_modules("a")
    assert second.loaded == {"a"}
    await second.stop()
    await second.remove("a")
    assert installed(site) == {}


async def test_visible_uv_progress_is_available_before_command_finishes(
    tmp_path, monkeypatch, capfd
):
    ready = tmp_path / "ready"
    release = tmp_path / "release"
    executable = tmp_path / "uv"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import sys, time\nfrom pathlib import Path\n"
        "print('installation progress', file=sys.stderr, flush=True)\n"
        f"Path({str(ready)!r}).touch()\n"
        f"while not Path({str(release)!r}).exists(): time.sleep(0.01)\n"
    )
    executable.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    task = asyncio.create_task(run_uv("install", cwd=tmp_path, capture=False))
    try:
        async with asyncio.timeout(3):
            while not ready.exists():
                await asyncio.sleep(0.01)
        assert not task.done()
        assert "installation progress" in capfd.readouterr().err
    finally:
        release.touch()
        await asyncio.wait_for(task, 3)


async def test_per_module_resolution_failure_preserves_uv_error_details(
    tmp_path, monkeypatch
):
    uv_code = importlib.import_module("alira.kernel.module.dependencies.uv")
    work = tmp_path / "work"
    work.mkdir()
    async def compile(files, constraints, directory, cwd):
        if directory.name == "combined":
            return {}
        raise DependencyError(f"detailed uv error for {files[0].name}")

    monkeypatch.setattr(uv_code, "_compile", compile)
    with pytest.raises(DependencyError, match="detailed uv error"):
        await resolve_requirements({"left": ["left"], "right": ["right"]}, {}, work, tmp_path)


async def test_lock_preferences_survive_loosened_constraints_but_allow_required_upgrade(
    environment, module_manager_factory, monkeypatch
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    add_module(manager, packages, "selected", "shared-pkg<2")
    await manager.add("selected", no_sync=True)
    path = root / "selected" / "module.yaml"
    path.write_text("name: selected\nversion: '1.0'\nrequirements: [shared-pkg>=1]\n")
    previous = manager
    monkeypatch.setattr(module_metadata_manager, "_modules", {})
    manager = module_manager_factory(root)
    manager._dependencies.ledger = previous._dependencies.ledger
    await manager.add("selected")
    assert installed(site) == {"shared-pkg": "1.0"}
    path.write_text("name: selected\nversion: '1.0'\nrequirements: [shared-pkg>=2]\n")
    previous = manager
    monkeypatch.setattr(module_metadata_manager, "_modules", {})
    manager = module_manager_factory(root)
    manager._dependencies.ledger = previous._dependencies.ledger
    await manager.add("selected")
    assert installed(site) == {"shared-pkg": "2.0"}


async def test_frozen_install_rejects_wheel_changed_after_locking(
    environment, module_manager_factory
):
    root, packages, site = environment
    manager = module_manager_factory(root)
    add_module(manager, packages, "selected", "shared-pkg==1.0")
    await manager.add("selected", no_sync=True)
    artifact = packages / "shared_pkg-1.0-py3-none-any.whl"
    with ZipFile(artifact, "a") as archive:
        archive.writestr("unexpected_file.txt", "changed after locking")
    before = manager._dependencies.ledger.snapshot()
    with pytest.raises(DependencyError, match="hash|Hash"):
        await manager.sync(frozen=True, background=True)
    assert manager._dependencies.ledger.snapshot() == before
    assert installed(site) == {}
