"""Bind isolated managers at the CLI adapters' global singleton boundaries."""

import importlib

import pytest

from alira.cli import commands


@pytest.fixture
def bind_cli_manager(monkeypatch, auto_init_factory):
    def bind(manager, *, registry=None):
        for name in commands.__all__:
            adapter = getattr(commands, name)
            if hasattr(adapter, "module_manager"):
                monkeypatch.setattr(adapter, "module_manager", manager)
        application = importlib.import_module("alira.cli.application")
        monkeypatch.setattr(application, "module_manager", manager)
        registry = registry if registry is not None else auto_init_factory()
        monkeypatch.setattr(application, "initialize", lambda: registry.register(manager))
        monkeypatch.setattr(application, "auto_init", registry)
        return registry

    return bind
