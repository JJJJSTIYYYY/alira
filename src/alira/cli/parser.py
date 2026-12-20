"""Build CLI syntax without discovering or importing modules."""

import shlex
from argparse import ArgumentParser, RawDescriptionHelpFormatter
from collections.abc import Sequence
from keyword import iskeyword

from alira.cli.commands import (
    add,
    init,
    install,
    list_modules,
    lock,
    migrate,
    remove,
    sync,
    tree,
    uninstall,
)


def build_parser() -> ArgumentParser:
    """Build management commands and application startup syntax.

    Building the parser does not discover modules or import their entry points.
    A subcommand is required, and runtime options belong exclusively to ``run``.
    """
    parser = ArgumentParser(
        prog="alira",
        allow_abbrev=False,
        formatter_class=RawDescriptionHelpFormatter,
        epilog=(
            "docs:\n"
            "  https://github.com/JJJJSTIYYYY/alira/blob/develop/docs/guides/README.md"
        ),
    )
    parser.set_defaults(command_handler=None)
    commands = parser.add_subparsers(dest="command", required=True)
    runtime = commands.add_parser(
        "run", help="Start the kernel and selected modules", allow_abbrev=False
    )
    runtime.add_argument(
        "modules",
        nargs="*",
        help="Module names or quoted groups, e.g. 'demo --port 8080'",
    )
    controls = runtime.add_mutually_exclusive_group()
    controls.add_argument(
        "--no-sync",
        action="store_true",
        help="Run without checking or synchronizing dependencies",
    )
    controls.add_argument(
        "--sync",
        action="store_true",
        help="Explicitly synchronize the environment before running",
    )
    freshness = runtime.add_mutually_exclusive_group()
    freshness.add_argument(
        "--locked",
        action="store_true",
        help="Require an up-to-date lock; never resolve",
    )
    freshness.add_argument(
        "--frozen",
        action="store_true",
        help="Install from the existing lock without checking freshness",
    )
    for name, description, command in (
        ("init", "Create a new module source skeleton", init),
        ("list", "List installed module names and versions", list_modules),
        ("lock", "Resolve module dependencies without installing", lock),
        ("sync", "Synchronize sources and Python packages from the lock", sync),
        ("tree", "Show module and Python package dependencies", tree),
        ("migrate", "Migrate legacy global state into this installation", migrate),
        ("add", "Declare modules and install their dependencies", add),
        ("remove", "Release dependencies, preserving module sources", remove),
        ("install", "Install a module or a package.yml source set", install),
        (
            "uninstall",
            "Remove modules; prompt for permanent deletion if the system trash fails",
            uninstall,
        ),
    ):
        command.configure(
            commands.add_parser(name, help=description, allow_abbrev=False)
        )
    return parser


def parse_module_arguments(
    parser: ArgumentParser, modules: Sequence[str]
) -> tuple[list[str], dict[str, list[str]], dict[str, dict[str, str | bool]]]:
    """Split quoted groups into module names, positional and keyword arguments.

    Each CLI positional contains one module name followed by optional arguments,
    parsed with shell quoting rules. Repeating a name without arguments is allowed;
    providing arguments for the same module more than once is a CLI usage error.
    Malformed quoting and empty groups also exit through parser.error.
    Long options accept --key value or --key=value; an option without a value
    becomes True. Hyphens in option names become underscores. Values remain
    strings, and -- ends keyword parsing. Duplicate or invalid keywords are
    usage errors. Single-hyphen tokens, including negative numbers, are values.
    """
    names = []
    arguments = {}
    keywords = {}
    for group in modules:
        try:
            parts = shlex.split(group)
        except ValueError as exc:
            parser.error(f"Invalid module argument group: {exc}")
        if not parts:
            parser.error("Module argument groups must include a module name")
        name, *tokens = parts
        names.append(name)
        if tokens:
            if name in arguments:
                parser.error(f"Arguments supplied more than once for module: {name}")
            args, kwargs = _parse_entry_arguments(parser, name, tokens)
            arguments[name] = args
            keywords[name] = kwargs
    return names, arguments, keywords


def _parse_entry_arguments(
    parser: ArgumentParser, module: str, tokens: Sequence[str]
) -> tuple[list[str], dict[str, str | bool]]:
    """Parse one module's tokens without importing its entry or inferring types."""
    args = []
    kwargs: dict[str, str | bool] = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if token == "--":
            args.extend(tokens[index:])
            break
        if not token.startswith("--"):
            args.append(token)
            continue
        option, equals, value = token[2:].partition("=")
        key = option.replace("-", "_")
        if not key.isidentifier() or iskeyword(key):
            parser.error(f"Invalid keyword for module {module}: {option!r}")
        if key in kwargs:
            parser.error(f"Duplicate keyword for module {module}: {key}")
        if equals:
            kwargs[key] = value
        elif index < len(tokens) and not tokens[index].startswith("--"):
            kwargs[key] = tokens[index]
            index += 1
        else:
            kwargs[key] = True
    return args, kwargs
