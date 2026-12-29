"""Evaluate and fingerprint Python requirements declared by modules."""

import hashlib
from collections.abc import Collection, Iterator, Sequence

from packaging.requirements import Requirement

from alira.kernel.module.dependencies.types import DependencyError


def parse_requirement(text: str, extra: str = "") -> Requirement | None:
    """Validate a requirement and return it only when its marker applies."""
    try:
        requirement = Requirement(text)
        if requirement.marker is not None and not requirement.marker.evaluate({"extra": extra}):
            return None
    except (ValueError, KeyError) as exc:
        raise DependencyError(f"Invalid Python requirement {text!r}: {exc}") from exc
    return requirement


def applicable_requirements(
    entries: Collection[str], extra: str = "",
) -> Iterator[Requirement]:
    """Evaluate a declaration or installed Requires-Dist list for this environment."""
    for text in entries:
        requirement = parse_requirement(text, extra)
        if requirement is not None:
            yield requirement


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
