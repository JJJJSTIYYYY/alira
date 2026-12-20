"""Conversation cache writeback across concurrent projections and mutations."""

import asyncio
from types import SimpleNamespace

import pytest

from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraUserMessage,
    TextContent,
)
from alira.modules.database.src.helper.cache_keys import build_conversation_key
from alira.modules.database.src.services.context import service as context_module
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)

SCOPE = {"user_uid": "user-1", "conversation_uid": "conv-1"}


async def append(db, node, parent, message_type=AliraUserMessage):
    result = await db.context.append_message(
        {
            **SCOPE,
            "message": message_type(
                message_uid=node,
                node_id=node,
                parent_id=parent,
                content=[TextContent(node)],
            ),
        }
    )
    assert result["code"] == 0


@pytest.fixture
async def db(tmp_path, monkeypatch):
    db = ServiceBundle(tmp_path / "cache.sqlite3")
    await db.start()
    try:
        await create_user_and_conversation(db, monkeypatch)
        await append(db, "n1", "-")
        await append(db, "n2", "n1")
        yield db
    finally:
        await db.stop()


def pause_first_projection(monkeypatch, database_computer):
    entered, release = asyncio.Event(), asyncio.Event()
    first = True

    async def compute(function, *args, **kwargs):
        nonlocal first
        pause = first
        first = False
        result = await database_computer.compute(function, *args, **kwargs)
        if pause:
            entered.set()
            await release.wait()
        return result

    monkeypatch.setattr(context_module, "computer", SimpleNamespace(compute=compute))
    return entered, release


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("message_type", [AliraUserMessage, AliraCompressedMessage])
async def test_old_projection_cannot_overwrite_appended_messages_or_branch(
    db, monkeypatch, database_computer, warm, message_type
):
    if warm:
        assert (await db.context.list_messages(SCOPE))["code"] == 0
    entered, release = pause_first_projection(monkeypatch, database_computer)
    pending = asyncio.create_task(db.context.list_messages(SCOPE))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        await append(db, "n3", "n2", message_type)
    finally:
        release.set()
        await pending

    result = await db.context.list_messages({**SCOPE, "current_node_id": "-"})
    assert [message.node_id for message in result["messages"]["messages"]] == [
        "n1", "n2", "n3"
    ]
    assert (await db.context.get_branch_chain(SCOPE))["messages"] == ["n1", "n2", "n3"]


@pytest.mark.parametrize("warm", [False, True])
@pytest.mark.parametrize("action", ["delete_account", "delete_conversation"])
async def test_old_projection_cannot_repopulate_deleted_parent_caches(
    db, monkeypatch, database_computer, warm, action
):
    if warm:
        assert (await db.context.list_messages(SCOPE))["code"] == 0
    entered, release = pause_first_projection(monkeypatch, database_computer)
    pending = asyncio.create_task(db.context.list_messages(SCOPE))
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        assert (await getattr(db.account, action)(SCOPE))["code"] == 0
    finally:
        release.set()
        await pending

    assert db.cache.get(build_conversation_key(SCOPE)) is None
    assert db.cache.get(build_conversation_key(SCOPE, "chain")) is None
    assert (await db.context.list_messages(SCOPE))["messages"]["messages"] == []
    assert (await db.context.get_branch_chain(SCOPE))["messages"] == []


async def test_newer_branch_selection_survives_an_older_projection(
    db, monkeypatch, database_computer
):
    entered, release = pause_first_projection(monkeypatch, database_computer)
    pending = asyncio.create_task(
        db.context.list_messages({**SCOPE, "current_node_id": "n1"})
    )
    try:
        await asyncio.wait_for(entered.wait(), timeout=5)
        selected = await db.context.list_messages({**SCOPE, "current_node_id": "n2"})
        assert selected["messages"]["current_chain"] == ["n1", "n2"]
    finally:
        release.set()
        await pending

    assert (await db.context.get_branch_chain(SCOPE))["messages"] == ["n1", "n2"]
