"""Create source skeletons for new Alira modules without importing them."""

import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.discovery.catalog import module_directory

_MAIN_TEMPLATE = '''"""Module lifecycle and startup arguments."""

from alira.kernel.module import BaseModule, ModuleStatus


class Module(BaseModule):
    async def startup(self, *args: str, **kwargs: str | bool) -> str | None:
        """Acquire resources and handle positional and keyword startup arguments.

        CLI values remain strings; options without values are True. Convert values
        and dispatch commands here. Return optional text for output after startup
        plans. Dependents wait until this hook returns. Start background services
        in owned tasks and release them in shutdown, including after partial startup.
        """
        return None

    async def shutdown(self) -> None:
        """Release resources, including those acquired during partial startup."""

    async def health(self) -> ModuleStatus:
        """Inspect owned resources and report the module's current health here."""
        return await super().health()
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
        base implementation until customized. Async startup receives positional and
        keyword CLI arguments directly and returns no text until customized.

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
