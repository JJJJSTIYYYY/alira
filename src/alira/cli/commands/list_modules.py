"""List installed module names and versions without importing their sources."""

from argparse import ArgumentParser, Namespace

from alira.kernel.module import ModuleManager


def configure(parser: ArgumentParser) -> None:
    parser.set_defaults(command_handler=run)


async def run(arguments: Namespace, manager: ModuleManager) -> None:
    modules = manager.list()
    width = max(len("NAME"), max(map(len, modules), default=0)) + 2
    print(f"{'NAME':<{width}}VERSION")
    for name, version in modules.items():
        print(f"{name:<{width}}{version}")
