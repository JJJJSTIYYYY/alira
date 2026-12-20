"""Workspace uploads and skill-package storage."""

import asyncio
import shutil
from pathlib import Path
from uuid import uuid4

from alira.modules.database.src.helper.skill_package import (
    inspect_skill_package,
)
from alira.modules.database.src.services.base import query, service
from alira.modules.database.src.utils.path import next_available_path
from alira.shared.application.config import ALIRA_HOME
from alira.shared.computer import computer
from alira.shared.logger import logger


@service(name="files")
class FileService:
    """Copy workspace uploads and import skill archives without access checks."""

    @query
    async def upload_files(self, payload: dict) -> dict:
        """Copy selected files into the workspace.

        Args:
            payload: Required ``workspace`` directory path and ``file_path`` list
                of source file paths. No user identity or token is required.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            A list of dictionaries with ``file_name``, absolute ``saved_path`` and
            workspace-relative ``ws_saved_path``.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return {"success": True, "messages": await self._save_files(payload)}

    @query
    async def create_skills(self, payload: dict) -> dict:
        """Import skill archives without persisting database metadata.

        Args:
            payload: Required ``user_uid`` and ``file_path`` list of ZIP paths.
                user_uid selects the destination directory without checking for
                a registered account. Archives are moved there and inspected for
                SKILL.md. The caller owns authentication and access control.
                Inspection requires the shared Computer to be running. Invalid
                content is deleted; computation or filesystem failures preserve
                an archive that has already been moved to its destination.

        Returns:
            ``{"success": True, "code": 0, "messages": result}``, where result is
            A list of dictionaries with ``skill_id``, ``skill_name``,
            ``skill_description``, ``skill_version``, ``package_path``,
            ``package_size`` and ``package_sha256``. Invalid archives are removed.
            Failure: ``{"success": False, "code": int, "messages": str}``, using
            the standard database.utils.errors table. Business rejections instead
            return success=True with a nonzero code and a standard message.
        """
        return {"success": True, "messages": await self._import_skill_packages(payload)}

    async def _save_files(self, payload: dict) -> list[dict]:
        """Copy source files into the workspace; raise filesystem and payload errors."""
        source_paths: list[str] = payload["file_path"]
        workspace = Path(payload["workspace"]).expanduser().resolve()
        upload_dir = workspace / "user_upload"
        upload_dir.mkdir(parents=True, exist_ok=True)

        file_info: list[dict] = []
        for source_path in source_paths:
            source = Path(source_path).expanduser().resolve(strict=True)
            if not source.is_file():
                raise ValueError(f"Source path is not a file: {source}")

            destination = upload_dir / source.name
            await asyncio.to_thread(shutil.copy2, source, destination)
            file_info.append(
                {
                    "file_name": source.name,
                    "saved_path": str(destination),
                    "ws_saved_path": destination.relative_to(workspace).as_posix(),
                }
            )
            logger.info(f"Copied source={source} destination={destination}")

        return file_info

    async def _import_skill_packages(self, payload: dict) -> list[dict]:
        """Move and inspect skill archives, removing rejected packages before raising."""
        user_uid: str = payload["user_uid"]
        source_paths: list[str] = payload["file_path"]
        skills_dir = (
            (Path(ALIRA_HOME) / user_uid / "alira_skills").expanduser().resolve()
        )
        skills_dir.mkdir(parents=True, exist_ok=True)

        skills_info: list[dict] = []
        for source_path in source_paths:
            source = Path(source_path).expanduser().resolve(strict=True)
            if not source.is_file():
                raise ValueError(f"Source path is not a file: {source}")
            if source.suffix.lower() != ".zip":
                raise ValueError(f"Skill package must be a zip file: {source.name}")

            skill_id = uuid4().hex
            package_path = next_available_path(skills_dir / source.name)
            await asyncio.to_thread(shutil.move, str(source), str(package_path))
            try:
                package_info = await computer.compute(
                    inspect_skill_package, package_path
                )
            except ValueError as error:
                try:
                    package_path.unlink(missing_ok=True)
                except OSError as cleanup_error:
                    logger.warning(
                        f"Failed to delete invalid skill package "
                        f"path={package_path}: {cleanup_error}"
                    )
                raise ValueError(
                    f"Invalid skill package {source.name}: {error}"
                ) from error

            skills_info.append(
                {
                    "skill_id": skill_id,
                    "package_path": str(package_path),
                    **package_info,
                }
            )
            logger.info(
                f"Skill package saved user_uid={user_uid} skill_id={skill_id} "
                f"skill_name={package_info['skill_name']} package_path={package_path}"
            )

        return skills_info
