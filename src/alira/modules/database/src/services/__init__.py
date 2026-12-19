"""Load built-in service declarations when importing the store runtime."""

__all__ = ["load_builtin_services"]


def load_builtin_services() -> None:
    """Import built-in declarations without constructing service instances.

    Importing ``services.base`` does not load business services or their optional
    dependencies. The runtime module calls this before instances take their
    registry snapshots. Python caches imported modules.
    """
    from alira.modules.database.src.services import (  # noqa: F401
        account,
        cache,
        context,
        database,
        files,
        integration,
        schedule,
    )
