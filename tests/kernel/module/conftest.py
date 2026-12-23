"""Isolate application-owned kernel startup for CLI integration tests."""

import importlib

import pytest


@pytest.fixture
async def module_kernel(monkeypatch, auto_init_factory):
    registry = auto_init_factory()
    application = importlib.import_module("alira.cli.application")
    monkeypatch.setattr(application, "auto_init", registry)
    monkeypatch.setattr(
        application, "initialize", lambda: registry.register(application.module_manager),
    )
    try:
        yield registry
    finally:
        await registry.stop()
