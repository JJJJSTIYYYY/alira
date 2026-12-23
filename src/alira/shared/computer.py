"""Demand-driven child processes with FIFO scheduling and one warm worker."""

import asyncio
import inspect
import multiprocessing
import os
import signal
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from typing import Any, ClassVar, Self, TypeVar

from alira.shared.application import config
from alira.shared.logger import logger

R = TypeVar("R")


async def _await_result(result: Awaitable[R]) -> R:
    return await result


def _ignore_sigint() -> None:
    """Leave terminal interrupt handling to the parent process."""
    signal.signal(signal.SIGINT, signal.SIG_IGN)


def _invoke(
    function: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any],
) -> Any:
    """Keep child control exceptions from reaching the parent's asyncio tasks."""
    try:
        result = function(*args, **kwargs)
        if inspect.isawaitable(result):
            return asyncio.run(_await_result(result))
        return result
    except Exception:
        raise
    except BaseException as exc:
        raise RuntimeError(f"Child computation raised {type(exc).__name__}: {exc}") from exc


@dataclass(slots=True)
class _Job:
    function: Callable[..., Any]
    args: tuple[Any, ...]
    kwargs: dict[str, Any]
    future: asyncio.Future[Any]
    retries: int


class Computer:
    """Process-wide computation service owned by the kernel lifecycle.

    start() validates COMPUTER.pool_size (default 4) and COMPUTER.keep_alive_ms
    (default 60000), then waits for one spawned process to be ready. The last
    usable worker stays alive; extra workers expire after the configured idle
    time. A crashed last worker is replaced. Process startup failures propagate
    to waiting calls; an unavailable OS resource cannot guarantee a warm worker.

    All calls and retries join the same FIFO queue. Each child runs one job at a
    time, up to pool_size children including those being started or joined.
    Functions, arguments, results and exceptions must support pickle. Use
    importable functions rather than lambdas, closures or coroutine objects.
    Async callables run on a fresh child event loop. Child control exceptions
    such as SystemExit, KeyboardInterrupt and CancelledError become RuntimeError;
    ordinary exceptions retain their types. Worker crashes raise BrokenProcessPool.

    Use the global computer singleton, registered by kernel.initialize() with
    auto_init. Repeated Computer() construction preserves state. compute() is
    available after start() finishes and until stop() begins, from any running
    event loop. Calls from other threads are submitted to the loop that started
    the service; start() and stop() remain owned by that loop.
    Imports start no processes or tasks. The service cannot restart after stop().
    Executable entry points must guard startup with ``if __name__ == "__main__":``.

    Example::

        from alira.shared import computer

        # Inside a running Alira application:
        result = await computer.compute(sum, [1, 2, 3], max_retries=1)
    """

    _instance: ClassVar[Self | None] = None

    def __new__(cls) -> Self:
        """Return the singleton without replacing its live resources."""
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self) -> None:
        """Initialize lifecycle state once without scheduling work."""
        if getattr(self, "_initialized", False):
            return
        self._queue: OrderedDict[asyncio.Future[Any], _Job] = OrderedDict()
        self._waiting: dict[asyncio.Future[None], None] = {}
        self._workers: set[asyncio.Task[None]] = set()
        self._retiring: set[asyncio.Task[None]] = set()
        self._busy = 0
        self._started = False
        self._ready = False
        self._closed = True
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_task: asyncio.Task[None] | None = None
        self._initialized = True

    @classmethod
    def _new_for_tests(cls) -> Self:
        """Create isolated state without replacing the production singleton."""
        instance = object.__new__(cls)
        instance.__init__()
        return instance

    async def start(self) -> None:
        """Validate settings and wait for the initial warm process to be ready.

        The current event loop becomes the service owner. Keep it running and
        call stop() on it; compute() may subsequently be awaited from other loops.

        Raises:
            RuntimeError: Startup or stop was already attempted.
            ValueError: pool_size is not a positive integer or keep_alive_ms is
                not a nonnegative integer.
            Exception: Initial worker startup failed; acquired resources are joined.
            asyncio.CancelledError: Startup was cancelled; cleanup is awaited.
        """
        if self._started or self._stop_task is not None:
            raise RuntimeError("Computer can only be started once")
        pool_size = config.COMPUTER_POOL_SIZE
        keep_alive_ms = config.COMPUTER_KEEP_ALIVE_MS
        if type(pool_size) is not int or pool_size <= 0:
            raise ValueError("COMPUTER.pool_size must be a positive integer")
        if type(keep_alive_ms) is not int or keep_alive_ms < 0:
            raise ValueError("COMPUTER.keep_alive_ms must be a nonnegative integer")
        self._pool_size = pool_size
        self._keep_alive = keep_alive_ms / 1000
        self._started = True
        self._closed = False
        self._loop = asyncio.get_running_loop()
        ready = self._loop.create_future()
        self._spawn(ready)
        try:
            await asyncio.shield(ready)
            if self._closed:
                raise RuntimeError("Computer stopped during startup")
        except BaseException:
            await self.stop()
            # Retrieve a startup failure even if the caller cancelled its wait.
            if not ready.cancelled():
                ready.exception()
            raise
        self._ready = True

    async def compute(
        self, function: Callable[..., R | Awaitable[R]], /,
        *args: Any, **kwargs: Any,
    ) -> R:
        """Run a sync or async callable in a child and return its result.

        Args:
            function: Importable, pickle-compatible callable invoked in the child.
            *args: Positional arguments forwarded to function.
            **kwargs: Keywords forwarded to function. If function explicitly
                declares a keyword-capable max_retries parameter, that keyword is
                forwarded unchanged and the pool uses zero retries. Omitting it
                preserves the function's own default. Otherwise max_retries is
                consumed as the pool's nonnegative retry limit, defaulting to zero.
                A callable accepting only **kwargs does not explicitly declare it;
                unavailable signatures also use the pool retry interpretation.

        Pool retries join the FIFO queue's tail without preempting other jobs.
        Computation, serialization and startup failures can be retried; the last
        error propagates after exhaustion. Attempts may have produced side effects.

        May be awaited from another thread's event loop after startup. Submission
        is marshalled to the service's owning loop; its queue, limits and retries
        are shared with local callers. Results and exceptions return to the
        caller's loop. The owning loop must stay running until stop() completes.
        Keep mutable arguments stable until the call completes; submission does
        not snapshot them before the process executor serializes them.

        Raises:
            ValueError: The pool's max_retries is not a nonnegative integer.
            RuntimeError: The service is not ready or is stopping/stopped.
            Exception: Attempts were exhausted; the final computation error is raised.
            asyncio.CancelledError: The caller was cancelled. Queued work is removed;
                running work retains its slot until completion, with no more retries.

        Cancellation from another loop is forwarded to the owning loop, which
        removes queued work or abandons a running result without retrying it.
        Forwarding cancellation does not wait for running child work to finish.
        Closing rejects queued work and suppresses retries. Running computations
        finish normally before their children are joined. No results are cached.
        """
        if not self._ready:
            raise RuntimeError("Computer is not running")
        loop = asyncio.get_running_loop()
        if loop is not self._loop:
            request = self.compute(function, *args, **kwargs)
            try:
                submitted = asyncio.run_coroutine_threadsafe(request, self._loop)
            except RuntimeError:
                request.close()
                raise
            return await asyncio.wrap_future(submitted)

        max_retries = 0
        if "max_retries" in kwargs:
            try:
                parameter = inspect.signature(function).parameters.get("max_retries")
            except (TypeError, ValueError):
                # Some builtins have no inspectable signature.
                parameter = None
            if parameter is None or parameter.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY,
            ):
                max_retries = kwargs.pop("max_retries")
        if type(max_retries) is not int or max_retries < 0:
            raise ValueError("max_retries must be a nonnegative integer")
        future = loop.create_future()
        self._enqueue(_Job(function, args, kwargs, future, max_retries))
        try:
            return await asyncio.shield(future)
        except asyncio.CancelledError:
            self._queue.pop(future, None)
            future.cancel()
            if not future.cancelled():
                future.exception()
            raise

    def _enqueue(self, job: _Job) -> None:
        self._queue[job.future] = job
        self._wake_workers()
        self._schedule()

    def _wake_workers(self, count: int = 1) -> None:
        while count and self._waiting:
            # Reuse the most recently idle process; spare workers can expire.
            waiter, _ = self._waiting.popitem()
            if not waiter.done():
                waiter.set_result(None)
                count -= 1

    def _schedule(self, *, keep_one: bool = True) -> None:
        if self._closed:
            return
        usable = len(self._workers) - len(self._retiring)
        available = usable - self._busy
        demand = max(len(self._queue), int(keep_one and usable == 0))
        while len(self._workers) < self._pool_size and available < demand:
            self._spawn()
            available += 1

    def _spawn(self, ready: asyncio.Future[None] | None = None) -> None:
        task = asyncio.create_task(self._worker(ready))
        self._workers.add(task)
        task.add_done_callback(self._worker_done)

    async def _next_job(self) -> _Job | None:
        while not self._closed:
            if self._queue:
                _, job = self._queue.popitem(last=False)
                return job
            waiter = asyncio.get_running_loop().create_future()
            self._waiting[waiter] = None
            try:
                if len(self._workers) - len(self._retiring) == 1:
                    await waiter
                else:
                    async with asyncio.timeout(self._keep_alive):
                        await waiter
            except TimeoutError:
                if not self._queue and len(self._workers) - len(self._retiring) > 1:
                    self._retiring.add(asyncio.current_task())
                    return None
            finally:
                self._waiting.pop(waiter, None)
        return None

    async def _worker(self, ready: asyncio.Future[None] | None) -> None:
        # Register the task before touching pool state, including with eager tasks.
        await asyncio.sleep(0)
        executor = None
        startup_failed = False
        try:
            try:
                executor = ProcessPoolExecutor(
                    max_workers=1, mp_context=multiprocessing.get_context("spawn"),
                    initializer=_ignore_sigint,
                )
                # Never put user work in an executor whose startup may still fail.
                await asyncio.wrap_future(executor.submit(os.getpid))
            except Exception as exc:
                startup_failed = True
                if ready is not None:
                    ready.set_exception(exc)
                elif self._queue:
                    _, job = self._queue.popitem(last=False)
                    self._failed(job, exc)
                else:
                    logger.exception("Computer worker startup failed")
                return
            if ready is not None:
                ready.set_result(None)
            while (job := await self._next_job()) is not None:
                self._busy += 1
                try:
                    broken = await self._execute(executor, job)
                finally:
                    self._busy -= 1
                    del job
                if broken:
                    break
                self._schedule()
        finally:
            task = asyncio.current_task()
            self._retiring.add(task)
            try:
                if executor is not None:
                    await asyncio.to_thread(executor.shutdown, wait=True, cancel_futures=True)
            finally:
                self._retiring.remove(task)
                self._workers.remove(task)
                self._schedule(keep_one=not startup_failed)

    async def _execute(self, executor: ProcessPoolExecutor, job: _Job) -> bool:
        broken = False
        try:
            try:
                submitted = executor.submit(_invoke, job.function, job.args, job.kwargs)
            except Exception:
                broken = True
                raise
            try:
                result = await asyncio.wrap_future(submitted)
            except BrokenProcessPool:
                broken = True
                raise
        except Exception as exc:
            self._failed(job, exc)
        else:
            if not job.future.done():
                job.future.set_result(result)
        return broken

    def _failed(self, job: _Job, error: Exception) -> None:
        if job.future.done():
            return
        if job.retries and not self._closed:
            job.retries -= 1
            self._queue[job.future] = job
            self._wake_workers()
        else:
            job.future.set_exception(error)

    def _worker_done(self, task: asyncio.Task[None]) -> None:
        if not task.cancelled() and (error := task.exception()) is not None:
            logger.error(f"Computer worker cleanup failed: {error}")

    async def stop(self) -> None:
        """Reject queued/new work and await running jobs and every process exit.

        Call on the event loop that started this service.
        Queued callers receive RuntimeError; running jobs finish without retries.
        Cancelling this wait does not cancel cleanup, which later stop() calls
        can await. Safe before start() or after a failed start. Stop is permanent.
        """
        if self._stop_task is None:
            self._ready = False
            self._closed = True
            for job in self._queue.values():
                job.future.set_exception(RuntimeError("Computer is not running"))
            self._queue.clear()
            self._wake_workers(len(self._waiting))
            self._stop_task = asyncio.create_task(self._stop())
        await asyncio.shield(self._stop_task)

    async def _stop(self) -> None:
        results = await asyncio.gather(*self._workers, return_exceptions=True)
        for result in results:
            if isinstance(result, BaseException):
                raise result


computer = Computer()
