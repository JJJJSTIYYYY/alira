"""Public package exports work without import cycles or eager business imports."""

import ast
import subprocess
import sys
from importlib.util import resolve_name
from pathlib import Path

import pytest


@pytest.mark.parametrize("first_import", [
    "alira.utils.config", "alira.utils.yaml", "alira.shared.application.config",
    "alira.shared.logger", "alira.shared.type", "alira.shared.computer", "alira.kernel.module",
    "alira.kernel.comlink", "alira.kernel.comlink.bus", "alira.kernel.comlink.event",
    "alira.kernel.module.discovery.catalog", "alira.kernel.module.discovery.resolution",
    "alira.kernel.module.metadata",
    "alira.kernel.module.runtime.lifecycle", "alira.kernel.module.runtime.packages",
    "alira.kernel.module.dependencies.environment",
    "alira.kernel.module.sources.archive", "alira.kernel.module.sources.package",
    "alira.kernel.module.sources.scaffold", "alira.kernel.module.dependencies.deployment",
    "alira.cli", "alira.cli.commands.init",
])
def test_public_exports_are_complete_and_independent_of_import_order(first_import):
    script = f'''
from importlib import import_module
import sys

import_module({first_import!r})
if {first_import!r}.startswith("alira.utils"):
    assert not any(name.startswith(("alira.shared", "alira.kernel", "alira.modules")) for name in sys.modules)
utils = import_module("alira.utils")
shared = import_module("alira.shared")
kernel = import_module("alira.kernel")
lifespan = import_module("alira.kernel.lifespan")
comlink = import_module("alira.kernel.comlink")
modules = import_module("alira.kernel.module")
dependencies = import_module("alira.kernel.module.dependencies")
for name in ("run_uv", "resolve_requirements"):
    assert name not in dependencies.__all__
    assert not hasattr(dependencies, name)
cli = import_module("alira.cli")
commands = import_module("alira.cli.commands")
assert not any(name in sys.modules for name in ("pydantic", "my_llm", "fastapi", "uvicorn"))
assert not any(name.startswith("alira.modules.") for name in sys.modules)
assert kernel.auto_init._services == []
for package in (utils, shared, kernel, lifespan, comlink, modules, dependencies, cli, commands):
    assert len(package.__all__) == len(set(package.__all__))
    for name in package.__all__:
        assert getattr(package, name) is not None
assert shared.logger is import_module("alira.shared.logger").logger
assert shared.Logger is import_module("alira.shared.logger").Logger
assert shared.get_uvicorn_log_config is import_module("alira.shared.logger").get_uvicorn_log_config
assert shared.ModuleNotLoaded is import_module("alira.shared.type").ModuleNotLoaded
assert shared.ModuleNotLoadedError is import_module("alira.shared.type").ModuleNotLoadedError
assert shared.Computer is import_module("alira.shared.computer").Computer
assert shared.computer is import_module("alira.shared.computer").computer
assert shared.Computer() is shared.computer
assert utils.YamlConfig is import_module("alira.utils.config").YamlConfig
assert utils.UniqueKeySafeLoader is import_module("alira.utils.yaml").UniqueKeySafeLoader
assert shared.config is import_module("alira.shared.application.config")
for name in ("ALIRA_HOME", "ALIRA_HOME_PROJECTS", "ALIRA_HOME_LOGS", "ALIRA_HOME_TMP"):
    assert getattr(shared, name) == getattr(shared.config, name)
for name in ("COMPUTER_POOL_SIZE", "COMPUTER_KEEP_ALIVE_MS"):
    assert getattr(shared, name) == getattr(shared.config, name)
assert kernel.module_manager is import_module("alira.kernel.module").module_manager
assert kernel.module_metadata_manager is modules.module_metadata_manager
assert modules.ModuleMetadataManager() is modules.module_metadata_manager
assert "lifespan" not in kernel.__all__
assert not hasattr(kernel, "BaseHost")
assert not hasattr(comlink, "BaseHost")
assert not hasattr(comlink, "as_event_handler")
assert kernel.bus is comlink.bus
assert kernel.ComlinkBus is comlink.ComlinkBus
for name in ("handles", "subscriber", "handle", "unhandle", "aunhandle", "aunsubscribe"):
    assert callable(getattr(comlink.bus, name))
assert comlink.get_result is import_module("alira.kernel.comlink.event").get_result
for name in ("Request", "Response", "Notification", "EventDTO", "ReqRespDTO", "NotificationDTO", "check_event", "get_request", "set_request", "set_result"):
    assert getattr(comlink, name) is getattr(import_module("alira.kernel.comlink.event"), name)
assert not hasattr(comlink, "get_event_result")
assert not hasattr(kernel, "ApixisCore")
assert not hasattr(comlink, "ApixisCore")
assert not kernel.bus.get_event_runtime_status().initialized
import asyncio
asyncio.run(kernel.bus.stop())
assert not kernel.bus.get_event_runtime_status().initialized
upstream = import_module("apixis")
namespace = {{}}
exec("from alira.kernel.comlink import *", namespace)
assert namespace.keys() == set(comlink.__all__) | {{"__builtins__"}}
for name in upstream.__all__:
    assert namespace[name] is getattr(upstream, name)
assert namespace["bus"] is kernel.bus
assert kernel.DependencyError is modules.DependencyError is dependencies.DependencyError
assert kernel.ModuleUnloadPlan is modules.ModuleUnloadPlan
assert kernel.RuntimePackageInfo is modules.RuntimePackageInfo
assert kernel.UnloadedModule is modules.UnloadedModule
assert issubclass(modules.UnloadedModule, modules.ModuleMetadata)
assert kernel.ModuleStatus is modules.ModuleStatus is import_module("alira.kernel.module.base_module").ModuleStatus
'''
    subprocess.run([sys.executable, "-c", script], check=True, capture_output=True, text=True)


