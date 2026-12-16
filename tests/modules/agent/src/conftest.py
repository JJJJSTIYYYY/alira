"""Shared generation configuration and module sources for agent service tests."""

from pathlib import Path

import pytest


@pytest.fixture
def agent_sources(comlink_test_sources):
    comlink_test_sources(Path(__file__).resolve().parent, "caller")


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
