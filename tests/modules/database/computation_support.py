"""Importable child computations and file gates for database integration tests."""

import asyncio
import os
import time
from pathlib import Path


async def wait_for_file(path: Path) -> None:
    async with asyncio.timeout(5):
        while not path.exists():
            await asyncio.sleep(0.01)


def _wait_for_release(started: Path, release: Path) -> None:
    started.write_text(str(os.getpid()))
    deadline = time.monotonic() + 10
    while not release.exists():
        if time.monotonic() >= deadline:
            raise TimeoutError("Test did not release child computation")
        time.sleep(0.01)


def blocked_projection(
    gate, topology, current_node_id, *, allow_roles, guess_children=True
):
    from alira.modules.database.src.helper.message_tree import (
        build_visible_message_indices,
    )

    _wait_for_release(gate.with_suffix(".started"), gate.with_suffix(".release"))
    return build_visible_message_indices(
        topology,
        current_node_id,
        allow_roles=allow_roles,
        guess_children=guess_children,
    )


def blocked_inspection(package_path):
    from alira.modules.database.src.helper.skill_package import inspect_skill_package

    _wait_for_release(
        package_path.with_suffix(".started"), package_path.with_suffix(".release")
    )
    return inspect_skill_package(package_path)
