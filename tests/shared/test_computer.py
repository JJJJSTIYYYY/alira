"""Real spawned processes exercise scheduling, cancellation and idle cleanup."""

import asyncio
import gc
import multiprocessing
import os
import signal
import subprocess
import sys
import time
import weakref
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Thread

import pytest

from alira.shared import Computer, computer
from alira.shared.application import config


def _identity(value, *, suffix=""):
    return os.getpid(), str(value) + suffix


async def _async_identity(value, *, suffix=""):
    await asyncio.sleep(0)
    return os.getpid(), str(value) + suffix


def _wait_for_release(started, release):
    Path(started).write_text(str(os.getpid()))
    deadline = time.monotonic() + 10
    while not Path(release).exists():
        if time.monotonic() > deadline:
            raise TimeoutError("Test did not release child computation")
        time.sleep(0.01)
    return os.getpid()


def _fail():
    raise ValueError("child computation failed")


def _crash():
    os._exit(7)


def _raise_control(kind):
    if kind == "exit":
        raise SystemExit(23)
    if kind == "interrupt":
        raise KeyboardInterrupt("child interrupt")
    raise asyncio.CancelledError("child cancellation")


def _sigint_is_ignored():
    return signal.getsignal(signal.SIGINT) is signal.SIG_IGN


async def _raise_control_async(kind):
    await asyncio.sleep(0)
    _raise_control(kind)


def _record(path, label):
    with Path(path).open("a") as file:
        file.write(label + "\n")
    return label


def _retry_once(started, release, attempts):
    previous = Path(attempts).read_text() if Path(attempts).exists() else ""
    if "attempt" not in previous:
        _record(attempts, "attempt")
        _wait_for_release(started, release)
        raise ValueError("retry this computation")
    return _record(attempts, "retry")


def _count_and_fail(path):
    _record(path, "attempt")
    raise ValueError("counted failure")


def _crash_once(path):
    if not Path(path).exists():
        Path(path).touch()
        os._exit(7)
    return os.getpid()


class _Payload:
    def __init__(self):
        self.data = bytes(1024 * 1024)


def _make_payload():
    return _Payload()


def _fail_after_release(started, release, attempts):
    _wait_for_release(started, release)
    _count_and_fail(attempts)


def _retry_argument(max_retries=2):
    return max_retries


async def _async_retry_argument(*, max_retries=2):
    await asyncio.sleep(0)
    return max_retries


def _fail_with_retry_argument(attempts, *, max_retries):
    _record(attempts, str(max_retries))
    raise ValueError("business failure")


def _keyword_arguments(**kwargs):
    return kwargs


async def _wait_until(predicate):
    async with asyncio.timeout(10):
        while not predicate():
            await asyncio.sleep(0.01)


def _child_pids():
    return {process.pid for process in multiprocessing.active_children()}


@pytest.fixture(autouse=True)
def computer_settings(monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 2)
    monkeypatch.setattr(config, "COMPUTER_KEEP_ALIVE_MS", 60000)


@asynccontextmanager
async def _running_computer():
    instance = Computer._new_for_tests()
    try:
        await instance.start()
        yield instance
    finally:
        await instance.stop()


@pytest.fixture
async def thread_loop():
    ready = Future()

    def run():
        with asyncio.Runner(debug=True) as runner:
            loop = runner.get_loop()
            loop.call_soon(ready.set_result, loop)
            loop.run_forever()

    thread = Thread(target=run, name="computer-caller")
    thread.start()
    loop = await asyncio.wrap_future(ready)
    try:
        yield loop
    finally:
        loop.call_soon_threadsafe(loop.stop)
        await asyncio.to_thread(thread.join)


async def _compute_from_loop(loop, instance, function, *args, **kwargs):
    submitted = asyncio.run_coroutine_threadsafe(
        instance.compute(function, *args, **kwargs),
        loop,
    )
    return await asyncio.wait_for(asyncio.wrap_future(submitted), timeout=10)


