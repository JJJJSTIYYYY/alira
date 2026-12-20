"""Skill package inspection and metadata extraction."""

import hashlib
import zipfile
from pathlib import Path

import yaml


def inspect_skill_package(package_path: Path) -> dict:
    """Validate SKILL.md and collect metadata for an already stored ZIP archive.

    Invalid archive content, UTF-8, frontmatter or metadata raises ValueError.
    Filesystem errors propagate as OSError; callers must not treat computation
    service failures as invalid package content.
    """
    try:
        with zipfile.ZipFile(package_path, "r") as zip_file:
            skill_md_path = next(
                (name for name in zip_file.namelist() if Path(name).name == "SKILL.md"),
                None,
            )
            if not skill_md_path:
                raise ValueError("SKILL.md is missing")
            skill_md = zip_file.read(skill_md_path).decode("utf-8")
    except (zipfile.BadZipFile, RuntimeError) as error:
        raise ValueError(f"Cannot read skill archive: {error}") from error

    if not skill_md.startswith("---"):
        raise ValueError("SKILL.md is missing YAML frontmatter")
    parts = skill_md.split("---", 2)
    if len(parts) < 3:
        raise ValueError("Invalid SKILL.md YAML frontmatter format")
    try:
        metadata = yaml.safe_load(parts[1]) or {}
    except yaml.YAMLError as error:
        raise ValueError("Invalid SKILL.md YAML frontmatter") from error
    if not isinstance(metadata, dict):
        raise ValueError("SKILL.md YAML frontmatter must be an object")

    missing_fields = [
        name for name in ("name", "description") if not metadata.get(name)
    ]
    if missing_fields:
        raise ValueError("Missing skill metadata: " + ", ".join(missing_fields))

    with package_path.open("rb") as package_file:
        package_sha256 = hashlib.file_digest(package_file, "sha256").hexdigest()
    return {
        "skill_name": str(metadata["name"]),
        "skill_description": str(metadata["description"]),
        "skill_version": str(metadata.get("version") or "0.0.1"),
        "package_size": package_path.stat().st_size,
        "package_sha256": package_sha256,
    }
