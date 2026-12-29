"""Read installed distributions and dependency closures without changing deployment."""

import tomllib
from collections.abc import Collection, Iterator, Mapping
from importlib.metadata import Distribution, distributions
from pathlib import Path

from packaging.utils import canonicalize_name

from alira.kernel.module.dependencies.requirements import applicable_requirements
from alira.kernel.module.dependencies.types import DependencyError


def iter_distributions() -> Iterator[tuple[str | None, Distribution]]:
    """Yield all providers, including duplicate and incomplete installation records."""
    for dist in distributions():
        name = dist.metadata["Name"]
        yield canonicalize_name(name) if name else None, dist


def installed_distributions() -> tuple[dict[str, Distribution], set[str | None]]:
    """Return complete distributions by canonical name and incomplete metadata names.

    A nameless fragment contributes None to the incomplete set so repair can force
    reinstall of the selected managed package set after interrupted installation.
    """
    installed, incomplete = {}, set()
    for name, dist in iter_distributions():
        if name is None or not dist.version:
            incomplete.add(name)
        else:
            installed[name] = dist
    return installed, incomplete


def package_closure(
    requirements: Collection[str], installed: Mapping[str, Distribution],
) -> set[str]:
    """Follow applicable Requires-Dist edges, retaining missing leaf names.

    An extra can enable additional edges even after another path has reached
    the base distribution. Expand each (distribution, extra) at most once.
    """
    pending = [(requirements, "")]
    expanded = set()
    names = set()
    while pending:
        entries, extra = pending.pop()
        for requirement in applicable_requirements(entries, extra):
            name = canonicalize_name(requirement.name)
            names.add(name)
            if name not in installed:
                continue
            for feature in ("", *requirement.extras):
                if (name, feature) not in expanded:
                    expanded.add((name, feature))
                    pending.append((installed[name].requires or (), feature))
    return names


def kernel_packages(
    installed: Mapping[str, Distribution] | None = None,
) -> dict[str, str]:
    """Read and pin the installed Alira runtime closure independently of user records.

    Optionally reuse the distribution metadata read for this operation.

    Returns:
        Canonical distribution names mapped to installed versions, starting at
        alira-harness and following applicable non-extra requirements. If uv is
        installed in this interpreter, its closure is included too.

    Raises:
        KeyError: Required kernel distribution metadata is absent. A working Alira
            installation is a precondition; editable ownership records cannot
            authorize changing or removing kernel packages.
    """
    if installed is None:
        installed, _ = installed_distributions()
    roots = ("alira-harness", "uv") if "uv" in installed else ("alira-harness",)
    return {name: installed[name].version for name in package_closure(roots, installed)}


def development_packages(
    directory: Path, installed: Mapping[str, Distribution] | None = None,
) -> set[str]:
    """Preserve installed dev dependencies from the nearest project configuration.

    Follow included groups and installed distribution metadata, evaluating markers
    and requested extras for the current interpreter. Missing development packages
    are not installed here; this only determines which packages removal retains.
    No resolver, project lock or network access is needed.
    """
    project = next(
        (
            candidate / "pyproject.toml"
            for candidate in (directory, *directory.parents)
            if (candidate / "pyproject.toml").is_file()
        ),
        None,
    )
    if project is None:
        return set()
    try:
        with project.open("rb") as stream:
            groups = tomllib.load(stream).get("dependency-groups", {})
    except tomllib.TOMLDecodeError as exc:
        raise DependencyError(f"Cannot read development dependencies: {exc}") from exc
    if "dev" not in groups:
        return set()

    pending_groups = ["dev"]
    visited_groups = set()
    requirements = []
    while pending_groups:
        group = pending_groups.pop()
        if group in visited_groups:
            continue
        visited_groups.add(group)
        for entry in groups[group]:
            if isinstance(entry, str):
                requirements.append(entry)
            else:
                pending_groups.append(entry["include-group"])

    if installed is None:
        installed, _ = installed_distributions()
    return package_closure(requirements, installed) & installed.keys()
