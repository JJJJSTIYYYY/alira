import asyncio
import hashlib
import os
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from alira.modules.database.src.services.files import FileService
from alira.modules.database.src.services.files import service as file_module
from tests.modules.database.computation_support import blocked_inspection, wait_for_file


@pytest.fixture
def file_service():
    return FileService()


def make_skill_zip(path: Path, frontmatter: str | None, *, nested=True) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    member = "sample-skill/SKILL.md" if nested else "SKILL.md"
    with zipfile.ZipFile(path, "w") as archive:
        if frontmatter is not None:
            archive.writestr(member, frontmatter)
        else:
            archive.writestr("README.md", "no skill metadata")
    return path


@pytest.mark.asyncio
async def test_save_files_copies_sources_and_returns_workspace_paths(
    file_service, tmp_path
):
    source_one = tmp_path / "first.txt"
    source_two = tmp_path / "second.bin"
    source_one.write_text("hello", encoding="utf-8")
    source_two.write_bytes(b"\x00\x01")
    workspace = tmp_path / "workspace"

    result = await file_service.upload_files(
        {
            "user_uid": "user-1",
            "file_path": [str(source_one), str(source_two)],
            "workspace": str(workspace),
        }
    )

    assert result["success"] is True
    assert result["messages"] == [
        {
            "file_name": "first.txt",
            "saved_path": str(workspace / "user_upload" / "first.txt"),
            "ws_saved_path": "user_upload/first.txt",
        },
        {
            "file_name": "second.bin",
            "saved_path": str(workspace / "user_upload" / "second.bin"),
            "ws_saved_path": "user_upload/second.bin",
        },
    ]
    assert (workspace / "user_upload" / "first.txt").read_text() == "hello"
    assert source_one.exists(), "save_files copies rather than moves uploads"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload_factory",
    [
        lambda root: {"workspace": str(root)},
        lambda root: {"file_path": [str(root / "missing")], "workspace": str(root)},
        lambda root: {"file_path": [str(root)], "workspace": str(root / "ws")},
    ],
)
async def test_save_files_reports_invalid_payloads(
    file_service, tmp_path, payload_factory
):
    result = await file_service.upload_files(
        {"user_uid": "user-1", **payload_factory(tmp_path)}
    )
    assert result["success"] is False
    assert isinstance(result["messages"], str) and result["code"] != 0


@pytest.mark.asyncio
async def test_import_skill_packages_moves_valid_zip_and_extracts_metadata(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    monkeypatch.setattr(
        "alira.modules.database.src.services.files.service.uuid4",
        lambda: SimpleNamespace(hex="fixedid"),
    )
    source = make_skill_zip(
        tmp_path / "skill.zip",
        "---\nname: demo\ndescription: Demo skill\nversion: 2.1.0\n---\n# Demo\n",
    )
    expected_hash = hashlib.sha256(source.read_bytes()).hexdigest()
    expected_size = source.stat().st_size

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )

    assert result["success"] is True
    assert len(result["messages"]) == 1
    info = result["messages"][0]
    assert info == {
        "skill_id": "fixedid",
        "skill_name": "demo",
        "skill_description": "Demo skill",
        "skill_version": "2.1.0",
        "package_path": str(
            tmp_path / "data" / "user-1" / "alira_skills" / "skill.zip"
        ),
        "package_size": expected_size,
        "package_sha256": expected_hash,
    }
    assert not source.exists()
    assert Path(info["package_path"]).is_file()


@pytest.mark.asyncio
async def test_import_skill_packages_uses_default_version(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path))
    source = make_skill_zip(
        tmp_path / "skill.zip",
        "---\nname: demo\ndescription: Demo skill\n---\nbody\n",
        nested=False,
    )

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )

    assert result["success"] is True
    assert result["messages"][0]["skill_version"] == "0.0.1"


@pytest.mark.asyncio
async def test_import_skill_packages_adds_incrementing_index_on_name_conflict(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    skills_dir = tmp_path / "data" / "user-1" / "alira_skills"
    skills_dir.mkdir(parents=True)
    existing = skills_dir / "skill.zip"
    existing.write_bytes(b"existing package must not be overwritten")
    frontmatter = "---\nname: demo\ndescription: Demo skill\n---\nbody\n"
    first = make_skill_zip(tmp_path / "first" / "skill.zip", frontmatter)
    second = make_skill_zip(tmp_path / "second" / "skill.zip", frontmatter)

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(first), str(second)]}
    )

    assert result["success"] is True
    assert [Path(item["package_path"]).name for item in result["messages"]] == [
        "skill_1.zip",
        "skill_2.zip",
    ]
    assert existing.read_bytes() == b"existing package must not be overwritten"
    assert sorted(path.name for path in skills_dir.iterdir()) == [
        "skill.zip",
        "skill_1.zip",
        "skill_2.zip",
    ]


