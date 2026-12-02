"""Real CLI deployment ownership survives independent Python processes."""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
from zipfile import ZipFile

import pytest

from alira.kernel.module.dependencies import run_uv
from tests.kernel.module.dependencies.test_uv import environment as environment  # noqa: PLC0414 - export the shared pytest fixture
from tests.kernel.module.dependencies.test_uv import installed, wheel


@pytest.fixture
def deployment_cli(environment):
    root, wheelhouse, site = environment
    modules = root / "cli_modules"
    demo = modules / "demo"
    demo.mkdir(parents=True)
    (modules / "__init__.py").touch()
    (demo / "__init__.py").touch()
    (demo / "src").mkdir()
    (demo / "src/__init__.py").touch()
    (demo / "requirements.txt").write_text(
        f"--no-index\n--find-links {wheelhouse}\nleft-pkg==1.0\n"
    )
    (demo / "main.py").write_text(
        "from pathlib import Path\n"
        "from alira.kernel.module import BaseModule\n"
        "class Demo(BaseModule):\n"
        "    async def startup(self):\n"
        "        import left_pkg, shared_pkg\n"
        f"        assert Path(left_pkg.__file__).is_relative_to(Path({str(site)!r}))\n"
        f"        Path({str(root / 'ready')!r}).write_text('ready')\n"
        "    async def shutdown(self):\n"
        f"        Path({str(root / 'stopped')!r}).write_text('stopped')\n"
        "module = Demo('demo', '1.0')\n"
    )
    (root / "config.yaml").write_text(
        json.dumps(
            {
                "SERVER": {"base_dir": str(root / "data")},
            }
        )
    )
    script = root / "run_cli.py"
    script.write_text(
        "from importlib.metadata import distributions\n"
        "from pathlib import Path\n"
        "import sys\n"
        "from packaging.utils import canonicalize_name\n"
        f"sys.path.insert(0, {str(site)!r})\n"
        f"sys.path.insert(0, {str(root)!r})\n"
        "from alira.kernel.module import module_manager\n"
        "from alira.kernel.module.dependencies.ledger import DependencyLedger\n"
        f"module_manager.modules_dir = Path({str(modules)!r})\n"
        "module_manager.package = 'cli_modules'\n"
        f"module_manager._dependencies.ledger = DependencyLedger(Path({str(root / 'state')!r}))\n"
        "module_manager._dependencies.installed = lambda: {\n"
        "    canonicalize_name(dist.metadata['Name']): dist.version\n"
        f"    for dist in distributions(path=[{str(site)!r}])\n"
        "}\n"
        "from alira import main\n"
        "if __name__ == '__main__':\n"
        "    main.main(sys.argv[1:])\n"
    )
    return root, site, script


def run_cli(root, script, *arguments, env=None, input_text=None):
    return subprocess.run(
        [sys.executable, str(script), *arguments],
        cwd=root,
        env=env,
        input=input_text,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )


