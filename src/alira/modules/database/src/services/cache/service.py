"""Bounded in-memory LRU storage with optional per-entry expiration."""

from collections import OrderedDict
from time import monotonic
from typing import Any

from alira.modules.database.src.services.base import service


@service(name="cache")
class CacheService:
    """Store values by key, evicting the least recently used entry at capacity.

    Values are stored and returned by reference. Callers own any copying,
    mutation, key namespaces, and expiration policy. Operations are synchronous
    and are intended for one owner thread; a sequence without an ``await`` can
    safely read and update a cached value on that thread's event loop.

    Args:
        max_size: Maximum number of entries. Must be greater than zero.

    Raises:
        ValueError: ``max_size`` is less than one.

    Example:
        >>> cache = CacheService(max_size=2)
        >>> cache.set("answer", 42)
        >>> cache.get("answer")
        42
    """

    def __init__(self, max_size: int = 1024):
        if max_size < 1:
            raise ValueError("max_size must be greater than zero")
        self._max_size = max_size
        self._cache: OrderedDict[str, tuple[Any, float | None]] = OrderedDict()

    def get(self, key: str, default: Any = None) -> Any:
        """Return the stored value and mark a live hit as most recently used.

        Missing or expired entries return ``default``. Supply a unique sentinel
        when stored ``None`` values must be distinguishable from a cache miss.
        A read does not extend the entry's expiration time.
        """
        item = self._cache.get(key)
        if item is None:
            return default
        value, expires_at = item
        if expires_at is not None and expires_at <= monotonic():
            del self._cache[key]
            return default
        self._cache.move_to_end(key)
        return value

    def set(self, key: str, value: Any, ttl_seconds: float | None = None) -> None:
        """Store a value as most recently used, replacing its previous TTL.

        ``ttl_seconds=None`` keeps the entry until deletion or LRU eviction.
        A nonpositive TTL removes the key. Expired entries are reclaimed lazily
        on access, replacement, eviction, or a call to ``len(cache)``.
        """
        if ttl_seconds is not None and ttl_seconds <= 0:
            self.delete(key)
            return
        expires_at = None if ttl_seconds is None else monotonic() + ttl_seconds
        self._cache[key] = (value, expires_at)
        self._cache.move_to_end(key)
        if len(self._cache) > self._max_size:
            self._cache.popitem(last=False)

    def delete(self, key: str) -> None:
        """Remove a key if present; missing keys are unchanged."""
        self._cache.pop(key, None)

    def delete_prefix(self, prefix: str) -> None:
        """Remove entries whose keys start with ``prefix``."""
        for key in [key for key in self._cache if key.startswith(prefix)]:
            del self._cache[key]

    def clear(self) -> None:
        """Remove all entries."""
        self._cache.clear()

    def __len__(self) -> int:
        """Return the number of live entries, reclaiming expired entries."""
        now = monotonic()
        expired = [
            key
            for key, (_, expires_at) in self._cache.items()
            if expires_at is not None and expires_at <= now
        ]
        for key in expired:
            del self._cache[key]
        return len(self._cache)
