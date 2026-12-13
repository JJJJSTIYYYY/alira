"""Local image loading preserves sizing rules and reuses unchanged files."""

import asyncio
import base64
import os
import subprocess
import sys
from io import BytesIO

import pytest
import pytest_asyncio
from my_llm import ImageSource
from PIL import Image

from alira.modules.agent.src.helper import image_helper
from alira.modules.agent.src.helper.image_helper import load_image
from alira.shared.application import config
from alira.shared.computer import Computer


def _image_payload(image: ImageSource) -> tuple:
    """Compare encoded content independently of changing source access times."""
    return image.type, image.media_type, image.data


@pytest_asyncio.fixture(autouse=True)
async def image_computer(monkeypatch):
    monkeypatch.setattr(config, "COMPUTER_POOL_SIZE", 2)
    instance = Computer._new_for_tests()
    monkeypatch.setattr(image_helper, "computer", instance)
    try:
        await instance.start()
        yield instance
    finally:
        await instance.stop()


@pytest.fixture(autouse=True)
def normalized_directory(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "ALIRA_HOME_TMP", str(tmp_path / "tmp"))
    return tmp_path / "tmp" / "normalized_image"


@pytest.mark.parametrize("dimensions,threshold,expected", [
    ((1024, 512), 512, (512, 256)),
    ((512, 1024), 512, (256, 512)),
    ((320, 160), 512, (320, 160)),
    ((512, 256), 512, (512, 256)),
    ((800, 400), 1024, (800, 400)),
    ((1024, 512), 1024, (1024, 512)),
    ((1200, 600), 1024, (1024, 512)),
    ((600, 1200), 1024, (512, 1024)),
    ((320, 160), 128, (128, 64)),
    ((160, 320), 128, (64, 128)),
    ((64, 32), 128, (64, 32)),
    ((128, 64), 128, (128, 64)),
    ((2048, 1), 512, (512, 1)),
])
async def test_load_image_dimensions(tmp_path, dimensions, threshold, expected):
    path = tmp_path / "image.png"
    Image.new("RGBA", dimensions, (10, 20, 30, 128)).save(path)
    original = path.read_bytes()

    result = await load_image(path, threshold)
    assert isinstance(result, ImageSource)
    assert result.type == "base64"
    assert result.media_type == "image/png"
    source_stat = path.stat()
    assert result.metadata.st_ino == source_stat.st_ino
    assert result.metadata.st_size == source_stat.st_size
    assert result.metadata.st_mtime_ns == source_stat.st_mtime_ns
    data = base64.b64decode(result.data, validate=True)

    with Image.open(BytesIO(data)) as image:
        assert image.size == expected
        assert image.mode == "RGBA"
    assert path.read_bytes() == original
    if dimensions == expected:
        assert data == original


@pytest.mark.parametrize("threshold,expected_media_type", [(512, "image/jpeg"), (32, "image/png")])
async def test_load_image_media_type_matches_encoded_bytes(tmp_path, threshold, expected_media_type):
    # The format comes from the decoded image, even when the extension differs.
    path = tmp_path / "image.png"
    Image.new("RGB", (64, 32)).save(path, format="JPEG")
    result = await load_image(path, threshold)
    assert result.media_type == expected_media_type
    with Image.open(BytesIO(base64.b64decode(result.data))) as image:
        assert Image.MIME[image.format] == result.media_type
    assert _image_payload(await load_image(path, threshold)) == _image_payload(result)


async def test_load_image_reuses_output_and_refreshes_changed_files(
    tmp_path, normalized_directory,
):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512), "red").save(path)
    first = await load_image(path)
    cached, = normalized_directory.iterdir()
    assert cached.read_bytes() == base64.b64decode(first.data)
    cached_stat = cached.stat()
    # Reading a source may update atime; that must not invalidate its cached image.
    os.utime(path, ns=(first.metadata.st_atime_ns + 1_000_000_000, first.metadata.st_mtime_ns))
    repeated = await load_image(str(path.parent / "." / path.name))
    assert _image_payload(repeated) == _image_payload(first)
    assert repeated.metadata.st_atime_ns != first.metadata.st_atime_ns
    assert list(normalized_directory.iterdir()) == [cached]
    assert cached.stat().st_mtime_ns == cached_stat.st_mtime_ns

    # A different threshold must not reuse the previously resized result.
    unscaled = await load_image(path, 2048)
    with Image.open(BytesIO(base64.b64decode(unscaled.data))) as image:
        assert image.size == (1024, 512)

    Image.new("RGB", (100, 50), "blue").save(path)
    updated = await load_image(path)
    assert updated.data != first.data
    with Image.open(BytesIO(base64.b64decode(updated.data))) as image:
        assert image.size == (100, 50)


