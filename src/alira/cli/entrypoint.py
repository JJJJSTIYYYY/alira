"""Parse CLI commands, dispatch adapters and report process exit errors."""

import asyncio
import sys
from collections.abc import Sequence

from alira.cli.parser import build_parser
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
    await arguments.command_handler(arguments)


def _report_errors(error: BaseException) -> int:
    """Print expected errors and derive the process exit code in one traversal."""
    if isinstance(error, BaseExceptionGroup):
        print(error.message, file=sys.stderr)
        return max(_report_errors(child) for child in error.exceptions)
    print(str(error), file=sys.stderr)
    return getattr(error, "exit_code", 1)


def main(argv: Sequence[str] | None = None) -> None:
    try:
        asyncio.run(run(argv))
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise SystemExit(130) from None
    except (DependencyError, OSError) as exc:
        raise SystemExit(_report_errors(exc)) from None
    except BaseExceptionGroup as exc:
        expected, unexpected = exc.split((DependencyError, OSError))
        if unexpected is not None:
            raise

        raise SystemExit(_report_errors(expected)) from None
