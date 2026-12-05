"""Agent image input normalization and disk-cache helpers."""

import base64
from hashlib import sha256
from io import BytesIO
from os import stat_result
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import TYPE_CHECKING

from alira.shared.application import config
from alira.shared.computer import computer

# Image workers import this module; defer my_llm loading until load_image runs in the parent.
if TYPE_CHECKING:
    from my_llm import ImageSource


async def load_image(path: Path | str, normalize_to_px: int = 512) -> "ImageSource":
    """Load an image in Computer and return a MyLLM ImageSource.

    Args:
        path: Image file to read, at most 15 MiB (15 * 1024 * 1024 bytes).
            Equivalent resolved paths share disk-cached results.
        normalize_to_px: Positive size threshold. If either dimension exceeds
            it, reduce the longest edge to normalize_to_px pixels, preserving
            aspect ratio. Images at or below this threshold are never enlarged.

    Returns:
        A base64 ImageSource with ASCII data (without a data URL prefix), the
        encoded image's media type and the original source file's stat metadata.

    Resized images are encoded as PNG; otherwise the original bytes are used.
    Normalized PNG files are cached in ALIRA_HOME_TMP / "normalized_image",
    keyed by resolved path, modification time, file size and threshold. Cache
    hits read only that PNG and encode it as Base64. Small images are read
    directly without writing a cache file. No image data or Base64 results are
    retained in memory between calls. Normalized files are published atomically.
    File changes select a new cache entry; old entries remain until the temporary
    directory is cleaned. Animated images use their first frame when resized.
    File, cache I/O and Pillow decoding errors propagate.
    The global computer must already be started by the kernel lifecycle. File
    reads, cache access, resizing and Base64 encoding run in a child process.
    The caller's cache directory is passed explicitly to that process.

    Raises:
        ValueError: If normalize_to_px is not positive.
        OverflowError: If the file exceeds 15 MiB.
        RuntimeError: If computer is not ready or is stopping/stopped.
        asyncio.CancelledError: The caller was cancelled. Queued work is removed;
            a running operation can finish and publish its cache file.
    """
    if normalize_to_px <= 0:
        raise ValueError("normalize_to_px must be positive")
    from my_llm import ImageSource

    data, media_type, metadata = await computer.compute(
        load_image_data, Path(path).absolute(), normalize_to_px,
        Path(config.ALIRA_HOME_TMP).absolute() / "normalized_image",
    )
    return ImageSource(type="base64", data=data, media_type=media_type, metadata=metadata)


def load_image_data(
    path: Path, normalize_to_px: int, cache_directory: Path
) -> tuple[str, str, stat_result]:
    """Return ASCII Base64, media type and source stat, reusing normalized files.

    Args:
        path: Source image, limited to 15 MiB before its bytes are read.
        normalize_to_px: Positive longest-edge limit, validated by the caller.
        cache_directory: Caller-owned cache location, created when resizing.

    Cache keys include the resolved path, modification time, size and limit.
    Hits read the cached PNG without importing Pillow. Misses call normalize_image.
    No image data is retained between calls. File, decoding and cache errors
    propagate; files exceeding 15 MiB raise OverflowError. This synchronous helper
    has no application configuration or lifecycle dependencies.
    """
    resolved = path.resolve()
    stat = resolved.stat()
    if stat.st_size > 15 * 1024 * 1024:
        raise OverflowError("Image file must not exceed 15 MiB")
    identity = f"{resolved}\0{stat.st_mtime_ns}\0{stat.st_size}\0{normalize_to_px}"
    cache_path = cache_directory / f"{sha256(identity.encode('utf-8')).hexdigest()}.png"
    if cache_path.is_file():
        data = cache_path.read_bytes()
        media_type = "image/png"
    else:
        data, media_type = normalize_image(resolved, cache_path, normalize_to_px)
    return base64.b64encode(data).decode("ascii"), media_type, stat


def normalize_image(path: Path, cache_path: Path, normalize_to_px: int) -> tuple[bytes, str]:
    """Return image bytes and media type, atomically caching resized PNGs.

    Args:
        path: Source file to decode using Pillow's format handlers on demand.
        cache_path: Destination for a complete resized PNG; parent directories
            are created as needed. Existing files are replaced atomically.
        normalize_to_px: Positive limit, validated by the caller. Reduce the
            longest edge to this limit while preserving aspect ratio. Never enlarge.

    Unscaled images return original bytes and write no cache file. Resized animated
    images use their first frame. Pillow is imported on first use; this module
    does not initialize its full plugin registry. File and encoding errors propagate.
    """
    from PIL import Image

    with path.open("rb") as source:
        with Image.open(source) as image:
            if max(image.size) <= normalize_to_px:
                source.seek(0)
                return source.read(), Image.MIME[image.format]
            image.thumbnail((normalize_to_px, normalize_to_px), Image.Resampling.LANCZOS)
            with BytesIO() as output:
                image.save(output, format="PNG")
                data = output.getvalue()
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=cache_path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.close()
            temporary.replace(cache_path)
        finally:
            temporary.unlink(missing_ok=True)
    return data, "image/png"
