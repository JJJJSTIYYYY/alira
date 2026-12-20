"""Explicit signing settings for tests that exercise account authentication."""

import pytest


@pytest.fixture(autouse=True)
def use_database_computer(database_computer):
    """Database calculations use a real shared pool with an explicit lifecycle."""


@pytest.fixture
def token_settings(monkeypatch, tmp_path):
    from alira.modules.database import config

    monkeypatch.setattr(config, "JWT_ACTIVE_KEY_ID", "key-a")
    monkeypatch.setattr(config, "JWT_ACTIVE_SECRET", "test-current-key-a-" * 3)
    monkeypatch.setattr(config, "JWT_PREVIOUS_KEY_ID", "")
    monkeypatch.setattr(config, "JWT_PREVIOUS_SECRET", "")
    monkeypatch.setattr(config, "JWT_KEY_FILE", tmp_path / "auth" / "token_keys.json")
    monkeypatch.setattr(config, "JWT_TOKEN_TTL_SECONDS", 3600)
    monkeypatch.setattr(config, "JWT_ISSUER", "alira.database")
    monkeypatch.setattr(config, "JWT_AUDIENCE", "alira")
    return config
