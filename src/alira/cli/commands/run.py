"""Translate CLI startup options into the shared application run interface."""

import shlex
from argparse import ArgumentParser, Namespace
from collections.abc import Sequence
from keyword import iskeyword

from alira.kernel.module import ModuleLoadError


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
            args, kwargs = _parse_startup_arguments(parser, name, tokens)
            arguments[name] = args
            keywords[name] = kwargs
    return names, arguments, keywords


def _parse_startup_arguments(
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


def configure(parser: ArgumentParser) -> None:
    parser.add_argument(
        "modules",
        nargs="*",
        help="Module names, aliases or quoted groups, e.g. 'demo --port 8080'",
    )
    parser.add_argument(
        "--protect-running", action="store_true",
        help="Allow incremental startup while skipping already running modules",
    )
    controls = parser.add_mutually_exclusive_group()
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
    freshness = parser.add_mutually_exclusive_group()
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
    parser.set_defaults(command_handler=run, command_parser=parser)


async def run(arguments: Namespace) -> None:
    """Parse module startup groups and delegate startup and CLI lifetime ownership."""
    modules, module_args, module_kwargs = parse_module_arguments(
        arguments.command_parser, arguments.modules,
    )
    from alira.cli.application import run_application

    try:
        await run_application(
            modules,
            module_args=module_args,
            module_kwargs=module_kwargs,
            protect_running=arguments.protect_running,
            no_sync=arguments.no_sync,
            locked=arguments.locked,
            frozen=arguments.frozen,
            force_sync=arguments.sync,
        )
    except ModuleLoadError as exc:
        if exc.module in modules:
            arguments.command_parser.error(f"Unknown or unavailable modules: {exc.module}")
        raise
