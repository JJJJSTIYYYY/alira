"""Install test tooling and built-in module requirements into this interpreter."""

import subprocess
import sys
from pathlib import Path

from alira.kernel.module.discovery.catalog import ModuleCatalog

if __name__ == "__main__":
    catalog = ModuleCatalog(Path(__file__).resolve().parents[1] / "src/alira/modules")
    modules = catalog.select(
        ["agent", "app", "corn", "database", "tool", "web"], use_cache=False,
    )
    requirements = {item for spec in modules.values() for item in spec.requirements}
    subprocess.run(
        ["uv", "pip", "install", "--python", sys.executable, "setuptools>=77.0.3", *sorted(requirements)],
        check=True,
    )
