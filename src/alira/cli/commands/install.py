"""Install module sources through the shared management interface."""

from argparse import ArgumentParser, Namespace

from alira.kernel.module import module_manager


def configure(parser: ArgumentParser) -> None:
    parser.add_argument(
        "source",
        nargs="?",
        help="Local ZIP/directory (relative paths use the current directory) or GitHub URL",
    )
    parser.add_argument(
        "--manifest",
        "--package",
        "-r",
        dest="manifest",
        metavar="FILE",
        help="Add sources from a YAML manifest",
    )
    parser.add_argument("--ref", help="GitHub branch, tag or commit")
    parser.add_argument(
        "--no-sync",
        action="store_true",
        help="Write the lock without installing packages",
    )
    parser.add_argument(
        "--repair",
        action="store_true",
        help="Restore an interrupted operation before continuing",
    )
    parser.set_defaults(command_handler=run, command_parser=parser)


async def run(arguments: Namespace) -> None:
    try:
        await module_manager.install(
            arguments.source,
            manifest=arguments.manifest,
            ref=arguments.ref,
            no_sync=arguments.no_sync,
            repair=arguments.repair,
        )
    except ValueError as exc:
        arguments.command_parser.error(str(exc))
