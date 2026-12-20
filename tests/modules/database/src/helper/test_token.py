"""Persisted random JWT keys, explicit overrides and concurrent first use."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import jwt
import pytest

from alira.modules.database.src.helper.token import decode_token, issue_token
from alira.modules.database.src.shared import TokenConfigurationError


@pytest.fixture
def automatic_keys(token_settings, monkeypatch):
    monkeypatch.setattr(token_settings, "JWT_ACTIVE_SECRET", "")
    return token_settings


_FRESH_PROCESS = """
import sys
from pathlib import Path
from alira.modules.database import config
from alira.modules.database.src.helper.token import decode_token, issue_token

config.JWT_ACTIVE_SECRET = ""
config.JWT_PREVIOUS_KEY_ID = ""
config.JWT_PREVIOUS_SECRET = ""
config.JWT_KEY_FILE = Path(sys.argv[1])
if len(sys.argv) > 2:
    assert decode_token(sys.argv[2]).user_uid == "user-1"
print(issue_token("user-1", "alice", 0))
"""


def test_missing_keys_are_generated_privately_and_survive_a_fresh_process(
    automatic_keys,
):
    path = automatic_keys.JWT_KEY_FILE
    token = issue_token("user-1", "alice", 0)
    stored = path.read_bytes()
    keys = json.loads(stored)
    active, previous = keys["active_key"], keys["previous_key"]
    assert active["id"] != previous["id"]
    assert active["secret"] != previous["secret"]
    assert all(len(key["secret"].encode()) >= 32 for key in (active, previous))
    assert jwt.get_unverified_header(token)["kid"] == active["id"]
    assert decode_token(token).user_uid == "user-1"
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    result = subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS, str(path), token],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert decode_token(result.stdout.strip()).user_uid == "user-1"
    assert path.read_bytes() == stored


def test_concurrent_processes_share_the_same_generated_keys(automatic_keys):
    path = automatic_keys.JWT_KEY_FILE

    def login(_):
        return subprocess.run(
            [sys.executable, "-c", _FRESH_PROCESS, str(path)],
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        ).stdout.strip()

    with ThreadPoolExecutor(max_workers=4) as executor:
        tokens = list(executor.map(login, range(4)))
    assert all(decode_token(token).user_uid == "user-1" for token in tokens)


def test_explicit_keys_override_generated_keys_without_modifying_the_file(
    automatic_keys, monkeypatch
):
    path = automatic_keys.JWT_KEY_FILE
    generated = issue_token("user-1", "alice", 0)
    stored = path.read_bytes()
    monkeypatch.setattr(automatic_keys, "JWT_ACTIVE_KEY_ID", "managed-key")
    secret = "explicit-test-secret-" * 3
    monkeypatch.setattr(automatic_keys, "JWT_ACTIVE_SECRET", secret)
    token = issue_token("user-1", "alice", 0)
    assert jwt.get_unverified_header(token)["kid"] == "managed-key"
    assert (
        jwt.decode(token, secret, algorithms=["HS256"], audience="alira")["sub"]
        == "user-1"
    )
    assert path.read_bytes() == stored
    monkeypatch.setattr(automatic_keys, "JWT_ACTIVE_SECRET", "")
    assert decode_token(generated).user_uid == "user-1"


def test_generated_keys_can_rotate_and_retire_the_previous_key_after_restart(
    automatic_keys,
):
    path = automatic_keys.JWT_KEY_FILE
    old_token = issue_token("user-1", "alice", 0)
    keys = json.loads(path.read_bytes())
    keys["active_key"], keys["previous_key"] = keys["previous_key"], keys["active_key"]
    path.write_text(json.dumps(keys))
    result = subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS, str(path), old_token],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    new_token = result.stdout.strip()
    assert jwt.get_unverified_header(new_token)["kid"] == keys["active_key"]["id"]

    del keys["previous_key"]
    path.write_text(json.dumps(keys))
    subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS, str(path), new_token],
        check=True,
        capture_output=True,
        text=True,
        timeout=15,
    )
    rejected = subprocess.run(
        [sys.executable, "-c", _FRESH_PROCESS, str(path), old_token],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert rejected.returncode != 0
    assert "TokenAuthenticationError" in rejected.stderr


@pytest.mark.parametrize(
    "contents",
    [
        b"invalid-json",
        b"{}",
        b'{"active_key": {"id": "primary", "secret": "short"}, "previous_key": {"id": "secondary", "secret": "short"}}',
    ],
)
def test_invalid_key_files_are_rejected_without_replacement(automatic_keys, contents):
    path = automatic_keys.JWT_KEY_FILE
    path.parent.mkdir(parents=True)
    path.write_bytes(contents)
    with pytest.raises(TokenConfigurationError):
        issue_token("user-1", "alice", 0)
    assert path.read_bytes() == contents


def test_storage_failure_does_not_issue_an_ephemeral_token(automatic_keys):
    path = automatic_keys.JWT_KEY_FILE
    path.parent.write_text("not a directory")
    with pytest.raises(TokenConfigurationError):
        issue_token("user-1", "alice", 0)