def test_module_decorators_are_importable_before_kernel_startup(tmp_path):
    (tmp_path / "module.yaml").write_text("name: standalone\nversion: '1'\n")
    (tmp_path / "listener.py").write_text("""
from alira.kernel.comlink import bus, method_comlink

@bus.subscriber
class Listener:
    @bus.handles("ready", module="standalone")
    async def receive(self, event): pass

@bus.subscriber(init=True)
class Automatic:
    @bus.handles("ready", module="standalone")
    async def receive(self, event): pass

@method_comlink("both")
async def process(): pass
""")
    # A fresh interpreter has no event core from the application's test fixtures.
    script = """
from listener import Automatic, Listener, process
from alira.kernel import module_manager
from apixis import get_core

Listener()
assert not module_manager.modules
try:
    get_core()
except RuntimeError:
    pass
else:
    raise AssertionError("Declarative import created an event core")
"""
    subprocess.run([sys.executable, "-c", script], cwd=tmp_path, check=True)


@pytest.mark.parametrize(("layer", "forbidden"), [
    ("utils", ("alira.shared", "alira.kernel", "alira.modules")),
    ("shared", ("alira.kernel", "alira.modules")),
    ("kernel", ("alira.modules",)),
    ("kernel/module/metadata.py", (
        "alira.kernel.comlink", "alira.kernel.module.base_module",
        "alira.kernel.module.module_manager", "alira.kernel.module.runtime",
        "alira.kernel.module.discovery", "alira.modules",
    )),
])
def test_public_layers_only_import_lower_layers(layer, forbidden):
    root = Path(__file__).resolve().parents[1] / "src/alira" / layer
    for path in ([root] if root.is_file() else root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            else:
                continue
            for name in names:
                assert not any(name == prefix or name.startswith(prefix + ".") for prefix in forbidden), (
                    path, node.lineno, name,
                )


@pytest.mark.parametrize(("layer", "forbidden_layers"), [
    ("utils", ("services", "runtime", "manager", "database_host")),
    ("shared", ("services", "runtime", "manager", "database_host")),
    ("schema", ("helper", "services", "runtime", "manager", "database_host")),
    ("helper", ("services", "runtime", "manager", "database_host")),
    ("services", ("runtime", "manager", "database_host")),
])
def test_database_internal_layers_only_import_lower_layers(layer, forbidden_layers):
    source = Path(__file__).resolve().parents[1] / "src"
    prefix = "alira.modules.database.src."
    forbidden = tuple(prefix + name for name in forbidden_layers)
    root = source / "alira/modules/database/src" / layer
    assert root.is_dir()
    for path in root.rglob("*.py"):
        module = ".".join(path.relative_to(source).with_suffix("").parts)
        package = module.rsplit(".", 1)[0]
        for node in ast.walk(ast.parse(path.read_text())):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported = "." * node.level + (node.module or "")
                imported = resolve_name(imported, package) if node.level else imported
                names = [imported, *(f"{imported}.{alias.name}" for alias in node.names)]
            elif isinstance(node, ast.Call) and node.args:
                function = node.func
                name = function.id if isinstance(function, ast.Name) else (
                    function.attr if isinstance(function, ast.Attribute) else None
                )
                argument = node.args[0]
                if name in {"import_module", "__import__"} and isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                    imported = argument.value
                    if imported.startswith("."):
                        dynamic_package = node.args[1].value if (
                            len(node.args) > 1 and isinstance(node.args[1], ast.Constant)
                        ) else package
                        imported = resolve_name(imported, dynamic_package)
                    names = [imported]
            for name in names:
                assert not any(name == item or name.startswith(item + ".") for item in forbidden), (
                    path, node.lineno, name,
                )


def test_pure_test_suites_do_not_import_business_implementations_from_fixtures():
    root = Path(__file__).resolve().parents[1]
    script = f'''
import importlib.abc
import os
import sys

class BusinessImportsForbidden(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "alira.modules" or fullname.startswith("alira.modules."):
            raise AssertionError(f"Pure test fixtures imported business code: {{fullname}}")
        if fullname.split(".", 1)[0] in {{"my_llm", "pydantic", "fastapi", "uvicorn", "sqlalchemy", "fastmcp"}}:
            raise AssertionError(f"Pure test fixtures imported an optional dependency: {{fullname}}")

os.environ["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
sys.meta_path.insert(0, BusinessImportsForbidden())
import pytest
raise SystemExit(pytest.main([
    "-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider", "-q",
    {str(root / "tests/shared/application/test_version.py")!r},
    {str(root / "tests/utils/test_config.py")!r},
    {str(root / "tests/kernel/lifespan/test_auto_init.py")!r},
]))
'''
    result = subprocess.run(
        [sys.executable, "-c", script], cwd=root, capture_output=True, text=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
