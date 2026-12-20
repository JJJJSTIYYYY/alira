"""Cross-service storage contracts and persisted record interoperability."""

import asyncio
from types import SimpleNamespace
from uuid import UUID

import pytest
from my_llm import Attribute, Config, ModelProfile, ProviderProfile
from sqlalchemy import text

from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraUserMessage,
)
from alira.modules.database.src.services.integration import (
    service as integration_module,
)
from alira.modules.database.src.services.schedule import service as schedule_module
from tests.modules.database.service_support import (
    ServiceBundle,
    create_user_and_conversation,
)


@pytest.fixture
async def db(tmp_path, monkeypatch):
    service = ServiceBundle(tmp_path / "nested" / "alira.sqlite3")
    monkeypatch.setattr(service.account, "_new_user_id", lambda: "user-1")
    await service.start()
    try:
        yield service
    finally:
        await service.stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("service_count", [1, 2])
async def test_concurrent_appends_allocate_unique_contiguous_cursors(
    tmp_path, monkeypatch, service_count
):
    path = tmp_path / "concurrent.sqlite3"
    services = [ServiceBundle(path) for _ in range(service_count)]
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    count = 24
    try:
        for service in services:
            await service.start()
        await create_user_and_conversation(services[0], monkeypatch)
        results = await asyncio.wait_for(
            asyncio.gather(
                *(
                    services[index % service_count].context.append_message(
                        {
                            **payload,
                            "message": {
                                "message_uid": f"message-{index}",
                                "node_id": f"node-{index}",
                                "role": "assistant",
                                "content": [
                                    {"type": "text", "text": f"concurrent-{index}"}
                                ],
                            },
                        }
                    )
                    for index in range(count)
                )
            ),
            timeout=10,
        )
        assert all(result["success"] for result in results), results
        assert all(result["code"] == 0 for result in results)
        fetched = await services[0].connection.fetch_all(
            text("SELECT msg_cursor, message_uid FROM messages ORDER BY msg_cursor")
        )
        assert [row["msg_cursor"] for row in fetched] == list(range(1, count + 1))
        assert len({row["message_uid"] for row in fetched}) == count
        meta = await services[0].account.get_conversation(payload)
        assert meta["messages"][0]["latest_cursor"] == count
    finally:
        await asyncio.gather(*(service.stop() for service in services))


@pytest.mark.asyncio
async def test_failed_message_insert_does_not_advance_conversation_cursor(
    db, monkeypatch
):
    await create_user_and_conversation(db, monkeypatch)
    payload = {
        "user_uid": "user-1",
        "conversation_uid": "conv-1",
        "message": {
            "message_uid": "message-1",
            "role": "user",
            "content": [{"type": "text", "text": "first"}],
        },
    }
    assert (await db.context.append_message(payload))["code"] == 0
    assert (await db.context.append_message(payload))["success"] is False
    meta = await db.account.get_conversation(payload)
    assert meta["messages"][0]["latest_cursor"] == 1
    assert meta["messages"][0]["has_new_message"] == 0

    payload["message"] = {
        "message_uid": "message-2",
        "role": "assistant",
        "content": [{"type": "text", "text": "second"}],
    }
    assert (await db.context.append_message(payload))["code"] == 0
    fetched = await db.connection.fetch_all(
        text("SELECT message_uid FROM messages ORDER BY msg_cursor")
    )
    assert [row["message_uid"] for row in fetched] == [
        "message-1",
        "message-2",
    ]


