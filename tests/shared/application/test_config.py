"""Application configuration is isolated by deployment, over user defaults."""

import hashlib
import os
import runpy
from pathlib import Path

import pytest
import yaml

from alira.shared.application import config


@pytest.fixture
def configuration_paths(monkeypatch, tmp_path):
    home = tmp_path / 'home'
    home.mkdir()
    root = tmp_path / 'deployment' / 'alira'
    script = root / 'shared/application/config.py'
    script.parent.mkdir(parents=True)
    script.write_text(Path(config.__file__).read_text())
    monkeypatch.setattr(Path, 'home', lambda: home)
    monkeypatch.chdir(tmp_path)
    identity = hashlib.sha256(os.fsencode(root.resolve())).hexdigest()[:16]
    return home / '.alira', root, home / '.alira/projects' / identity


def write_config(directory, values):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'config.yaml').write_text(yaml.safe_dump(values))


def test_application_configuration_layers_project_over_global(configuration_paths):
    home, _, state = configuration_paths
    write_config(home, {
        'LOG': {'debug_level': 'WARN', 'trace': False, 'log_buffer_size': 32},
        'COMPUTER': {'pool_size': 3, 'keep_alive_ms': 250},
        'APIXIS': {'LOG': {'debug_level': 'ERROR'}},
        'DATABASE': {'worker_count': 99},
    })
    write_config(state, {
        'LOG': {'debug_level': 'INFO', 'trace': None},
        'RUNTIME': {'cache_clean_interval': 41},
    })
    settings = runpy.run_path(str(configuration_paths[1] / 'shared/application/config.py'))
    assert settings['ALIRA_HOME'] == str(home)
    for key, suffix in [('PROJECTS', 'projects'), ('LOGS', 'logs'), ('TMP', 'tmp')]:
        assert settings[f'ALIRA_HOME_{key}'] == str(home / suffix)
    assert settings['DEBUG_LEVEL'] == 'INFO'
    assert settings['TRACE'] is False
    assert settings['LOG_BUFFER_SIZE'] == 32
    assert settings['MAX_LOG_FILE_SIZE'] == 5242880
    assert settings['CACHE_CLEAN_INTERVAL'] == 41
    assert settings['COMPUTER_POOL_SIZE'] == 3
    assert settings['COMPUTER_KEEP_ALIVE_MS'] == 250
    assert settings['deployment_state_directory']() == state
    assert {'BASE_URL', 'WORKER_COUNT', 'GENERATION_TTL'}.isdisjoint(settings)


def test_application_defaults_ignore_cwd_and_do_not_write(configuration_paths, tmp_path):
    home, _, _ = configuration_paths
    write_config(tmp_path, {'LOG': {'debug_level': 'ERROR'}, 'COMPUTER': {'pool_size': 99}})
    settings = runpy.run_path(str(configuration_paths[1] / 'shared/application/config.py'))
    assert settings['DEBUG_LEVEL'] == 'DEBUG'
    assert settings['TRACE'] is True
    assert settings['CACHE_CLEAN_INTERVAL'] == 300
    assert settings['COMPUTER_POOL_SIZE'] == 4
    assert settings['COMPUTER_KEEP_ALIVE_MS'] == 60000
    assert not home.exists()


def test_application_global_defaults_without_project_configuration(configuration_paths):
    home, _, state = configuration_paths
    write_config(home, {'LOG': {'debug_level': 'WARN'}, 'COMPUTER': {'pool_size': 2}})
    settings = runpy.run_path(str(configuration_paths[1] / 'shared/application/config.py'))
    assert settings['DEBUG_LEVEL'] == 'WARN'
    assert settings['COMPUTER_POOL_SIZE'] == 2
    assert not state.exists()


def test_application_configuration_is_isolated_by_root(configuration_paths, tmp_path):
    home, _, state = configuration_paths
    write_config(home, {'LOG': {'debug_level': 'WARN'}})
    write_config(state, {'LOG': {'debug_level': 'ERROR'}})
    assert runpy.run_path(str(configuration_paths[1] / 'shared/application/config.py'))['DEBUG_LEVEL'] == 'ERROR'
    other = tmp_path / 'second-deployment/alira/shared/application/config.py'
    other.parent.mkdir(parents=True)
    other.write_text(Path(config.__file__).read_text())
    assert runpy.run_path(str(other))['DEBUG_LEVEL'] == 'WARN'


def test_application_home_ignores_directory_overrides(configuration_paths, monkeypatch):
    home, _, state = configuration_paths
    write_config(state, {'SERVER': {'base_dir': 'custom-data'}})
    monkeypatch.setenv('ALIRA_HOME', '/ignored-home')
    assert runpy.run_path(str(configuration_paths[1] / 'shared/application/config.py'))['ALIRA_HOME'] == str(home)


def test_obsolete_modules_override_cannot_select_deployment(configuration_paths, monkeypatch, tmp_path):
    _, root, state = configuration_paths
    monkeypatch.setenv('ALIRA_MODULES_DIR', str(tmp_path / 'ignored-modules'))
    script = root / 'shared/application/config.py'
    settings = runpy.run_path(str(script))
    assert settings['deployment_directory']() == root.resolve()
    assert settings['deployment_state_directory']() == state