@pytest.mark.parametrize("function", [_identity, _async_identity])
async def test_other_thread_returns_results_and_reuses_the_shared_worker(
    thread_loop, function
):
    async with _running_computer() as instance:
        remote_pid, result = await _compute_from_loop(
            thread_loop, instance, function, 42, suffix="!"
        )
        assert remote_pid != os.getpid()
        assert result == "42!"
        assert await instance.compute(os.getpid) == remote_pid
        assert (
            await _compute_from_loop(
                thread_loop, instance, _retry_argument, max_retries=7
            )
            == 7
        )


async def test_other_thread_receives_errors_and_can_submit_more_work(thread_loop):
    async with _running_computer() as instance:
        with pytest.raises(ValueError, match="child computation failed"):
            await _compute_from_loop(thread_loop, instance, _fail)
        with pytest.raises((AttributeError, TypeError)):
            await _compute_from_loop(thread_loop, instance, lambda: 1)
        with pytest.raises(ValueError, match="max_retries"):
            await _compute_from_loop(
                thread_loop, instance, _identity, "invalid", max_retries=-1
            )
        assert await _compute_from_loop(
            thread_loop, instance, _keyword_arguments, value=3, max_retries=1
        ) == {"value": 3}


async def test_other_thread_retries_join_the_shared_queue(
    tmp_path, monkeypatch, thread_loop
):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release, attempts = (
        tmp_path / name for name in ("started", "release", "attempts")
    )
    async with _running_computer() as instance:
        retried = asyncio.create_task(
            _compute_from_loop(
                thread_loop,
                instance,
                _retry_once,
                str(started),
                str(release),
                str(attempts),
                max_retries=1,
            )
        )
        try:
            await _wait_until(started.exists)
            other = asyncio.create_task(
                instance.compute(_record, str(attempts), "other")
            )
            await asyncio.sleep(0)
        finally:
            release.touch()
        assert await other == "other"
        assert await retried == "retry"
        assert attempts.read_text().splitlines() == ["attempt", "other", "retry"]


async def test_other_thread_cancellation_removes_waiters_and_preserves_running_slot(
    tmp_path,
    monkeypatch,
    thread_loop,
):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release, attempts, skipped = (
        tmp_path / name for name in ("started", "release", "attempts", "skipped")
    )
    async with _running_computer() as instance:
        running = asyncio.create_task(
            _compute_from_loop(
                thread_loop,
                instance,
                _fail_after_release,
                str(started),
                str(release),
                str(attempts),
                max_retries=3,
            )
        )
        try:
            await _wait_until(started.exists)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            waiting = asyncio.create_task(
                _compute_from_loop(
                    thread_loop, instance, _record, str(skipped), "unexpected"
                )
            )
            await _wait_until(lambda: len(instance._queue) == 1)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            await _wait_until(lambda: not instance._queue)
            later = asyncio.create_task(instance.compute(_identity, "later"))
            await asyncio.sleep(0)
            assert not later.done()
        finally:
            release.touch()
        assert (await later)[0] == int(started.read_text())
    assert not skipped.exists()
    assert attempts.read_text().splitlines() == ["attempt"]


async def test_stop_rejects_other_thread_waiters_and_drains_running_work(
    tmp_path, monkeypatch, thread_loop
):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release, skipped = (
        tmp_path / name for name in ("started", "release", "skipped")
    )
    async with _running_computer() as instance:
        running = asyncio.create_task(
            _compute_from_loop(
                thread_loop, instance, _wait_for_release, str(started), str(release)
            )
        )
        try:
            await _wait_until(started.exists)
            waiting = asyncio.create_task(
                _compute_from_loop(
                    thread_loop, instance, _record, str(skipped), "unexpected"
                )
            )
            await _wait_until(lambda: len(instance._queue) == 1)
            stopping = asyncio.create_task(instance.stop())
            with pytest.raises(RuntimeError, match="not running"):
                await waiting
            assert not stopping.done()
            with pytest.raises(RuntimeError, match="not running"):
                await _compute_from_loop(thread_loop, instance, _identity, "after-stop")
        finally:
            release.touch()
        assert await running == int(started.read_text())
        await stopping
    assert not skipped.exists()