@pytest.mark.asyncio
async def test_users_conversations_and_messages(db, monkeypatch):
    assert await db.account.get_user({"user_uid": "user-1"}) == {
        "success": True,
        "code": 2001,
        "messages": "User not found.",
    }
    identity = {"user_uid": "user-1", "user_name": "alice"}
    assert (await db.account.create_user({**identity, "password": "test-password"}))[
        "success"
    ]
    for query in ({"user_uid": "user-1"}, {"user_name": "alice"}, identity):
        assert await db.account.get_user(query) == {
            "success": True,
            "code": 0,
            "messages": identity,
        }
    assert (await db.account.get_user({"user_uid": "new", "user_name": "alice"}))[
        "code"
    ] == 2001
    assert (
        await db.account.create_user(
            {"user_uid": "duplicate", "user_name": "alice", "password": "test-password"}
        )
    )["code"] == 2002

    monkeypatch.setattr(db.account, "_new_conversation_id", lambda: "conv-1")
    assert await db.account.create_conversation(
        {
            "user_uid": "user-1",
            "title": None,
            "workspace": "/tmp/work",
            "is_cron": True,
        }
    ) == {"code": 0, "success": True, "messages": {"conversation_uid": "conv-1"}}
    conversations = (await db.account.list_conversations({"user_uid": "user-1"}))[
        "messages"
    ]
    assert conversations[0]["title"] == "New Conversation..."
    assert conversations[0]["work_space"] == "/tmp/work"
    assert conversations[0]["is_cron"] == 1
    assert "T" in conversations[0]["created_at"]

    assert await db.account.update_conversation(
        {
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "title": "Renamed",
            "workspace": "/tmp/new",
            "is_pinned": True,
        }
    ) == {"code": 0, "success": True, "messages": {}}
    meta = (await db.account.get_conversation({"conversation_uid": "conv-1"}))[
        "messages"
    ][0]
    assert (meta["title"], meta["work_space"], meta["is_pinned"]) == (
        "Renamed",
        "/tmp/new",
        1,
    )

    first = await db.context.append_message(
        {
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "message": {
                "message_uid": "message-1",
                "role": "user",
                "name": "alice",
                "content": [{"type": "text", "text": "hello sqlite"}],
                "node_id": "node-1",
                "metadata": None,
                "extensions": {"uploaded_files": ["brief.pdf"]},
            },
        }
    )
    second = await db.context.append_message(
        {
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "message": {
                "message_uid": "message-2",
                "role": "assistant",
                "name": "assistant",
                "content": [{"type": "text", "text": "hello back"}],
                "generation_id": "gen-1",
                "node_id": "node-2",
                "parent_id": "node-1",
                "metadata": {"model": "demo-model"},
                "extensions": {"reasoning": "because"},
            },
        }
    )
    assert first["code"] == second["code"] == 0
    stored = await db.connection.fetch_all(
        text("SELECT msg_cursor, timestamp FROM messages ORDER BY msg_cursor")
    )
    assert [row["msg_cursor"] for row in stored] == [1, 2]
    assert "T" in stored[0]["timestamp"]
    conversation_row = (
        await db.connection.fetch_all(
            text("SELECT latest_cursor, has_new_message FROM conversations")
        )
    )[0]
    assert conversation_row == {
        "latest_cursor": 2,
        "has_new_message": 1,
    }

    fetched = await db.context.list_messages(
        {
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "current_node_id": "node-2",
            "limit": 1,
        }
    )
    visible = fetched["messages"]["messages"]
    assert [message.message_uid for message in visible] == ["message-1"]
    assert fetched["messages"]["next_cursor"] == 2
    assert visible[0].name == "alice"
    assert visible[0].metadata == {}
    assert visible[0].extensions == {"uploaded_files": ["brief.pdf"]}

    matches = await db.context.search_messages(
        {"user_uid": "user-1", "keyword": "hello_sqlite"}
    )
    assert [message.content[0].text for message in matches["messages"]["messages"]] == [
        "hello sqlite"
    ]
    empty = await db.context.search_messages(
        {"user_uid": "user-1", "keyword": "% _ \\"}
    )
    assert empty["messages"] == {
        "messages": [],
        "conversations": {},
        "next_cursor": None,
    }

    deleted = await db.context.delete_messages(
        {
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "messages": ["node-1", "missing"],
        }
    )
    assert deleted == {
        "code": 0,
        "success": True,
        "messages": {},
    }
    assert (
        await db.context.search_messages({"user_uid": "user-1", "keyword": "sqlite"})
    )["messages"]["messages"] == []

    for result in (
        await db.context.append_message(
            {"user_uid": "user-1", "conversation_uid": "conv-1", "message": {}}
        ),
        await db.context.delete_messages(
            {"user_uid": "user-1", "conversation_uid": "conv-1", "messages": []}
        ),
    ):
        assert result == {
            "success": True,
            "code": 1001,
            "messages": "Invalid request payload.",
        }


