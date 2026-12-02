"""Fixed application directories and settings from the working directory's config.yaml."""

from pathlib import Path

from alira.utils.config import YamlConfig

_config = YamlConfig("config.yaml")

ALIRA_HOME = str(Path.home() / ".alira")
ALIRA_HOME_PROJECTS = str(Path(ALIRA_HOME) / "projects")
ALIRA_HOME_LOGS = str(Path(ALIRA_HOME) / "logs")
ALIRA_HOME_TMP = str(Path(ALIRA_HOME) / "tmp")

DEBUG_LEVEL = _config.get("LOG.debug_level", "DEBUG")
TRACE = _config.get("LOG.trace", True)
MAX_LOG_FILE_SIZE = _config.get("LOG.max_log_file_size", 5242880)
LOG_BUFFER_SIZE = _config.get("LOG.log_buffer_size", 1024)

CACHE_CLEAN_INTERVAL = _config.get("RUNTIME.cache_clean_interval", 300)

COMPUTER_POOL_SIZE = _config.get("COMPUTER.pool_size", 4)
COMPUTER_KEEP_ALIVE_MS = _config.get("COMPUTER.keep_alive_ms", 60000)