async def test_load_image_cache_hit_uses_cached_bytes(tmp_path, normalized_directory):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512)).save(path)
    await load_image(path)
    cached, = normalized_directory.iterdir()
    Image.new("RGB", (512, 256), "blue").save(cached)
    expected = cached.read_bytes()
    assert base64.b64decode((await load_image(path)).data) == expected


async def test_load_image_does_not_cache_small_images(tmp_path, normalized_directory):
    path = tmp_path / "image.png"
    Image.new("RGB", (32, 16)).save(path)
    assert base64.b64decode((await load_image(path)).data) == path.read_bytes()
    assert not normalized_directory.exists()


async def test_load_image_rebuilds_deleted_cache(tmp_path, normalized_directory):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512)).save(path)
    expected = await load_image(path)
    cached, = normalized_directory.iterdir()
    cached.unlink()

    assert _image_payload(await load_image(path)) == _image_payload(expected)
    assert cached.read_bytes() == base64.b64decode(expected.data)


async def test_load_image_caches_each_normalization_size(tmp_path, normalized_directory):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512)).save(path)
    for threshold in (512, 256):
        data = base64.b64decode((await load_image(path, threshold)).data)
        with Image.open(BytesIO(data)) as image:
            assert image.size == (threshold, threshold // 2)
    assert len(list(normalized_directory.glob("*.png"))) == 2


async def test_load_image_concurrent_calls_publish_complete_cache(tmp_path, normalized_directory):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512)).save(path)
    results = await asyncio.gather(*(load_image(path) for _ in range(4)))
    assert all(_image_payload(result) == _image_payload(results[0]) for result in results)
    cached, = normalized_directory.iterdir()
    assert cached.read_bytes() == base64.b64decode(results[0].data)


@pytest.mark.parametrize("threshold", [0, -1])
async def test_load_image_rejects_nonpositive_threshold(tmp_path, threshold):
    with pytest.raises(ValueError, match="normalize_to_px"):
        await load_image(tmp_path / "image.png", threshold)


async def test_load_image_propagates_file_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        await load_image(tmp_path / "missing.png")


async def test_load_image_accepts_file_at_size_limit(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (1, 1)).save(path)
    with path.open("r+b") as file:
        file.truncate(15 * 1024 * 1024)

    data = base64.b64decode((await load_image(path)).data, validate=True)
    assert len(data) == 15 * 1024 * 1024
    with Image.open(BytesIO(data)) as image:
        assert image.size == (1, 1)


async def test_load_image_rejects_oversized_file_before_decoding(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (1, 1)).save(path)
    await load_image(path)
    with path.open("r+b") as file:
        file.truncate(15 * 1024 * 1024 + 1)

    with path.open("r+b") as file:
        file.write(b"invalid image header")
    with pytest.raises(OverflowError, match="15 MiB"):
        await load_image(path)


async def test_load_image_processing_and_encoding_run_outside_parent(tmp_path, monkeypatch):
    path = tmp_path / "image.png"
    Image.new("RGBA", (1024, 512)).save(path)

    def unexpected_parent_processing(*args, **kwargs):
        pytest.fail("Image processing and Base64 encoding must run in a child")

    monkeypatch.setattr(Image.Image, "thumbnail", unexpected_parent_processing)
    monkeypatch.setattr(base64, "b64encode", unexpected_parent_processing)
    data = base64.b64decode((await load_image(path)).data, validate=True)
    with Image.open(BytesIO(data)) as image:
        assert image.size == (512, 256)


async def test_load_image_requires_running_computer(tmp_path, image_computer):
    await image_computer.stop()
    with pytest.raises(RuntimeError, match="not running"):
        await load_image(tmp_path / "image.png")


async def test_worker_image_helpers_do_not_import_message_models():
    script = '''
import sys
from alira.modules.agent.src.helper.image_helper import load_image_data, normalize_image
assert callable(load_image_data) and callable(normalize_image)
assert "alira.modules.agent.src.shared.model.message" not in sys.modules
assert "my_llm" not in sys.modules
assert "PIL" not in sys.modules
'''
    result = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