@pytest.mark.asyncio
async def test_compressed_context(db, monkeypatch):
    await create_user_and_conversation(db, monkeypatch)
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    assert (
        await db.context.append_message(
            {
                **payload,
                "message": AliraUserMessage(node_id="anchor").to_record(),
            }
        )
    )["code"] == 0
    created = await db.context.create_compressed_context(
        {
            **payload,
            "message": AliraCompressedMessage(message_uid="summary-1", parent_id="anchor").to_record(),
        }
    )
    assert created["code"] == 0
    assert created["messages"]["msg_cursor"] == 2
    memory = (await db.context.list_compressed_contexts(payload))["messages"][0]
    assert memory["message_uid"] == "summary-1"
    assert memory["parent_id"] == "anchor"
    await db.context.delete_compressed_contexts(
        {
            "message_uids": ["summary-1"],
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
        }
    )
    assert (
        await db.context.list_compressed_contexts(
            {"user_uid": "user-1", "conversation_uid": "conv-1"}
        )
    )["messages"] == []
    assert (
        await db.context.delete_compressed_contexts(
            {"message_uids": [], "user_uid": "user-1", "conversation_uid": "conv-1"}
        )
    )["success"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "domain,create_method,read_method,payload,json_field",
    [
        (
            "integration",
            "create_llm_provider",
            "list_llm_providers",
            {
                "provider_id": "provider-1",
                "provider_name": "Primary",
                "profile": ProviderProfile(
                    models=Attribute(
                        default_value=[
                            ModelProfile(model=Attribute(default_value="null")),
                            ModelProfile(model=Attribute(default_value="[]")),
                        ]
                    )
                ),
            },
            "profile",
        ),
        (
            "integration",
            "create_mcp_server",
            "list_mcp_servers",
            {
                "mcp_id": "mcp-1",
                "mcp_name": "Tools",
                "transport": "stdio",
                "endpoint": None,
                "config": {"command": "demo", "env": {"DEFAULT": "null"}},
            },
            "config",
        ),
        (
            "schedule",
            "create_cron_task",
            "list_cron_tasks",
            {
                "task_id": "task-1",
                "conversation_uid": "conv-1",
                "task_name": "Daily check",
                "exec_time": "2026-07-22 09:30:00",
                "extra_config": {"weekdays": [1, 3], "label": "[]"},
            },
            "extra_config",
        ),
    ],
)
async def test_json_reads_survive_restart_and_do_not_share_state(
    db, monkeypatch, domain, create_method, read_method, payload, json_field
):
    read_payload = {}
    if create_method == "create_cron_task":
        await create_user_and_conversation(db, monkeypatch)
        payload = {**payload, "user_uid": "user-1"}
        read_payload = {"user_uid": "user-1"}
    repository = getattr(db, domain)
    created = await getattr(repository, create_method)(payload)
    assert created["success"]

    result = await getattr(repository, read_method)(read_payload)
    assert result["success"]
    value = result["messages"][0][json_field]
    assert value == payload[json_field]
    if isinstance(value, ProviderProfile):
        value.models.default_value.clear()
    else:
        value.clear()

    await db.stop()
    await db.start()
    restored = await getattr(repository, read_method)(read_payload)
    assert restored["success"]
    assert restored["messages"][0][json_field] == payload[json_field]


@pytest.mark.asyncio
async def test_shared_configuration_tables_have_no_user_dependency(db):
    for table in ("llm_provider", "mcp_server"):
        columns = await db.connection.fetch_all(text(f"PRAGMA table_info({table})"))
        assert "user_uid" not in {column["name"] for column in columns}
        assert (
            await db.connection.fetch_all(text(f"PRAGMA foreign_key_list({table})"))
            == []
        )

    cron_columns = await db.connection.fetch_all(text("PRAGMA table_info(cron_task)"))
    assert (
        next(column for column in cron_columns if column["name"] == "user_uid")[
            "notnull"
        ]
        == 1
    )
    cron_keys = await db.connection.fetch_all(
        text("PRAGMA foreign_key_list(cron_task)")
    )
    assert {(key["from"], key["table"], key["to"]) for key in cron_keys} == {
        ("user_uid", "conversations", "user_uid"),
        ("conversation_uid", "conversations", "conversation_uid"),
    }
    assert len({key["id"] for key in cron_keys}) == 1
    assert {key["seq"] for key in cron_keys} == {0, 1}
    assert all(key["on_delete"] == "CASCADE" for key in cron_keys)


