"""Behavioral contracts of the owner-thread memory LRU cache."""

import pytest

from alira.modules.database.src.services.cache import CacheService
from alira.modules.database.src.services.cache import service as cache_module


@pytest.mark.parametrize("max_size", [0, -1])
def test_capacity_must_be_positive(max_size):
    with pytest.raises(ValueError, match="max_size"):
        CacheService(max_size=max_size)


def test_read_promotes_an_entry_before_capacity_eviction():
    cache = CacheService(max_size=2)
    cache.set("first", 1)
    cache.set("second", 2)
    assert cache.get("first") == 1

    cache.set("third", 3)

    assert cache.get("first") == 1
    assert cache.get("second") is None
    assert cache.get("third") == 3
    assert len(cache) == 2


def test_replacement_promotes_without_consuming_another_slot():
    cache = CacheService(max_size=2)
    cache.set("first", 1)
    cache.set("second", 2)
    cache.set("first", "replacement")
    assert len(cache) == 2

    cache.set("third", 3)

    assert cache.get("first") == "replacement"
    assert cache.get("second") is None
    assert cache.get("third") == 3


def test_capacity_one_retains_only_the_latest_entry():
    cache = CacheService(max_size=1)
    cache.set("first", 1)
    cache.set("second", 2)

    assert cache.get("first") is None
    assert cache.get("second") == 2
    assert len(cache) == 1


@pytest.mark.parametrize("value", [None, [], {}, "", 0, False])
def test_empty_values_are_hits_and_missing_keys_use_the_callers_default(value):
    cache = CacheService()
    missing = object()
    cache.set("value", value)

    assert cache.get("value", missing) is value
    assert cache.get("missing", missing) is missing
    assert cache.get("missing") is None


def test_values_are_stored_and_returned_by_reference():
    cache = CacheService()
    value = {"nested": []}
    cache.set("value", value)

    cache.get("value")["nested"].append("changed")

    assert cache.get("value") is value
    assert value == {"nested": ["changed"]}


def test_expiration_does_not_refresh_on_reads(monkeypatch):
    now = 10.0
    monkeypatch.setattr(cache_module, "monotonic", lambda: now)
    cache = CacheService()
    cache.set("value", 1, ttl_seconds=5)

    now = 14.0
    assert cache.get("value") == 1
    now = 15.0
    missing = object()
    assert cache.get("value", missing) is missing
    assert len(cache) == 0


def test_replacement_refreshes_expiration_and_can_remove_it(monkeypatch):
    now = 10.0
    monkeypatch.setattr(cache_module, "monotonic", lambda: now)
    cache = CacheService()
    cache.set("value", 1, ttl_seconds=5)
    now = 14.0
    cache.set("value", 2, ttl_seconds=5)
    now = 16.0
    assert cache.get("value") == 2

    cache.set("value", 3)
    now = 1000.0
    assert cache.get("value") == 3


@pytest.mark.parametrize("ttl_seconds", [0, -1])
def test_nonpositive_ttl_removes_an_existing_key(ttl_seconds):
    cache = CacheService()
    cache.set("value", 1)
    cache.set("value", 2, ttl_seconds=ttl_seconds)

    assert cache.get("value") is None
    assert len(cache) == 0


def test_length_excludes_expired_entries_without_reading_them(monkeypatch):
    now = 10.0
    monkeypatch.setattr(cache_module, "monotonic", lambda: now)
    cache = CacheService()
    cache.set("expired", 1, ttl_seconds=1)
    cache.set("live", 2, ttl_seconds=10)
    cache.set("permanent", 3)

    now = 12.0

    assert len(cache) == 2
    assert cache.get("live") == 2
    assert cache.get("permanent") == 3


def test_delete_prefix_and_clear_affect_only_the_targeted_entries():
    cache = CacheService()
    cache.set("group:one", 1)
    cache.set("group:two", 2)
    cache.set("grouped:one", 3)
    cache.set("other", 4)
    cache.delete("group:one")
    cache.delete("missing")
    assert cache.get("group:one") is None
    assert cache.get("group:two") == 2

    cache.delete_prefix("group:")

    assert cache.get("group:two") is None
    assert cache.get("grouped:one") == 3
    assert cache.get("other") == 4
    cache.clear()
    assert len(cache) == 0
    assert cache.get("other") is None


def test_optimistic_reads_conflict_only_with_writes_to_their_row():
    cache = CacheService()
    with cache.optimistic("conversation:a") as first:
        with cache.optimistic("conversation:a") as second:
            with cache.optimistic("conversation:b") as unrelated:
                cache.set("conversation:a", "updated")
                assert not first() and not second()
                assert unrelated()
        with cache.optimistic("conversation:a") as later:
            assert later()
            cache.touch("conversation:a")
            assert not later()


@pytest.mark.parametrize("mutation", ["delete", "prefix", "clear", "replace_then_delete"])
def test_pending_cache_misses_cannot_repopulate_after_deletion(mutation):
    cache = CacheService()
    with cache.optimistic("memo:user:conversation") as unchanged:
        if mutation == "delete":
            cache.delete("memo:user:conversation")
        elif mutation == "prefix":
            cache.delete_prefix("memo:user:")
        elif mutation == "clear":
            cache.clear()
        else:
            cache.set("memo:user:conversation", "temporary")
            cache.delete("memo:user:conversation")
        assert not unchanged()


def test_optimistic_observations_end_after_exception():
    cache = CacheService()
    with pytest.raises(RuntimeError):
        with cache.optimistic("conversation"):
            raise RuntimeError("read failed")
    # A later read starts a fresh observation, independent of the failed one.
    cache.touch("conversation")
    with cache.optimistic("conversation") as unchanged:
        assert unchanged()


def test_eviction_and_expiry_invalidate_pending_reads(monkeypatch):
    cache = CacheService(max_size=1)
    now = 0.0
    monkeypatch.setattr(cache_module, "monotonic", lambda: now)
    cache.set("conversation", "old", ttl_seconds=1)
    with cache.optimistic("conversation") as unchanged:
        now = 2.0
        assert cache.get("conversation") is None
        assert not unchanged()
    cache.set("conversation", "new")
    with cache.optimistic("conversation") as unchanged:
        cache.set("other", "other")
        assert not unchanged()
