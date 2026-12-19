"""File actions operate without account registration or token authentication."""

import zipfile
from pathlib import Path

from alira.modules.database.src.services.files import FileService
from alira.modules.database.src.services.files import service as file_module


async def test_upload_requires_no_user_identity(tmp_path):
    source = tmp_path / "source.txt"
    source.write_text("uploaded content")
    workspace = tmp_path / "workspace"
    result = await FileService().upload_files(
        {"file_path": [str(source)], "workspace": str(workspace)}
    )
    assert result["code"] == 0
    saved = Path(result["messages"][0]["saved_path"])
    assert saved == workspace / "user_upload" / "source.txt"
    assert saved.read_text() == "uploaded content"
    assert source.exists()


async def test_skill_import_needs_no_registered_account(tmp_path, monkeypatch):
    monkeypatch.setattr(file_module, "ALIRA_HOME", str(tmp_path / "data"))
    source = tmp_path / "skill.zip"
    with zipfile.ZipFile(source, "w") as archive:
        archive.writestr(
            "SKILL.md", "---\nname: demo\ndescription: Demo skill\n---\nbody\n"
        )
    result = await FileService().create_skills(
        {"user_uid": "unregistered-user", "file_path": [str(source)]}
    )
    assert result["code"] == 0
    saved = Path(result["messages"][0]["package_path"])
    assert (
        saved == tmp_path / "data" / "unregistered-user" / "alira_skills" / "skill.zip"
    )
    assert saved.is_file()
    assert not source.exists()
