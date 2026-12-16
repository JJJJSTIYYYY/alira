"""YAML lookup preserves explicit values and rejects malformed documents."""

import pytest
import yaml

from alira.utils.config import YamlConfig


def test_config_preserves_values_and_defaults_for_missing_or_null(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(yaml.safe_dump({
        "nested": {"false": False, "zero": 0, "empty": "", "null": None},
    }))
    config = YamlConfig(path)
    assert config.get("nested.false", True) is False
    assert config.get("nested.zero", 42) == 0
    assert config.get("nested.empty", "default") == ""
    assert config.get("nested.null", "default") == "default"
    assert config.get("missing.key", "default") == "default"
    assert config.get("nested.zero.key", "default") == "default"


@pytest.mark.parametrize("content", [None, "", "null\n"])
def test_missing_or_empty_configuration_uses_defaults(tmp_path, content):
    path = tmp_path / "config.yaml"
    if content is not None:
        path.write_text(content)
    assert YamlConfig(path).get("missing", 42) == 42


@pytest.mark.parametrize("content", ["[]", "42", "false", "plain text"])
def test_configuration_requires_a_mapping(tmp_path, content):
    path = tmp_path / "config.yaml"
    path.write_text(content)
    with pytest.raises(ValueError, match="YAML mapping"):
        YamlConfig(path)


def test_invalid_yaml_is_reported(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text("invalid: [")
    with pytest.raises(yaml.YAMLError):
        YamlConfig(path)


def test_file_defaults_preserve_nested_and_explicit_values(tmp_path):
    defaults = tmp_path / "defaults.yaml"
    local = tmp_path / "local.yaml"
    defaults.write_text(yaml.safe_dump({"group": {
        "inherited": 17, "override": 18, "null": 19, "false": True,
        "zero": 20, "empty": "value", "mapping": {"a": 1},
    }}))
    local.write_text(yaml.safe_dump({"group": {
        "override": 21, "null": None, "false": False,
        "zero": 0, "empty": "", "mapping": {},
    }}))
    settings = YamlConfig(local, defaults=defaults)
    assert settings.get("group.inherited") == 17
    assert settings.get("group.override") == 21
    assert settings.get("group.null") == 19
    assert settings.get("group.false") is False
    assert settings.get("group.zero") == 0
    assert settings.get("group.empty") == ""
    assert settings.get("group.mapping") == {}
    assert settings.get("group.missing", 42) == 42


def test_missing_default_file_uses_caller_default(tmp_path):
    settings = YamlConfig(tmp_path / "local.yaml", defaults=tmp_path / "global.yaml")
    assert settings.get("missing", 42) == 42
