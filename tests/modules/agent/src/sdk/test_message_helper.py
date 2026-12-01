"""Local image loading preserves sizing rules and reuses unchanged files."""

import base64
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from alira.modules.agent.src.core.helper.message_helper import load_image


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
def test_load_image_dimensions(tmp_path, dimensions, threshold, expected):
    path = tmp_path / "image.png"
    Image.new("RGBA", dimensions, (10, 20, 30, 128)).save(path)
    original = path.read_bytes()

    data = base64.b64decode(load_image(path, threshold), validate=True)

    with Image.open(BytesIO(data)) as image:
        assert image.size == expected
        assert image.mode == "RGBA"
    assert path.read_bytes() == original
    if dimensions == expected:
        assert data == original


def test_load_image_reuses_output_and_refreshes_changed_files(tmp_path, monkeypatch):
    path = tmp_path / "image.png"
    Image.new("RGB", (1024, 512), "red").save(path)
    reads = []
    read_bytes = Path.read_bytes

    def track_read(file):
        reads.append(file)
        return read_bytes(file)

    monkeypatch.setattr(Path, "read_bytes", track_read)
    first = load_image(path)
    assert load_image(str(path.parent / "." / path.name)) == first
    assert len(reads) == 1

    # A different threshold must not reuse the previously resized result.
    unscaled = load_image(path, 2048)
    with Image.open(BytesIO(base64.b64decode(unscaled))) as image:
        assert image.size == (1024, 512)
    assert len(reads) == 2

    Image.new("RGB", (100, 50), "blue").save(path)
    updated = load_image(path)
    assert updated != first
    with Image.open(BytesIO(base64.b64decode(updated))) as image:
        assert image.size == (100, 50)
    assert len(reads) == 3


@pytest.mark.parametrize("threshold", [0, -1])
def test_load_image_rejects_nonpositive_threshold(tmp_path, threshold):
    with pytest.raises(ValueError, match="normalize_to_px"):
        load_image(tmp_path / "image.png", threshold)


def test_load_image_propagates_file_errors(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_image(tmp_path / "missing.png")


def test_load_image_accepts_file_at_size_limit(tmp_path):
    path = tmp_path / "image.png"
    Image.new("RGB", (1, 1)).save(path)
    with path.open("r+b") as file:
        file.truncate(15 * 1024 * 1024)

    data = base64.b64decode(load_image(path), validate=True)
    assert len(data) == 15 * 1024 * 1024
    with Image.open(BytesIO(data)) as image:
        assert image.size == (1, 1)


def test_load_image_rejects_oversized_file_before_reading(tmp_path, monkeypatch):
    path = tmp_path / "image.png"
    Image.new("RGB", (1, 1)).save(path)
    load_image(path)
    with path.open("r+b") as file:
        file.truncate(15 * 1024 * 1024 + 1)

    def unexpected_read(file):
        pytest.fail("Oversized images must be rejected before reading")

    monkeypatch.setattr(Path, "read_bytes", unexpected_read)
    with pytest.raises(OverflowError, match="15 MiB"):
        load_image(path)