async def test_computer_can_be_owned_by_another_thread(thread_loop):
    instance = Computer._new_for_tests()
    with pytest.raises(RuntimeError, match="not running"):
        await _compute_from_loop(thread_loop, instance, os.getpid)
    try:
        await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(instance.start(), thread_loop)
        )
        assert await instance.compute(os.getpid) != os.getpid()
    finally:
        await asyncio.wrap_future(
            asyncio.run_coroutine_threadsafe(instance.stop(), thread_loop)
        )
    with pytest.raises(RuntimeError, match="not running"):
        await instance.compute(os.getpid)


@pytest.mark.parametrize("function", [_identity, _async_identity])
async def test_sync_and_async_functions_execute_in_reused_child(function):
    async with _running_computer() as computer:
        first_pid, result = await computer.compute(function, 42, suffix="!")
        assert first_pid != os.getpid()
        assert result == "42!"
        second_pid, _ = await computer.compute(function, "next")
        assert second_pid == first_pid
    assert first_pid not in _child_pids()


async def test_pool_grows_on_demand_and_queues_at_limit(tmp_path):
    started = [tmp_path / f"started-{index}" for index in range(3)]
    release = tmp_path / "release"
    baseline = _child_pids()
    async with _running_computer() as computer:
        assert len(_child_pids() - baseline) == 1
        tasks = [asyncio.create_task(computer.compute(_wait_for_release, str(path), str(release)))
                 for path in started]
        try:
            await _wait_until(lambda: sum(path.exists() for path in started) == 2)
            assert len(_child_pids() - baseline) == 2
            assert not all(path.exists() for path in started)
        finally:
            release.touch()
        pids = await asyncio.gather(*tasks)
        assert len(set(pids)) == 2
    assert _child_pids() == baseline


async def test_blocking_child_does_not_block_parent_event_loop(tmp_path):
    started, release = tmp_path / "started", tmp_path / "release"
    async with _running_computer() as computer:
        task = asyncio.create_task(computer.compute(_wait_for_release, str(started), str(release)))
        try:
            await _wait_until(started.exists)
            # This parent-loop coroutine runs while the synchronous child is blocked.
            await asyncio.sleep(0)
            assert not task.done()
        finally:
            release.touch()
        assert await task != os.getpid()


@pytest.mark.parametrize("keep_alive_ms", [0, 50])
async def test_extra_idle_workers_exit_and_last_worker_stays_warm(
    tmp_path, monkeypatch, keep_alive_ms,
):
    monkeypatch.setattr(config, "COMPUTER_KEEP_ALIVE_MS", keep_alive_ms)
    baseline = _child_pids()
    async with _running_computer() as computer:
        release = tmp_path / "release"
        markers = [tmp_path / f"started-{index}" for index in range(2)]
        tasks = [asyncio.create_task(computer.compute(_wait_for_release, str(marker), str(release)))
                 for marker in markers]
        try:
            await _wait_until(lambda: all(marker.exists() for marker in markers))
        finally:
            release.touch()
        await asyncio.gather(*tasks)
        await _wait_until(lambda: len(_child_pids() - baseline) == 1)
        pid, = _child_pids() - baseline
        await asyncio.sleep(max(0.05, keep_alive_ms / 1000 * 2))
        assert _child_pids() - baseline == {pid}
        later_pid, _ = await computer.compute(_identity, "later")
        assert later_pid == pid


