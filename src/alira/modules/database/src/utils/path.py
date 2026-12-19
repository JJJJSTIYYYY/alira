"""Filesystem path naming utilities."""

from pathlib import Path


def next_available_path(path: Path) -> Path:
    """Return an unused path, adding ``_<index>`` before the final extension.

    Args:
        path: Desired destination path, such as ``directory / "report.txt"``.

    Returns:
        The original path when unused, otherwise the first available numbered
        name: ``report_1.txt``, ``report_2.txt``, and so on. Names without an
        extension receive the numeric suffix at the end. Does not create or
        reserve the returned path.
    """
    candidate = path
    index = 1
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        index += 1
    return candidate
