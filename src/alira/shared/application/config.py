"""Fixed directories and project settings over user-wide configuration defaults."""

import hashlib
import os
from pathlib import Path

from alira.utils.config import YamlConfig

ALIRA_HOME = str(Path.home() / ".alira")
ALIRA_HOME_PROJECTS = str(Path(ALIRA_HOME) / "projects")
ALIRA_HOME_LOGS = str(Path(ALIRA_HOME) / "logs")
ALIRA_HOME_TMP = str(Path(ALIRA_HOME) / "tmp")


def deployment_directory() -> Path:
    """Return the canonical directory of this installed Alira package.

    Source/editable installs use their source alira directory; wheel installs use
    the installed alira directory. Neither cwd nor module locations select it.
    """
    return Path(__file__).resolve().parents[2]


def deployment_state_directory() -> Path:
    """Return this deployment's state namespace without reading or writing state.

    The canonical package directory identifies the deployment. Module discovery
    paths, registered external repositories and cwd do not change its identity.
    """
    identity = hashlib.sha256(os.fsencode(deployment_directory())).hexdigest()[:16]
    return Path(ALIRA_HOME_PROJECTS) / identity


_config = YamlConfig(
    deployment_state_directory() / "config.yaml",
    defaults=Path(ALIRA_HOME) / "config.yaml",
)

DEBUG_LEVEL = _config.get("LOG.debug_level", "DEBUG")
TRACE = _config.get("LOG.trace", True)
MAX_LOG_FILE_SIZE = _config.get("LOG.max_log_file_size", 5242880)
LOG_BUFFER_SIZE = _config.get("LOG.log_buffer_size", 1024)

CACHE_CLEAN_INTERVAL = _config.get("RUNTIME.cache_clean_interval", 300)

COMPUTER_POOL_SIZE = _config.get("COMPUTER.pool_size", 4)
COMPUTER_KEEP_ALIVE_MS = _config.get("COMPUTER.keep_alive_ms", 60000)