@pytest.mark.asyncio
async def test_same_package_name_is_isolated_by_user(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    frontmatter = "---\nname: demo\ndescription: Demo skill\n---\nbody\n"
    first = make_skill_zip(tmp_path / "first" / "skill.zip", frontmatter)
    second = make_skill_zip(tmp_path / "second" / "skill.zip", frontmatter)
    service = file_service

    first_result = await service.create_skills(
        {"user_uid": "user-1", "file_path": [str(first)]}
    )
    second_result = await service.create_skills(
        {"user_uid": "user-2", "file_path": [str(second)]}
    )

    assert Path(first_result["messages"][0]["package_path"]) == (
        tmp_path / "data" / "user-1" / "alira_skills" / "skill.zip"
    )
    assert Path(second_result["messages"][0]["package_path"]) == (
        tmp_path / "data" / "user-2" / "alira_skills" / "skill.zip"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "frontmatter",
    [
        None,
        "# no frontmatter",
        "---\nname: demo\n",
        "---\n- item\n---\n",
        "---\nname: demo\n---\n",
        "---\nname: [\n---\n",
    ],
)
async def test_invalid_skill_package_is_deleted(
    file_service, monkeypatch, tmp_path, frontmatter
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path))
    skills_dir = tmp_path / "user-1" / "alira_skills"
    source = make_skill_zip(tmp_path / "invalid.zip", frontmatter)

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )

    assert result["success"] is False
    assert result["code"] == 1001
    assert result["messages"] == "Invalid request payload."
    assert list(skills_dir.iterdir()) == []
    assert not source.exists(), "the selected archive was moved before validation"


@pytest.mark.asyncio
async def test_import_skill_packages_rejects_non_zip_without_moving_it(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path))
    source = tmp_path / "skill.txt"
    source.write_text("not a zip", encoding="utf-8")

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )

    assert result["success"] is False
    assert result["code"] == 1001
    assert source.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("payload", "missing_field"),
    [({"file_path": []}, "user_uid"), ({"user_uid": "user-1"}, "file_path")],
)
async def test_import_skill_packages_normalizes_missing_fields(
    file_service, payload, missing_field
):
    result = await file_service.create_skills(payload)

    assert result == {
        "code": 1001,
        "success": False,
        "messages": "Invalid request payload.",
    }


@pytest.mark.asyncio
async def test_import_skill_packages_deletes_corrupt_zip(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    source = tmp_path / "invalid.zip"
    source.write_bytes(b"not a ZIP archive")

    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )

    assert result["success"] is False
    assert result["code"] == 1001
    assert not source.exists()
    assert list((tmp_path / "data" / "user-1" / "alira_skills").iterdir()) == []


async def test_compute_failure_does_not_delete_a_valid_skill_package(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    source = make_skill_zip(
        tmp_path / "skill.zip", "---\nname: demo\ndescription: Demo skill\n---\nbody\n"
    )
    original = source.read_bytes()
    monkeypatch.setattr(
        file_module,
        "computer",
        SimpleNamespace(
            compute=AsyncMock(side_effect=RuntimeError("Computer is not running")),
        ),
    )
    result = await file_service.create_skills(
        {"user_uid": "user-1", "file_path": [str(source)]}
    )
    assert result["code"] == 5000
    stored = tmp_path / "data" / "user-1" / "alira_skills" / "skill.zip"
    assert stored.is_file()
    assert stored.read_bytes() == original


@pytest.mark.asyncio
async def test_skill_inspection_runs_in_a_child_and_keeps_event_loop_available(
    file_service, monkeypatch, tmp_path
):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    source = make_skill_zip(
        tmp_path / "skill.zip",
        "---\nname: demo\ndescription: Demo skill\n---\nbody\n",
    )
    service = file_service
    skills_dir = tmp_path / "data" / "user-1" / "alira_skills"
    started, release = skills_dir / "skill.started", skills_dir / "skill.release"
    monkeypatch.setattr(file_module, "inspect_skill_package", blocked_inspection)
    operation = asyncio.create_task(
        service.create_skills({"user_uid": "user-1", "file_path": [str(source)]})
    )
    try:
        await wait_for_file(started)
        assert int(started.read_text()) != os.getpid()
        assert not operation.done(), (
            "Inspection blocked the event loop until its timeout"
        )
        release.touch()
        result = await asyncio.wait_for(operation, timeout=2)
        assert result["success"] is True
    finally:
        release.touch()
        if not operation.done():
            await asyncio.wait_for(operation, timeout=2)
