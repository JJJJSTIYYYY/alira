"""Resolve module names, versions and kernel compatibility before lifecycle hooks."""

import re
from collections.abc import Callable, Collection
from graphlib import CycleError, TopologicalSorter

from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from alira._version import __version__
from alira.kernel.module.dependencies.types import DependencyError
from alira.kernel.module.metadata import ModuleMetadata, validate_module_name


def parse_module_requirement(value: str) -> tuple[str, SpecifierSet]:
    """Parse an exact module identifier and optional PEP 440 constraint.

    Module identifiers retain their spelling, including underscores and Unicode.
    Package extras, URLs and environment markers are not module requirements.
    Invalid syntax raises DependencyError before dependency traversal.
    """
    if not isinstance(value, str):
        raise DependencyError(f"Invalid module requirement: {value!r}")
    match = re.fullmatch(r"([^\s<>=!~]+)\s*(.*)", value.strip())
    if match is None:
        raise DependencyError(f"Invalid module requirement: {value!r}")
    try:
        validate_module_name(match[1])
    except DependencyError as exc:
        raise DependencyError(f"Invalid module requirement: {value!r}") from exc
    try:
        return match[1], SpecifierSet(match[2])
    except InvalidSpecifier as exc:
        raise DependencyError(f"Invalid module requirement: {value!r}") from exc


def resolve_module_graph(
    names: Collection[str], get_module: Callable[[str], ModuleMetadata],
    *, exclude: Collection[str] = (),
) -> dict[str, set[str]]:
    """Resolve and validate a selected closure without invoking startup hooks.

    The provider supplies runtime declarations or static source metadata. Nodes are
    recorded before iterative traversal of prerequisites so cycles terminate without
    recursion, and are reported by TopologicalSorter. Excluded names are never
    opened. Omit requests depending on them, including constraints and prerequisites
    unique to those requests. Every remaining constraint must match the selected module
    version; incompatible consumers therefore fail the whole preflight. Kernel and
    module versions use PEP 440 comparisons, including prerelease semantics.
    """
    graph = {}
    declarations = {}
    constraints = {}

    pending = list(reversed(tuple(names)))
    while pending:
        name = pending.pop()
        if name in graph or name in exclude:
            continue
        validate_module_name(name)
        declaration = get_module(name)
        if declaration.name != name:
            raise DependencyError(
                f"Module name {declaration.name!r} does not match {name!r}"
            )
        if not isinstance(declaration.required_modules, (list, tuple)):
            raise DependencyError(
                f"required_modules must be a list of module requirements: {name}"
            )
        declarations[name] = declaration
        graph[name] = set()
        dependencies = []
        for value in declaration.required_modules:
            dependency, specifier = parse_module_requirement(value)
            graph[name].add(dependency)
            constraints.setdefault(dependency, []).append((name, specifier))
            dependencies.append(dependency)
        if not exclude or graph[name].isdisjoint(exclude):
            pending.extend(reversed(dependencies))

    has_blocked_branches = bool(exclude) and not constraints.keys().isdisjoint(exclude)
    if has_blocked_branches:
        # Incoming constraints already identify every direct consumer.
        blocked = set(exclude)
        pending = list(blocked)
        while pending:
            for owner, _ in constraints.get(pending.pop(), ()):
                if owner not in blocked:
                    blocked.add(owner)
                    pending.append(owner)

        # A blocked target may also have unblocked, otherwise unused prerequisites.
        selected = set()
        pending = [name for name in names if name not in blocked]
        while pending:
            name = pending.pop()
            if name not in selected:
                selected.add(name)
                pending.extend(graph[name])
        graph = {name: deps for name, deps in graph.items() if name in selected}
    try:
        TopologicalSorter(graph).prepare()
    except CycleError as exc:
        raise DependencyError(f"Module dependency cycle: {exc.args[1]}") from exc
    for name in graph:
        declaration = declarations[name]
        try:
            version = Version(declaration.version)
            kernel = SpecifierSet(declaration.required_kernel)
        except (InvalidVersion, InvalidSpecifier, TypeError) as exc:
            raise DependencyError(
                f"Invalid version metadata for module {name}: {exc}"
            ) from exc
        if not kernel.contains(Version(__version__)):
            raise DependencyError(
                f"Module {name} requires kernel{kernel}, current kernel is {__version__}"
            )
        incoming = constraints.get(name, ())
        if has_blocked_branches:
            incoming = [(owner, spec) for owner, spec in incoming if owner in graph]
        if any(
            specifier and not specifier.contains(version) for _, specifier in incoming
        ):
            requirements = ", ".join(
                f"{owner} requires {name}{spec}" for owner, spec in incoming
            )
            raise DependencyError(
                f"Module version conflict: {requirements}; selected {name}=={version}"
            )
    return graph
