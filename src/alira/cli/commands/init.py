"""Initialize a module source skeleton without starting application services."""

from argparse import ArgumentParser, Namespace

from alira.kernel.module import module_manager


def configure(parser: ArgumentParser) -> None:
    parser.add_argument(
        "path",
        help="Path of the new module Git repository; relative paths use the current directory",
    )
    parser.set_defaults(command_handler=run)


async def run(arguments: Namespace) -> None:
    directory = await module_manager.init(arguments.path)
    print(f"Initialized module: {directory}")
