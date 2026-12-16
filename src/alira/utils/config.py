"""Read an independently owned YAML configuration file."""

from collections.abc import Mapping
from pathlib import Path

import yaml


class YamlConfig:
    def __init__(self, path: str | Path, *, defaults: str | Path | None = None):
        """Read YAML with optional per-key defaults from another file.

        Args:
            path: Primary configuration file.
            defaults: Lower-priority file used for missing or null primary values.
                Both files are read once. Missing files are empty configurations.

        Raises:
            ValueError: A file contains a non-mapping YAML document.
            yaml.YAMLError: YAML syntax is invalid.
            OSError: An existing file cannot be read.
        """
        self._defaults = YamlConfig(defaults) if defaults is not None else None
        path = Path(path)
        if path.exists():
            with path.open(encoding="utf-8") as file:
                data = yaml.safe_load(file)
        else:
            data = None
        if data is not None and not isinstance(data, dict):
            raise ValueError(f"Configuration must be a YAML mapping: {path}")
        self._data = data if data is not None else {}

    def get(self, path: str, default=None):
        """Return the primary value, file default, or caller default, in that order.

        Missing and null values fall through; false, zero, empty strings and empty
        containers remain explicit values. Mapping values are returned intact.
        """
        value = self._data
        for key in path.split("."):
            if not isinstance(value, Mapping) or key not in value:
                value = None
                break
            value = value[key]
        if value is not None:
            return value
        return self._defaults.get(path, default) if self._defaults is not None else default