@pytest.mark.asyncio
async def test_provider_mcp_and_cron_crud(db, monkeypatch):
    monkeypatch.setattr(
        integration_module, "uuid4", lambda: SimpleNamespace(hex="provider-1")
    )
    monkeypatch.setattr(schedule_module, "uuid4", lambda: SimpleNamespace(hex="task-1"))
    assert await db.integration.create_llm_provider(
        {
            "provider_id": "provider-1",
            "provider_name": "Primary",
            "profile": ProviderProfile(
                protocol=Config(default_value="openai_chat"),
                base_url=Config(default_value="https://example.test/v1"),
                models=Attribute(
                    default_value=[
                        ModelProfile(model=Attribute(default_value="model-a"))
                    ]
                ),
            ),
            "description": "initial",
        }
    ) == {"code": 0, "success": True, "messages": {"provider_id": "provider-1"}}
    provider = (await db.integration.get_llm_provider({"provider_id": "provider-1"}))[
        "messages"
    ][0]
    assert isinstance(provider["profile"], ProviderProfile)
    assert provider["profile"].protocol.default_value == "openai_chat"
    assert provider["profile"].list_models()[0].model.default_value == "model-a"
    assert (await db.integration.list_llm_providers({}))["messages"] == [provider]
    assert await db.integration.update_llm_provider(
        {
            "provider_id": "provider-1",
            "provider_name": "Updated",
            "profile": ProviderProfile(protocol=Config(default_value="anthropic")),
        }
    ) == {"code": 0, "success": True, "messages": {}}
    provider = (await db.integration.get_llm_provider({"provider_id": "provider-1"}))[
        "messages"
    ][0]
    assert provider["provider_name"] == "Updated"
    assert provider["profile"] == ProviderProfile(
        protocol=Config(default_value="anthropic")
    )
    assert (
        await db.integration.create_llm_provider(
            {
                "provider_id": "provider-1",
                "provider_name": "duplicate",
                "profile": ProviderProfile(),
            }
        )
    )["success"] is False

    monkeypatch.setattr(
        integration_module, "uuid4", lambda: SimpleNamespace(hex="mcp-1")
    )
    assert await db.integration.create_mcp_server(
        {
            "mcp_id": "mcp-1",
            "mcp_name": "Tools",
            "transport": "stdio",
            "endpoint": None,
            "config": {"command": "demo"},
            "description": "tool server",
        }
    ) == {"code": 0, "success": True, "messages": {"mcp_id": "mcp-1"}}
    mcp = (await db.integration.list_mcp_servers({}))["messages"][0]
    assert mcp["config"] == {"command": "demo"}
    enabled_mcp = (await db.integration.list_enabled_mcp_servers({}))["messages"]
    assert len(enabled_mcp) == 1
    assert enabled_mcp[0]["config"] == {"command": "demo"}
    await db.integration.update_mcp_server(
        {
            "mcp_id": "mcp-1",
            "mcp_name": "Updated tools",
            "config": {"command": "new"},
            "enabled": False,
            "tool_count": 7,
        }
    )
    assert (await db.integration.list_enabled_mcp_servers({}))["messages"] == []
    mcp = (await db.integration.list_mcp_servers({}))["messages"][0]
    assert (mcp["mcp_name"], mcp["tool_count"]) == ("Updated tools", 7)
    assert mcp["config"] == {"command": "new"}

    await create_user_and_conversation(db, monkeypatch)
    assert await db.schedule.create_cron_task(
        {
            "task_id": "task-1",
            "user_uid": "user-1",
            "conversation_uid": "conv-1",
            "task_name": "Daily check",
            "prompt": "check",
            "execute": "run()",
            "exec_time": "2026-07-22 09:30:00",
            "repeat": "day",
            "extra_config": {"timezone": "Asia/Tokyo"},
        }
    ) == {"code": 0, "success": True, "messages": {"task_id": "task-1"}}
    task = (await db.schedule.get_cron_task({"task_id": "task-1"}))["messages"][0]
    assert task["user_uid"] == "user-1"
    assert task["platform"] == "default"
    assert task["exec_time"] == "2026-07-22T09:30:00"
    assert task["extra_config"] == {"timezone": "Asia/Tokyo"}
    tasks = (await db.schedule.list_cron_tasks({"user_uid": "user-1"}))["messages"]
    assert (await db.schedule.list_cron_tasks({"user_uid": "other"}))["messages"] == []
    enabled_tasks = (await db.schedule.list_enabled_cron_tasks({}))["messages"]
    assert len(tasks) == len(enabled_tasks) == 1
    assert (
        tasks[0]["extra_config"]
        == enabled_tasks[0]["extra_config"]
        == task["extra_config"]
    )
    assert await db.schedule.update_cron_task(
        {
            "task_id": "task-1",
            "task_name": "Weekly check",
            "repeat": "week",
            "extra_config": {"weekday": 1},
            "enabled": False,
        }
    ) == {"code": 0, "success": True, "messages": {}}
    task = (await db.schedule.get_cron_task({"task_id": "task-1"}))["messages"][0]
    assert (task["name"], task["repeat"], task["enabled"]) == (
        "Weekly check",
        "week",
        0,
    )
    assert task["extra_config"] == {"weekday": 1}
    assert (await db.schedule.list_enabled_cron_tasks({}))["messages"] == []
    await db.schedule.delete_cron_task({"task_id": "task-1"})
    assert (await db.schedule.get_cron_task({"task_id": "task-1"}))["messages"] == []

    await db.integration.delete_llm_provider({"provider_id": "provider-1"})
    await db.integration.delete_mcp_server({"mcp_id": "mcp-1"})
    assert (await db.integration.list_llm_providers({}))["messages"] == []
    assert (await db.integration.list_mcp_servers({}))["messages"] == []


