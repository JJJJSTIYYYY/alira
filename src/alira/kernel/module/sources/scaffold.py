"""Create source skeletons for new Alira modules without importing them."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.discovery.catalog import module_directory

_MAIN_TEMPLATE = '''"""Module lifecycle hooks and startup argument entry."""

from alira.kernel.module import BaseModule, ModuleStatus


class Module(BaseModule):
    async def startup(self) -> None:
        """Import business code and acquire module resources here."""

    async def shutdown(self) -> None:
        """Release resources, including those acquired during partial startup."""

    async def health(self) -> ModuleStatus:
        """Inspect owned resources and report the module's current health here."""
        return await super().health()


async def module_entry(
    module: Module, *args: str, **kwargs: str | bool
) -> str | None:
    """Handle startup arguments after this module's startup succeeds.

    Args:
        module: The initialized instance supplied by the kernel.
        *args: Positional CLI values, e.g. 'describe' in
            alira run 'demo describe --label "hello world"'.
        **kwargs: Named CLI values, e.g. label="hello world". Values are strings;
            options without values are True. Hyphens in names become underscores.
            Convert values and dispatch commands according to the module's contract.

    Returns:
        Text to print after all modules finish starting and load plans are printed,
        or None for no output. Dependents wait until this function returns.

    Raises:
        Exception: The kernel logs entry failures and calls shutdown; dependent
            modules are skipped, while independent branches continue starting.
    """
    return None
'''

_MANIFEST_TEMPLATE = '''name: "{name}"
version: "0.1.0"
description: ""
alias: []
required_modules: []
required_kernel: ">=3.0.0"
requirements: []
author: ""
email: ""
repository: ""
issue: ""
'''


def initialize_module(modules_dir: Path, name: str) -> Path:
    """Create an independent Git repository beneath modules_dir.

    Args:
        modules_dir: Destination containing module source packages, created if absent.
        name: Python module identifier accepted by module_directory.

    Returns:
        The new module directory with main.py, README.md, module.yaml,
        src/shared/events.py and an empty src/shared/model package, with package
        markers throughout. The shared package re-exports event definitions.
        Includes .gitignore and an initialized Git repository without commits.
        Lifecycle hooks are editable no-ops; the health hook delegates to the
        base implementation until customized. The asynchronous module_entry receives
        the instance, positional and keyword CLI arguments after startup and returns
        no text until customized.

    Raises:
        DependencyError: The name is invalid, the destination is a symlink or escapes
            modules_dir, any entry occupies the destination, or Git init fails.
        OSError: Writing the scaffold or launching Git failed.

    Notes:
        Files are prepared in temporary storage beneath modules_dir and published
        by directory rename. A write failure removes staging without publishing a
        partial module. No module imports, registrations or dependency changes occur.
    """
    destination = module_directory(modules_dir, name)
    if destination.exists():
        raise DependencyError(
            f"Module '{name}' already exists; existing sources are preserved"
        )
    modules_dir.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".alira-init-", dir=modules_dir) as temporary:
        staged = Path(temporary) / name
        (staged / "src/shared/model").mkdir(parents=True)
        files = {
            "__init__.py": "",
            "main.py": _MAIN_TEMPLATE,
            "module.yaml": _MANIFEST_TEMPLATE.format(name=name),
            "README.md": f"Hello from {name}!",
            "src/__init__.py": "",
            "src/shared/__init__.py": "from .events import *\n",
            "src/shared/events.py": '"""Public event names and payload types for this module."""\n',
            "src/shared/model/__init__.py": "",
            ".gitignore": "__pycache__/\n*.py[cod]\n.venv/\n",
        }
        for relative, content in files.items():
            (staged / relative).write_text(content, encoding="utf-8")
        result = subprocess.run(
            ["git", "init", "--quiet", str(staged)],
            check=False,
            capture_output=True,
            text=True,
            env={
                key: value
                for key, value in os.environ.items()
                if key
                not in {
                    "GIT_DIR",
                    "GIT_WORK_TREE",
                    "GIT_COMMON_DIR",
                    "GIT_INDEX_FILE",
                    "GIT_OBJECT_DIRECTORY",
                    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
                }
            },
        )
        if result.returncode:
            raise DependencyError(
                f"Cannot initialize module repository: {result.stderr.strip()}"
            )
        staged.rename(destination)
    return destination
