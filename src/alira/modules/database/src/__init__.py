"""Public store type; shared event imports do not load storage implementations."""

__all__ = ["StoreManager"]


def __getattr__(name: str):
    if name == "StoreManager":
        from alira.modules.database.src.manager import StoreManager

        return StoreManager
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
