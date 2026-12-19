"""Live account services backed by an isolated SQLite database."""

import pytest

from tests.modules.database.service_support import ServiceBundle


@pytest.fixture
async def bundle(tmp_path):
    services = ServiceBundle(tmp_path / "accounts.sqlite3")
    await services.start()
    try:
        yield services
    finally:
        await services.stop()
