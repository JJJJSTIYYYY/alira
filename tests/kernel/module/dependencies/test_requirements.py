"""Deployment fingerprints track dependency changes independently of metadata."""

from alira.kernel.module.dependencies.requirements import requirements_hash
from alira.kernel.module.metadata import ModuleMetadataManager


def test_only_python_requirements_contribute_to_deployment_fingerprint(tmp_path):
    (tmp_path / "main.py").touch()
    manifest = tmp_path / "module.yaml"

    def fingerprint(text):
        manifest.write_text("name: demo\nversion: '1'\n" + text)
        return requirements_hash(ModuleMetadataManager._new_for_tests().read(tmp_path).requirements)

    assert fingerprint("") is None
    digest = fingerprint("requirements: [httpx>=0.28]")
    assert digest == fingerprint("author: Alex\nrequirements:\n  - 'httpx>=0.28'")
    assert digest != fingerprint("requirements: [httpx>=0.29]")
    assert digest != fingerprint("requirements: [httpx>=0.28, pydantic]")
