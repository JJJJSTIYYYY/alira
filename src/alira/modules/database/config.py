"""Storage and cache settings from this module's config.yaml."""

import os
from pathlib import Path

from alira.shared.application.config import ALIRA_HOME, deployment_state_directory
from alira.utils.config import YamlConfig

_config = YamlConfig(Path(__file__).with_suffix(".yaml"))

SQLITE_DATABASE = _config.get(
    "sqlite.database", os.path.join(ALIRA_HOME, "sqlite", "alira.sqlite3")
)
SQLITE_EMBEDDING_MODEL = _config.get("sqlite.embedding_model", "")
SQLITE_EMBEDDING_ENABLE = _config.get("sqlite.embedding_enable", False)
SQLITE_EMBEDDING_OPTIONS = _config.get("sqlite.embedding_options", {})
VECTOR_DIMENSION = _config.get("sqlite.vector_dimension", 640)
WORKER_COUNT = _config.get("worker_count", 4)
CACHE_MAX_SIZE = _config.get("cache.max_size", 1024)

JWT_ACTIVE_KEY_ID = _config.get("auth.active_key.id", "primary")
JWT_ACTIVE_SECRET = os.environ.get(
    "ALIRA_JWT_ACTIVE_SECRET", _config.get("auth.active_key.secret", "")
)
JWT_PREVIOUS_KEY_ID = _config.get("auth.previous_key.id", "")
JWT_PREVIOUS_SECRET = os.environ.get(
    "ALIRA_JWT_PREVIOUS_SECRET", _config.get("auth.previous_key.secret", "")
)
JWT_KEY_FILE = deployment_state_directory() / "database" / "token_keys.json"
JWT_TOKEN_TTL_SECONDS = _config.get("auth.token_ttl_seconds", 3600)
JWT_ISSUER = _config.get("auth.issuer", "alira.database")
JWT_AUDIENCE = _config.get("auth.audience", "alira")

HOT_CACHE_DEFAULT_EXPIRE_SECONDS = _config.get(
    "cache.hot_cache_default_expire_seconds", 600
)
STATIC_CACHE_DEFAULT_EXPIRE_SECONDS = _config.get(
    "cache.static_cache_default_expire_seconds", 604800
)
