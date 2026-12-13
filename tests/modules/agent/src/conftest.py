"""Shared generation configuration and module sources for agent service tests."""

from importlib import import_module
from pathlib import Path

import pytest

from alira.kernel.module import BaseModule


@pytest.fixture
def agent_sources(module_manager_factory, monkeypatch):
    source = Path(__file__).resolve()
    manager = module_manager_factory(source.parents[4] / "src/alira/modules")
    manager.register(BaseModule("agent", "1"))
    manager._registry.register(BaseModule("caller", "1"), directory=source.parent)
    monkeypatch.setattr(
        import_module("alira.kernel.comlink.bus"), "module_manager", manager
    )


@pytest.fixture
def identity():
    return {
        "id": "user",
        "name": "User",
        "platform": "test",
        "conversation_uid": "conv",
    }


@pytest.fixture
def config():
    return {
        "models_provider": "test",
        "model_name": "test",
        "api_key": "test",
        "sandbox": None,
        "enable_think": False,
        "compress_trigger": 0.8,
        "compress_rate": 0.5,
        "max_llm_calls": 32,
        "max_llm_retries": 2,
        "max_output_tokens": 100,
    }