async def test_light_load_allows_unused_workers_to_expire(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_KEEP_ALIVE_MS", 100)
    baseline = _child_pids()
    async with _running_computer() as instance:
        release = tmp_path / "release"
        markers = [tmp_path / str(index) for index in range(2)]
        tasks = [asyncio.create_task(instance.compute(_wait_for_release, str(marker), str(release)))
                 for marker in markers]
        try:
            await _wait_until(lambda: all(marker.exists() for marker in markers))
        finally:
            release.touch()
        await asyncio.gather(*tasks)
        assert len(_child_pids() - baseline) == 2
        # Frequent short jobs must not reset an unused process's idle timeout.
        async with asyncio.timeout(3):
            while len(_child_pids() - baseline) > 1:
                assert (await instance.compute(_identity, "tick"))[1] == "tick"
                await asyncio.sleep(0.01)


async def test_child_error_and_serialization_failure_do_not_poison_worker():
    async with _running_computer() as computer:
        with pytest.raises(ValueError, match="child computation failed"):
            await computer.compute(_fail)
        with pytest.raises((AttributeError, TypeError)):
            await computer.compute(lambda: 1)
        assert (await computer.compute(_identity, "ok"))[1] == "ok"


async def test_crashed_worker_is_replaced():
    async with _running_computer() as computer:
        with pytest.raises(BrokenProcessPool):
            await computer.compute(_crash)
        assert (await computer.compute(_identity, "recovered"))[1] == "recovered"


async def test_cancelled_running_call_holds_slot_and_waiting_call_is_discarded(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, skipped, release = (tmp_path / name for name in ("started", "skipped", "release"))
    async with _running_computer() as computer:
        running = asyncio.create_task(computer.compute(_wait_for_release, str(started), str(release)))
        try:
            await _wait_until(started.exists)
            running.cancel()
            with pytest.raises(asyncio.CancelledError):
                await running
            waiting = asyncio.create_task(computer.compute(_wait_for_release, str(skipped), str(release)))
            await asyncio.sleep(0)
            waiting.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiting
            assert not skipped.exists()
            next_call = asyncio.create_task(computer.compute(_identity, "next"))
            await asyncio.sleep(0)
            assert not next_call.done()
        finally:
            release.touch()
        pid, _ = await next_call
        assert pid == int(started.read_text())
        assert not skipped.exists()


async def test_close_drains_running_work_rejects_waiters_and_survives_cancellation(
    tmp_path, monkeypatch,
):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release = tmp_path / "started", tmp_path / "release"
    computer = Computer._new_for_tests()
    await computer.start()
    running = asyncio.create_task(computer.compute(_wait_for_release, str(started), str(release)))
    try:
        await _wait_until(started.exists)
        waiting = asyncio.create_task(computer.compute(_identity, "waiting"))
        await asyncio.sleep(0)
        close = asyncio.create_task(computer.stop())
        await asyncio.sleep(0)
        with pytest.raises(RuntimeError, match="not running"):
            await waiting
        assert not close.done()
        close.cancel()
        with pytest.raises(asyncio.CancelledError):
            await close
    finally:
        release.touch()
        await computer.stop()
    pid = await running
    assert pid not in _child_pids()
    await computer.stop()
    with pytest.raises(RuntimeError, match="not running"):
        await computer.compute(_identity, "after-close")


@pytest.mark.parametrize("setting,value", [
    ("COMPUTER_POOL_SIZE", 0), ("COMPUTER_POOL_SIZE", -1),
    ("COMPUTER_POOL_SIZE", True), ("COMPUTER_POOL_SIZE", 1.5),
    ("COMPUTER_KEEP_ALIVE_MS", -1), ("COMPUTER_KEEP_ALIVE_MS", "100"),
])
async def test_invalid_configuration_is_rejected(monkeypatch, setting, value):
    monkeypatch.setattr(config, setting, value)
    instance = Computer._new_for_tests()
    try:
        with pytest.raises(ValueError, match="COMPUTER"):
            await instance.start()
    finally:
        await instance.stop()


def test_singleton_construction_preserves_state_and_test_instances_are_isolated():
    assert Computer() is Computer() is computer
    workers = computer._workers
    assert Computer()._workers is workers
    isolated = Computer._new_for_tests()
    assert isolated is not computer
    assert isolated._workers is not workers
    assert Computer() is computer


async def test_start_prewarms_one_process_and_is_one_shot():
    instance = Computer._new_for_tests()
    children = _child_pids()
    try:
        with pytest.raises(RuntimeError, match="not running"):
            await instance.compute(_identity, "before-start")
        await instance.start()
        warm_pid, = _child_pids() - children
        assert await instance.compute(os.getpid) == warm_pid
        with pytest.raises(RuntimeError, match="only be started once"):
            await instance.start()
    finally:
        await instance.stop()
    with pytest.raises(RuntimeError, match="only be started once"):
        await instance.start()


async def test_stop_is_safe_without_start():
    instance = Computer._new_for_tests()
    await instance.stop()
    await instance.stop()
    with pytest.raises(RuntimeError, match="not running"):
        await instance.compute(_identity, "stopped")
    with pytest.raises(RuntimeError, match="only be started once"):
        await instance.start()


@pytest.mark.parametrize("function", ["_raise_control", "_raise_control_async"])
@pytest.mark.parametrize("kind", ["exit", "interrupt", "cancel"])
def test_child_control_exceptions_do_not_escape_parent_loop(function, kind):
    script = f'''
import asyncio
import multiprocessing
import os
from alira.shared import Computer
from tests.shared.test_computer import {function}

async def main():
    instance = Computer._new_for_tests()
    await instance.start()
    try:
        try:
            await instance.compute({function}, {kind!r})
        except RuntimeError as error:
            assert "Child computation raised" in str(error), str(error)
        else:
            raise AssertionError("Missing child failure")
        assert await instance.compute(os.getpid) != os.getpid()
    finally:
        await instance.stop()
    assert multiprocessing.active_children() == []
    print("parent survived and children joined")

if __name__ == "__main__":
    asyncio.run(main())
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "parent survived and children joined"


async def test_child_process_ignores_sigint():
    async with _running_computer() as instance:
        assert await instance.compute(_sigint_is_ignored)


async def test_queued_cancellation_does_not_strand_later_waiter(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release = tmp_path / "started", tmp_path / "release"
    async with _running_computer() as instance:
        running = asyncio.create_task(instance.compute(_wait_for_release, str(started), str(release)))
        try:
            await _wait_until(started.exists)
            first = asyncio.create_task(instance.compute(_identity, "cancelled"))
            later = asyncio.create_task(instance.compute(_identity, "later"))
            await asyncio.sleep(0)
            asyncio.get_running_loop().call_soon(first.cancel)
            release.touch()
            with pytest.raises(asyncio.CancelledError):
                await first
            async with asyncio.timeout(2):
                assert (await later)[1] == "later"
            await running
        finally:
            release.touch()


async def test_retry_joins_queue_after_already_waiting_job(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release, attempts = (str(tmp_path / name) for name in ("started", "release", "attempts"))
    async with _running_computer() as instance:
        retried = asyncio.create_task(instance.compute(_retry_once, started, release, attempts, max_retries=1))
        try:
            await _wait_until(Path(started).exists)
            other = asyncio.create_task(instance.compute(_record, attempts, "other"))
            await asyncio.sleep(0)
        finally:
            Path(release).touch()
        assert await other == "other"
        assert await retried == "retry"
        assert Path(attempts).read_text().splitlines() == ["attempt", "other", "retry"]


@pytest.mark.parametrize("max_retries", [0, 1, 2])
async def test_retry_limit_preserves_final_error(tmp_path, max_retries):
    attempts = tmp_path / "attempts"
    async with _running_computer() as instance:
        with pytest.raises(ValueError, match="counted failure"):
            await instance.compute(_count_and_fail, str(attempts), max_retries=max_retries)
    assert attempts.read_text().splitlines() == ["attempt"] * (max_retries + 1)


async def test_crashed_last_worker_retries_in_replacement_child(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    baseline = _child_pids()
    async with _running_computer() as instance:
        initial_pid, = _child_pids() - baseline
        recovered_pid = await instance.compute(_crash_once, str(tmp_path / "attempted"), max_retries=1)
        assert recovered_pid != initial_pid
        assert await instance.compute(os.getpid) == recovered_pid
    assert _child_pids() == baseline


@pytest.mark.parametrize("max_retries", [0, 1])
async def test_failed_process_start_cannot_run_rejected_job_later(
    tmp_path, monkeypatch, max_retries,
):
    started, release, record = (tmp_path / name for name in ("started", "release", "record"))
    async with _running_computer() as instance:
        busy = asyncio.create_task(instance.compute(_wait_for_release, str(started), str(release)))
        try:
            await _wait_until(started.exists)
            process_type = multiprocessing.get_context("spawn").Process
            original_start = process_type.start
            failures = []

            def fail_once(process):
                if not failures:
                    failures.append(True)
                    raise OSError("injected startup failure")
                return original_start(process)

            monkeypatch.setattr(process_type, "start", fail_once)
            if max_retries:
                assert await instance.compute(_record, str(record), "retried", max_retries=max_retries) == "retried"
            else:
                with pytest.raises(OSError, match="injected startup failure"):
                    await instance.compute(_record, str(record), "rejected")
            release.touch()
            await busy
            await instance.compute(_record, str(record), "later")
            expected = ["retried", "later"] if max_retries else ["later"]
            assert record.read_text().splitlines() == expected
        finally:
            release.touch()


@pytest.mark.parametrize("max_retries", [-1, True, 1.5, "1"])
async def test_invalid_retry_limit_is_rejected(max_retries):
    async with _running_computer() as instance:
        with pytest.raises(ValueError, match="max_retries"):
            await instance.compute(os.getpid, max_retries=max_retries)


@pytest.mark.parametrize("function", [_retry_argument, _async_retry_argument])
async def test_named_retry_argument_preserves_business_default(function):
    async with _running_computer() as instance:
        assert await instance.compute(function) == 2


@pytest.mark.parametrize("function", [_retry_argument, _async_retry_argument])
@pytest.mark.parametrize("value", [0, 2, "business value"])
async def test_named_retry_argument_is_forwarded_unchanged(function, value):
    async with _running_computer() as instance:
        assert await instance.compute(function, max_retries=value) == value


async def test_named_retry_argument_does_not_enable_pool_retries(tmp_path):
    attempts = tmp_path / "attempts"
    async with _running_computer() as instance:
        with pytest.raises(ValueError, match="business failure"):
            await instance.compute(_fail_with_retry_argument, str(attempts), max_retries=2)
    assert attempts.read_text().splitlines() == ["2"]


async def test_variadic_keywords_do_not_claim_pool_retry_setting():
    async with _running_computer() as instance:
        assert await instance.compute(_keyword_arguments, max_retries=2, value=3) == {"value": 3}


async def test_warm_worker_does_not_retain_last_result():
    async with _running_computer() as instance:
        result = await instance.compute(_make_payload)
        reference = weakref.ref(result)
        del result
        await asyncio.sleep(0)
        gc.collect()
        assert reference() is None


async def test_stop_during_startup_cannot_reenable_computation():
    instance = Computer._new_for_tests()
    baseline = _child_pids()
    starting = asyncio.create_task(instance.start())
    await asyncio.sleep(0)
    await instance.stop()
    with pytest.raises(RuntimeError, match="stopped during startup"):
        await starting
    with pytest.raises(RuntimeError, match="not running"):
        await instance.compute(os.getpid)
    assert _child_pids() == baseline


async def test_initial_startup_failure_joins_resources(monkeypatch):
    instance = Computer._new_for_tests()
    baseline = _child_pids()

    def fail_start(process):
        raise OSError("injected startup failure")

    monkeypatch.setattr(multiprocessing.get_context("spawn").Process, "start", fail_start)
    with pytest.raises(OSError, match="injected startup failure"):
        await instance.start()
    await instance.stop()
    assert _child_pids() == baseline


async def test_cancelled_startup_joins_warm_process():
    instance = Computer._new_for_tests()
    baseline = _child_pids()
    starting = asyncio.create_task(instance.start())
    await asyncio.sleep(0)
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    await instance.stop()
    assert _child_pids() == baseline


async def test_eager_task_factory_preserves_worker_registration():
    loop = asyncio.get_running_loop()
    original_factory = loop.get_task_factory()
    loop.set_task_factory(asyncio.eager_task_factory)
    try:
        async with _running_computer() as instance:
            assert (await instance.compute(_identity, "eager"))[1] == "eager"
    finally:
        loop.set_task_factory(original_factory)


@pytest.mark.parametrize("action", ["cancel", "stop"])
async def test_cancellation_or_stop_suppresses_retries(tmp_path, monkeypatch, action):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 1)
    started, release, attempts = (tmp_path / name for name in ("started", "release", "attempts"))
    instance = Computer._new_for_tests()
    await instance.start()
    task = asyncio.create_task(instance.compute(
        _fail_after_release, str(started), str(release), str(attempts), max_retries=3,
    ))
    try:
        await _wait_until(started.exists)
        if action == "cancel":
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            stopping = asyncio.create_task(instance.stop())
            await asyncio.sleep(0)
        release.touch()
        if action == "stop":
            with pytest.raises(ValueError, match="counted failure"):
                await task
            await stopping
    finally:
        release.touch()
        await instance.stop()
    assert attempts.read_text().splitlines() == ["attempt"]
