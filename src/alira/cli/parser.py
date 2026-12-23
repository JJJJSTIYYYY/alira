"""Build CLI syntax without discovering or importing modules."""

from argparse import ArgumentParser, RawDescriptionHelpFormatter

from alira.cli.commands import (
    add,
    init,
    install,
    list_modules,
    lock,
    migrate,
    remove,
    run,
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
    commands = parser.add_subparsers(dest="command", required=True)
    for name, description, command in (
        ("run", "Start the kernel and selected modules", run),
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