@pytest.mark.parametrize("resource", ["provider", "mcp", "cron"])
@pytest.mark.parametrize(
    "value", ["null", '{"literal":[1,2]}', {"nested": ["null", "[]"]}]
)
async def test_json_values_keep_their_type_across_create_and_update(
    db, monkeypatch, resource, value
):
    if resource == "cron":
        await create_user_and_conversation(db, monkeypatch)
    operations = {
        "provider": (
            db.integration.create_llm_provider,
            db.integration.update_llm_provider,
            db.integration.get_llm_provider,
            "profile",
            {
                "provider_id": "json-provider",
                "provider_name": "JSON",
            },
        ),
        "mcp": (
            db.integration.create_mcp_server,
            db.integration.update_mcp_server,
            db.integration.list_mcp_servers,
            "config",
            {
                "mcp_id": "json-mcp",
                "mcp_name": "JSON",
                "transport": "stdio",
                "endpoint": None,
            },
        ),
        "cron": (
            db.schedule.create_cron_task,
            db.schedule.update_cron_task,
            db.schedule.get_cron_task,
            "extra_config",
            {
                "task_id": "json-cron",
                "user_uid": "user-1",
                "conversation_uid": "conv-1",
                "task_name": "JSON",
                "exec_time": "2026-01-01T00:00:00",
            },
        ),
    }
    create, update, read, field, payload = operations[resource]
    if resource == "provider":
        value = ProviderProfile(extra_body=Config(default_value={"nested": value}))
    created = await create({**payload, field: value})
    assert created["code"] == 0
    payload = {**payload, **created["messages"]}
    assert (await read(payload))["messages"][0][field] == value
    assert (await update({**payload, field: value}))["success"]
    assert (await read(payload))["messages"][0][field] == value
    assert (await update({**payload, field: None}))["success"]
    assert (await read(payload))["messages"][0][field] == value


@pytest.mark.parametrize("field", ["metadata", "extensions"])
async def test_message_objects_reject_encoded_text_before_allocating_a_cursor(
    db, monkeypatch, field
):
    await create_user_and_conversation(db, monkeypatch)
    payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
    result = await db.context.append_message(
        {
            **payload,
            "message": {
                "message_uid": "invalid-object",
                "role": "user",
                field: '{"encoded":true}',
            },
        }
    )
    assert result["success"] is True
    assert result["code"] == 1001
    assert result["messages"] == "Invalid request payload."
    assert (await db.context.list_messages(payload))["messages"]["messages"] == []
    conversation = (await db.account.get_conversation(payload))["messages"][0]
    assert conversation["latest_cursor"] == 0


def test_database_service_generates_uuid4_strings(tmp_path):
    service = ServiceBundle(tmp_path / "data.sqlite3")

    identifiers = [service.account._new_conversation_id() for _ in range(100)]

    assert len(set(identifiers)) == len(identifiers)
    for identifier in identifiers:
        assert isinstance(identifier, str)
        parsed = UUID(identifier)
        assert parsed.version == 4
        assert str(parsed) == identifier


@pytest.mark.parametrize(
    ("domain", "method", "payload", "code"),
    [
        ("account", "get_user", {"user_uid": "missing"}, 2001),
        ("account", "get_user", {}, 1001),
        ("context", "get_messages_embedding_sync_status", {}, 2005),
        ("context", "sync_messages_embedding", {}, 2004),
        ("context", "delete_messages", {"messages": []}, 1001),
        (
            "context",
            "append_message",
            {"user_uid": "missing", "conversation_uid": "missing", "message": {}},
            1001,
        ),
        (
            "context",
            "append_message",
            {
                "user_uid": "missing",
                "conversation_uid": "missing",
                "message": {
                    "message_uid": "m",
                    "role": "user",
                    "content": [{"type": "text", "text": "hello"}],
                },
            },
            2003,
        ),
    ],
)
async def test_business_errors_return_directly_without_the_exception_handler(
    db, domain, method, payload, code
):
    from alira.modules.database.src.utils.errors import ERROR_MESSAGES, StoreCode

    operation = getattr(getattr(db, domain), method)
    assert await operation(payload) == {
        "success": True,
        "code": code,
        "messages": ERROR_MESSAGES[StoreCode(code)],
    }
    assert await db.connection.fetch_all(text("SELECT user_uid FROM users")) == []
    assert await db.connection.fetch_all(text("SELECT message_uid FROM messages")) == []
