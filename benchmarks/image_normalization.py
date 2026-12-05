"""Time one direct compression followed by one Computer-dispatched compression.

Run: .venv/bin/python benchmarks/image_normalization.py
Only image metadata and timings are printed. Both calls resize and encode from
the source, using separate new output files. Pool startup and preparation of
common image formats are excluded. No image preview or Base64 payload is emitted.
"""

import argparse
import asyncio
import json
import os
import platform
import tempfile
import time
from io import BytesIO
from pathlib import Path

from PIL import Image

from alira.modules.agent.src.helper.image_helper import normalize_image
from alira.shared import computer


def prepare_backend() -> int:
    """Prepare common formats without importing every Pillow format plugin."""
    Image.preinit()
    return os.getpid()


def normalize_timed(path: Path, output: Path, normalize_to_px: int) -> tuple[bytes, int, int]:
    """Measure the existing compression inside whichever process executes it."""
    start = time.perf_counter_ns()
    data, _ = normalize_image(path, output, normalize_to_px)
    elapsed = time.perf_counter_ns() - start
    return data, elapsed, os.getpid()


async def main(args) -> None:
    path = args.image.resolve()
    with Image.open(path) as image:
        metadata = {
            "format": image.format, "width": image.width,
            "height": image.height, "mode": image.mode,
            "file_bytes": path.stat().st_size,
        }
    if max(metadata["width"], metadata["height"]) <= args.normalize_to_px:
        raise ValueError("The benchmark source must exceed normalize_to_px")
    if metadata["file_bytes"] > 15 * 1024 * 1024:
        raise OverflowError("Image file must not exceed 15 MiB")
    prepare_backend()
    startup_start = time.perf_counter_ns()
    try:
        await computer.start()
        worker_pid = await computer.compute(prepare_backend)
        startup_ns = time.perf_counter_ns() - startup_start
        with tempfile.TemporaryDirectory(prefix="alira-image-bench-") as folder:
            root = Path(folder)
            start = time.perf_counter_ns()
            direct, direct_work_ns, direct_pid = normalize_timed(
                path, root / "direct.png", args.normalize_to_px,
            )
            direct_ns = time.perf_counter_ns() - start

            start = time.perf_counter_ns()
            dispatched, child_work_ns, child_pid = await computer.compute(
                normalize_timed, path, root / "dispatched.png", args.normalize_to_px,
            )
            dispatched_ns = time.perf_counter_ns() - start

            assert direct == dispatched, "Compression output differs"
            assert direct_pid == os.getpid() and child_pid == worker_pid != direct_pid
            with Image.open(BytesIO(dispatched)) as image:
                output_metadata = {
                    "width": image.width, "height": image.height,
                    "format": image.format, "file_bytes": len(dispatched),
                }
    finally:
        await computer.stop()
    print(json.dumps({
        "python": platform.python_version(),
        "image": str(args.image), "input": metadata, "output": output_metadata,
        "normalize_to_px": args.normalize_to_px,
        "compression_calls": {"direct": 1, "computer": 1},
        "milliseconds": {
            "startup_and_backend_preparation_excluded": startup_ns / 1_000_000,
            "direct_total": direct_ns / 1_000_000,
            "direct_compression": direct_work_ns / 1_000_000,
            "computer_total": dispatched_ns / 1_000_000,
            "computer_child_compression": child_work_ns / 1_000_000,
            "computer_minus_direct": (dispatched_ns - direct_ns) / 1_000_000,
            "scheduling_and_ipc": (dispatched_ns - child_work_ns) / 1_000_000,
        },
        "notes": [
            "Runs direct once, then Computer once; both bypass normalized-image cache.",
            "Compression includes reading, resizing, PNG encoding and atomic file publication.",
            "Scheduling/IPC includes queuing, serialization, transport and result delivery.",
            "A single sample is sensitive to OS file caching and execution-time variation.",
        ],
    }, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", type=Path, default=Path("docs/image/alira-icon.png"))
    parser.add_argument("--normalize-to-px", type=int, default=512)
    args = parser.parse_args()
    if args.normalize_to_px <= 0:
        parser.error("normalize-to-px must be positive")
    asyncio.run(main(args))
