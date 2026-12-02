"""Application settings stay independent from module and Apixis settings."""

import runpy
from pathlib import Path

import pytest
import yaml

from alira.shared.application import config


@pytest.mark.parametrize("custom_base_dir", [False, True])
def test_application_configuration_reads_its_own_namespace(
    monkeypatch, tmp_path, custom_base_dir
):
    base_dir = str(tmp_path / "alira-data") if custom_base_dir else None
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "SERVER": {"base_dir": base_dir},
                "LOG": {"debug_level": "WARN", "trace": False, "log_buffer_size": 32},
                "RUNTIME": {"cache_clean_interval": 41},
                "COMPUTER": {"pool_size": 3, "keep_alive_ms": 250},
                "APIXIS": {"LOG": {"debug_level": "ERROR"}},
                "DATABASE": {"worker_count": 99},
            }
        )
    )
    monkeypatch.chdir(tmp_path)
    settings = runpy.run_path(config.__file__)
    expected = Path.home() / ".alira"
    assert settings["ALIRA_HOME"] == str(expected)
    assert settings["ALIRA_HOME_PROJECTS"] == str(expected / "projects")
    assert settings["ALIRA_HOME_LOGS"] == str(expected / "logs")
    assert settings["ALIRA_HOME_TMP"] == str(expected / "tmp")
    assert settings["DEBUG_LEVEL"] == "WARN"
    assert settings["TRACE"] is False
    assert settings["LOG_BUFFER_SIZE"] == 32
    assert settings["MAX_LOG_FILE_SIZE"] == 5242880
    assert settings["CACHE_CLEAN_INTERVAL"] == 41
    assert settings["COMPUTER_POOL_SIZE"] == 3
    assert settings["COMPUTER_KEEP_ALIVE_MS"] == 250
    assert {
        "BASE_URL",
        "WORKER_COUNT",
        "SQLITE_DATABASE",
        "SQLITE_EMBEDDING_OPTIONS",
        "HOT_CACHE_DEFAULT_EXPIRE_SECONDS",
        "GENERATION_TTL",
        "CONTAINER_TTL",
        "GRAPH_CACHE_TTL",
    }.isdisjoint(settings)


def test_application_defaults_without_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    settings = runpy.run_path(config.__file__)
    assert settings["ALIRA_HOME"] == str((Path.home() / ".alira").resolve())
    assert settings["DEBUG_LEVEL"] == "DEBUG"
    assert settings["TRACE"] is True
    assert settings["CACHE_CLEAN_INTERVAL"] == 300
    assert settings["COMPUTER_POOL_SIZE"] == 4
    assert settings["COMPUTER_KEEP_ALIVE_MS"] == 60000


@pytest.mark.parametrize("base_dir", ["./.alira/", "custom-data", "~/custom-data"])
def test_application_home_ignores_directory_overrides(monkeypatch, tmp_path, base_dir):
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump({"SERVER": {"base_dir": base_dir}})
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ALIRA_HOME", str(tmp_path / "ignored-home"))
    settings = runpy.run_path(config.__file__)
    assert settings["ALIRA_HOME"] == str(Path.home() / ".alira")
