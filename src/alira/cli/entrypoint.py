"""Parse commands before choosing management operations or application startup."""

import asyncio
import sys
from collections.abc import Sequence

from alira.cli.parser import build_parser, parse_module_arguments
from alira.kernel.module import ModuleLoadError, module_manager
from alira.kernel.module.dependencies import DependencyError


async def run(argv: Sequence[str] | None = None) -> None:
    parser = build_parser()
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv:
        from alira.cli.bootstrap import offer_command_install

        offer_command_install()
        parser.print_help()
        return
    arguments = parser.parse_args(argv)
    if arguments.command_handler is not None:
        await arguments.command_handler(arguments, module_manager)
        return

    arguments.modules, module_args, module_kwargs = parse_module_arguments(
        parser, arguments.modules
    )
    await module_manager.prepare_run(
        *arguments.modules,
        no_sync=arguments.no_sync,
        locked=arguments.locked,
        frozen=arguments.frozen,
        force_sync=arguments.sync,
    )
    if arguments.modules:
        try:
            module_manager.discover(names=arguments.modules, frozen=arguments.frozen)
        except ModuleLoadError as exc:
            if exc.module in arguments.modules:
                parser.error(f"Unknown or unavailable modules: {exc.module}")
            raise
        unknown = set(arguments.modules) - module_manager.modules.keys()
        if unknown:
            parser.error(f"Unknown or unavailable modules: {', '.join(sorted(unknown))}")

    from alira.cli.application import run_application

    await run_application(
        module_manager,
        arguments.modules,
        module_args=module_args,
        module_kwargs=module_kwargs,
    )


def main(argv: Sequence[str] | None = None) -> None:
    try:
        asyncio.run(run(argv))
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise SystemExit(130) from None
    except (DependencyError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(getattr(exc, "exit_code", 1)) from None
    except BaseExceptionGroup as exc:
        expected, unexpected = exc.split((DependencyError, OSError))
        if unexpected is not None:
            raise

        def report(group):
            print(group.message, file=sys.stderr)
            for error in group.exceptions:
                if isinstance(error, BaseExceptionGroup):
                    report(error)
                else:
                    print(str(error), file=sys.stderr)

        report(expected)

        def exit_code(group):
            return max(
                exit_code(error)
                if isinstance(error, BaseExceptionGroup)
                else getattr(error, "exit_code", 1)
                for error in group.exceptions
            )

        raise SystemExit(exit_code(expected)) from None
