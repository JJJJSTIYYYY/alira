"""Measure equal work through a warm Computer pool, including idle-worker overhead.

Run: .venv/bin/python benchmarks/computer.py --jobs 800 --rounds 3
--module can select an importable source snapshot for before/after comparisons.
Startup and warming all workers are excluded; every returned value is checked.
"""

import argparse
import asyncio
import importlib
import json
import platform
import statistics
import sys
import tempfile
import time
from pathlib import Path

from alira.shared.application import config


def echo(value):
    return value


async def async_echo(value):
    await asyncio.sleep(0)
    return value


def cpu_work(count):
    return sum(index * index for index in range(count))


def warm_worker(marker, release):
    Path(marker).touch()
    deadline = time.monotonic() + 20
    while not Path(release).exists():
        if time.monotonic() > deadline:
            raise TimeoutError("Warmup barrier timed out")
        time.sleep(0.005)


async def measure(computer, mode, jobs, concurrency):
    function, value = {
        "serial_sync": (echo, 42),
        "serial_async": (async_echo, 42),
        "sparse_sync": (echo, 42),
        "parallel_sync": (echo, 42),
        "payload_64k": (echo, b"x" * 65536),
        "cpu": (cpu_work, 20000),
    }[mode]
    expected = cpu_work(value) if mode == "cpu" else value
    elapsed = 0.0
    cpu_start = time.process_time()
    for offset in range(0, jobs, concurrency):
        start = time.perf_counter()
        if concurrency == 1:
            assert await computer.compute(function, value) == expected
        else:
            results = await asyncio.gather(*(
                computer.compute(function, value)
                for _ in range(min(concurrency, jobs - offset))
            ))
            assert all(result == expected for result in results)
        elapsed += time.perf_counter() - start
        if mode == "sparse_sync":
            await asyncio.sleep(0.001)
    return elapsed * 1_000_000 / jobs, (time.process_time() - cpu_start) * 1_000_000 / jobs


async def main(args):
    module = importlib.import_module(args.module)
    config.COMPUTER_POOL_SIZE = args.pool_size
    config.COMPUTER_KEEP_ALIVE_MS = 60000
    computer = module.Computer._new_for_tests()
    modes = {
        "serial_sync": 1,
        "serial_async": 1,
        "sparse_sync": 1,
        "parallel_sync": 32,
        "payload_64k": 32,
        "cpu": 32,
    }
    samples = {mode: [] for mode in modes}
    try:
        await computer.start()
        with tempfile.TemporaryDirectory(prefix="alira-computer-bench-") as folder:
            release = Path(folder) / "release"
            markers = [Path(folder) / str(index) for index in range(args.pool_size)]
            warmups = [asyncio.create_task(computer.compute(warm_worker, str(path), str(release)))
                       for path in markers]
            try:
                async with asyncio.timeout(20):
                    while not all(path.exists() for path in markers):
                        await asyncio.sleep(0.01)
            finally:
                release.touch()
                await asyncio.gather(*warmups)
        for mode, concurrency in modes.items():
            await measure(computer, mode, min(args.jobs, 32), concurrency)
        for repeat in range(args.rounds):
            order = list(modes) if repeat % 2 == 0 else list(reversed(modes))
            for mode in order:
                samples[mode].append(await measure(computer, mode, args.jobs, modes[mode]))

        # Count Python tasks separately so instrumentation does not affect timings.
        loop = asyncio.get_running_loop()
        original_factory = loop.get_task_factory()
        original_create_future = loop.create_future
        original_call_at = loop.call_at
        created = 0
        futures = 0
        timers = 0

        def count_tasks(loop, coroutine, **kwargs):
            nonlocal created
            created += 1
            return asyncio.Task(coroutine, loop=loop, **kwargs)

        def count_futures():
            nonlocal futures
            futures += 1
            return original_create_future()

        def count_timers(*args, **kwargs):
            nonlocal timers
            timers += 1
            return original_call_at(*args, **kwargs)

        loop.set_task_factory(count_tasks)
        loop.create_future = count_futures
        loop.call_at = count_timers
        try:
            await measure(computer, "serial_sync", 100, 1)
        finally:
            loop.set_task_factory(original_factory)
            loop.create_future = original_create_future
            loop.call_at = original_call_at
        job = module._Job(echo, (), {}, loop.create_future(), 0)
        job_bytes = sys.getsizeof(job) + (sys.getsizeof(job.__dict__) if hasattr(job, "__dict__") else 0)
    finally:
        await computer.stop()
    print(json.dumps({
        "python": platform.python_version(), "platform": platform.platform(),
        "module": args.module, "pool_size": args.pool_size,
        "jobs": args.jobs, "rounds": args.rounds,
        "us_per_job": {
            mode: {"median": round(statistics.median(value[0] for value in values), 3),
                   "min": round(min(value[0] for value in values), 3),
                   "max": round(max(value[0] for value in values), 3),
                   "parent_cpu_median": round(statistics.median(value[1] for value in values), 3)}
            for mode, values in samples.items()
        },
        "python_tasks_per_100_serial_jobs": created,
        "futures_per_100_serial_jobs": futures,
        "timers_per_100_serial_jobs": timers,
        "job_record_bytes_excluding_referents": job_bytes,
    }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=800)
    parser.add_argument("--rounds", type=int, default=3)
    parser.add_argument("--pool-size", type=int, default=4)
    parser.add_argument("--module", default="alira.shared.computer")
    args = parser.parse_args()
    if min(args.jobs, args.rounds, args.pool_size) <= 0:
        parser.error("jobs, rounds and pool-size must be positive")
    asyncio.run(main(args))