async def test_cli_deployment_and_removal_survive_process_restarts(deployment_cli):
    root, site, script = deployment_cli
    expected = {"left-pkg": "1.0", "shared-pkg": "2.0"}
    added = run_cli(root, script, "add", "demo")
    assert added.returncode == 0, added.stdout + added.stderr
    assert installed(site) == expected
    ledger = root / "state/modules.json"
    deployed = json.loads(ledger.read_text())
    assert "packages" not in deployed["modules"]["demo"]
    lock = json.loads((root / "state/modules.lock.json").read_text())
    assert {
        name: item["version"] for name, item in lock["packages"].items()
    } == expected
    original_ledger = ledger.read_bytes()
    assert not (root / "ready").exists()

    # An already deployed module must start without an installer executable.
    runtime_environment = os.environ | {"PATH": str(root / "no-executables")}
    process = subprocess.Popen(  # noqa: ASYNC220 - exercise an independent CLI runtime process
        [sys.executable, str(script), "run", "demo"],
        cwd=root,
        env=runtime_environment,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        async with asyncio.timeout(5):
            while not (root / "ready").exists():
                if process.poll() is not None:
                    out, err = process.communicate()
                    pytest.fail(f"Module exited before startup: {out}\n{err}")
                await asyncio.sleep(0.01)
        process.send_signal(signal.SIGTERM)
        out, err = await asyncio.to_thread(process.communicate, timeout=5)
        assert process.returncode == 0, out + err
        assert (root / "stopped").read_text() == "stopped"
    finally:
        if process.poll() is None:
            process.kill()
            await asyncio.to_thread(process.communicate, timeout=5)
    assert installed(site) == expected
    assert ledger.read_bytes() == original_ledger

    removed = run_cli(root, script, "remove", "demo")
    assert removed.returncode == 0, removed.stdout + removed.stderr
    assert installed(site) == {}
    assert json.loads(ledger.read_text())["modules"] == {}


def test_cli_reports_excessive_requirements_nesting_without_a_traceback(deployment_cli):
    root, site, script = deployment_cli
    module = root / "cli_modules/demo"
    (module / "requirements.txt").write_text("-r 0.txt\n")
    for index in range(101):
        (module / f"{index}.txt").write_text(
            f"-r {index + 1}.txt\n" if index < 100 else "left-pkg==1.0\n"
        )

    result = run_cli(root, script, "add", "demo")
    assert result.returncode == 1
    assert "Requirements include nesting exceeds 100 levels" in result.stderr
    assert str(module / "100.txt") in result.stderr
    assert "Flatten nested" in result.stderr
    assert "Traceback" not in result.stderr
    assert "RecursionError" not in result.stderr
    assert not (root / "state/modules.json").exists()
    assert not (root / "state/modules.lock.json").exists()
    assert installed(site) == {}


async def test_cli_repairs_missing_locked_packages_without_changing_records(
    deployment_cli,
):
    root, site, script = deployment_cli
    added = run_cli(root, script, "add", "demo")
    assert added.returncode == 0, added.stdout + added.stderr
    ledger = root / "state/modules.json"
    original_ledger = ledger.read_bytes()
    await run_uv("uninstall", "shared-pkg", cwd=root)
    assert installed(site) == {"left-pkg": "1.0"}
    repaired = run_cli(root, script, "sync", "--locked")
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    assert ledger.read_bytes() == original_ledger


async def test_sync_and_list_use_only_registered_modules(
    deployment_cli,
):
    root, site, script = deployment_cli
    modules = root / "cli_modules"
    pending = modules / "pending"
    pending.mkdir()
    (pending / "main.py").write_text("# Pending declaration\n")
    (pending / "requirements.txt").write_text(
        f"--no-index\n--find-links {root / 'wheels'}\nleaf-pkg==1.0\n"
    )
    no_installer = os.environ | {"PATH": str(root / "no-executables")}
    listed = run_cli(root, script, "list", env=no_installer)
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.splitlines() == ["NAME  VERSION"]
    synced = run_cli(root, script, "sync")
    assert synced.returncode == 0, synced.stderr
    assert installed(site) == {}
    assert json.loads((root / "state/modules.json").read_text())["modules"] == {}
    added = run_cli(root, script, "add", "demo", "pending")
    assert added.returncode == 0, added.stderr
    assert installed(site) == {
        "left-pkg": "1.0",
        "shared-pkg": "2.0",
        "leaf-pkg": "1.0",
    }
    listed = run_cli(root, script, "list", env=no_installer)
    assert listed.returncode == 0, listed.stderr
    assert listed.stdout.splitlines() == [
        "NAME     VERSION",
        "demo     1.0",
        "pending  0.0.0",
    ]
    assert not (root / "ready").exists()


async def test_install_adds_dependencies_and_remove_preserves_sources(deployment_cli):
    root, site, script = deployment_cli
    directory = root / "cli_modules/demo"
    archive = root / "demo.zip"
    with ZipFile(archive, "w") as package:
        for path in directory.rglob("*"):
            if path.is_file():
                package.write(path, "demo/" + path.relative_to(directory).as_posix())
    shutil.rmtree(directory)
    installed_module = run_cli(root, script, "install", str(archive))
    assert installed_module.returncode == 0, installed_module.stderr
    directory = root / "state/sources/demo"
    assert (directory / "main.py").is_file()
    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    removed = run_cli(root, script, "remove", "demo")
    assert removed.returncode == 0, removed.stderr
    assert directory.exists()
    assert installed(site) == {}
    synced = run_cli(root, script, "sync")
    assert synced.returncode == 0, synced.stderr
    assert installed(site) == {}


async def test_management_preserves_kernel_project_files_and_host_environment(
    deployment_cli,
):
    from importlib.metadata import distributions
    from pathlib import Path

    root, site, script = deployment_cli
    project_files = {
        "pyproject.toml": '[project]\nname="boundary-test"\nversion="1.0"\ndependencies=[]\n',
        "uv.lock": "project lock must remain unchanged\n",
    }
    for name, content in project_files.items():
        (root / name).write_text(content)
    kernel = Path(__file__).resolve().parents[3] / "src/alira/kernel"
    source_before = {path: path.read_bytes() for path in kernel.rglob("*.py")}
    assert source_before
    host_before = {dist.metadata["Name"]: dist.version for dist in distributions()}
    for command in [("add", "demo"), ("remove", "demo"), ("sync",)]:
        result = run_cli(root, script, *command)
        assert result.returncode == 0, result.stderr
    assert installed(site) == {}
    assert {name: (root / name).read_text() for name in project_files} == project_files
    assert {path: path.read_bytes() for path in kernel.rglob("*.py")} == source_before
    assert {
        dist.metadata["Name"]: dist.version for dist in distributions()
    } == host_before


@pytest.mark.parametrize("with_module", [False, True])
async def test_sync_preserves_project_dev_closure_and_prunes_unrelated_packages(
    deployment_cli, with_module
):
    root, site, script = deployment_cli
    wheelhouse = root / "wheels"
    wheel(
        wheelhouse,
        "dev-pkg",
        "1.0",
        ["extra-pkg[feature]", "shared-pkg>=1,<3", 'right-pkg; extra == "unused"'],
        ["unused"],
    )
    project = root / "pyproject.toml"
    project.write_text(
        "[dependency-groups]\n"
        'dev = [{include-group = "testing"}, "missing-pkg; python_version < \'2\'"]\n'
        'testing = ["Dev_Pkg>=1"]\n'
    )
    before = project.read_bytes()
    await run_uv(
        "install",
        "--no-index",
        "--find-links",
        str(wheelhouse),
        "dev-pkg",
        "right-pkg",
        cwd=root,
    )
    if with_module:
        added = run_cli(root, script, "add", "demo", "--no-sync")
        assert added.returncode == 0, added.stderr
    expected = {
        "dev-pkg": "1.0",
        "extra-pkg": "1.0",
        "leaf-pkg": "1.0",
        "shared-pkg": "1.0",
    }
    if with_module:
        expected["left-pkg"] = "1.0"
        expected["shared-pkg"] = "2.0"
    for _ in range(2):
        synced = run_cli(root, script, "sync")
        assert synced.returncode == 0, synced.stderr
        assert installed(site) == expected
        assert project.read_bytes() == before


@pytest.mark.parametrize(
    "command", [("remove", "demo", "--purge"), ("uninstall", "demo")]
)
@pytest.mark.parametrize("input_text", ["y\n", "n\n", ""])
async def test_cli_purge_without_trash_requires_explicit_confirmation(
    deployment_cli, command, input_text
):
    root, site, script = deployment_cli
    added = run_cli(root, script, "add", "demo")
    assert added.returncode == 0, added.stderr
    before = installed(site)
    state = root / "state"
    records = {path.name: path.read_bytes() for path in state.glob("*.json")}
    script.write_text(
        script.read_text().replace(
            "from alira import main\n",
            "import send2trash\n"
            "def unavailable(path):\n"
            "    raise OSError('trash unavailable')\n"
            "send2trash.send2trash = unavailable\n"
            "from alira import main\n",
        )
    )
    result = run_cli(root, script, *command, input_text=input_text)
    assert "[y/N]" in result.stdout
    source = root / "cli_modules/demo"
    if input_text == "y\n":
        assert result.returncode == 0, result.stderr
        assert not source.exists()
        assert installed(site) == {}
    else:
        assert result.returncode != 0
        assert "Module removal cancelled" in result.stderr
        assert "Traceback" not in result.stderr
        assert (source / "main.py").is_file()
        assert installed(site) == before
        assert {
            path.name: path.read_bytes() for path in state.glob("*.json")
        } == records


async def test_lock_check_is_offline_read_only_and_sync_installs_it(deployment_cli):
    root, site, script = deployment_cli
    resolved = run_cli(root, script, "add", "demo", "--no-sync")
    assert resolved.returncode == 0, resolved.stderr
    assert installed(site) == {}
    state = root / "state"
    before = {path.name: path.read_bytes() for path in state.glob("*.json")}
    checked = run_cli(
        root,
        script,
        "lock",
        "--check",
        env=os.environ | {"PATH": str(root / "no-executables")},
    )
    assert checked.returncode == 0, checked.stderr
    assert {path.name: path.read_bytes() for path in state.glob("*.json")} == before
    synced = run_cli(root, script, "sync", "--locked")
    assert synced.returncode == 0, synced.stderr
    assert installed(site) == {"left-pkg": "1.0", "shared-pkg": "2.0"}
    assert {path.name: path.read_bytes() for path in state.glob("*.json")} == before
