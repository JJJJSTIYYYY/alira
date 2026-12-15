"""Fingerprint the Python requirements declared by one module."""

import hashlib
from collections.abc import Sequence


def legacy_requirements_fingerprint(requirements: Sequence[str]) -> str | None:
    """Reconstruct the v1 digest for a plain, newline-terminated requirements.txt.

    Migration may reuse an old lock only if its original input matches exactly.
    Custom files, includes and formatting changes require fresh resolution.
    """
    if not requirements:
        return None
    digest = hashlib.sha256()
    for value in (b"requirements.txt", ("\n".join(requirements) + "\n").encode()):
        digest.update(len(value).to_bytes(8, "big"))
        digest.update(value)
    return digest.hexdigest()


def requirements_hash(requirements: Sequence[str]) -> str | None:
    """Hash the exact UTF-8 requirement list sent to uv, or return None if empty."""
    if not requirements:
        return None
    digest = hashlib.sha256("\n".join(requirements).encode()).hexdigest()
    return f"sha256:{digest}"
