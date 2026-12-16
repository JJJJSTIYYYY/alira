"""Application-wide configuration, logging and version support."""

from alira.shared.application import config
from alira.shared.application.config import (
    ALIRA_HOME,
    ALIRA_HOME_LOGS,
    ALIRA_HOME_PROJECTS,
    ALIRA_HOME_TMP,
    CACHE_CLEAN_INTERVAL,
    COMPUTER_KEEP_ALIVE_MS,
    COMPUTER_POOL_SIZE,
    DEBUG_LEVEL,
    LOG_BUFFER_SIZE,
    MAX_LOG_FILE_SIZE,
    TRACE,
)
from alira.shared.application.version import compare_version, print_logo
from alira.shared.computer import Computer, computer
from alira.shared.logger import (
    AliraLogHandler,
    Logger,
    LogWriter,
    get_uvicorn_log_config,
    logger,
    register_log_level,
    unregister_log_level,
)
from alira.shared.type import ModuleNotLoaded, ModuleNotLoadedError

__all__ = [
    "ALIRA_HOME",
    "ALIRA_HOME_LOGS",
    "ALIRA_HOME_PROJECTS",
    "ALIRA_HOME_TMP",
    "CACHE_CLEAN_INTERVAL",
    "COMPUTER_KEEP_ALIVE_MS",
    "COMPUTER_POOL_SIZE",
    "DEBUG_LEVEL",
    "LOG_BUFFER_SIZE",
    "MAX_LOG_FILE_SIZE",
    "TRACE",
    "AliraLogHandler",
    "Computer",
    "LogWriter",
    "Logger",
    "ModuleNotLoaded",
    "ModuleNotLoadedError",
    "compare_version",
    "computer",
    "config",
    "get_uvicorn_log_config",
    "logger",
    "print_logo",
    "register_log_level",
    "unregister_log_level",
]
