"""Alira persistence retains generated reasoning and Usage across restarts."""

import json

import httpx
import pytest
from my_llm import TextContent, Usage

from tests.modules.agent.src.sdk.test_bot_protocols import install_sdk


@pytest.mark.parametrize(
    "provider,model", [("deepseek", "deepseek-flash"), ("anthropic", "claude-opus-5-5")]
)
async def test_sdk_reasoning_and_usage_survive_database_restart_and_cached_reads(
    tmp_path, monkeypatch, provider, model, database_computer
):
    from alira.modules.agent.src.core.bot import AliraBot
    from alira.modules.agent.src.shared.model.message import (
        AliraMessageExtension,
        AliraUserMessage,
    )
    from tests.modules.agent.src.sdk.test_provider_presets import reasoning_wire
    from tests.modules.database.service_support import (
        ServiceBundle,
        create_user_and_conversation,
    )

    bot = AliraBot(provider=provider, model=model)
    protocol = bot.llm.resolved_profile.protocol
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200,
            text=reasoning_wire(protocol, raw=provider == "deepseek").replace(
                '"signature": ""', '"signature": "signed"'
            ),
            headers={"content-type": "text/event-stream"},
        )

    install_sdk(monkeypatch, protocol, handler)
    db = ServiceBundle(tmp_path / "sdk.sqlite3")
    cache = db.cache
    await db.start()
    try:
        await create_user_and_conversation(db, monkeypatch)
        payload = {"user_uid": "user-1", "conversation_uid": "conv-1"}
        user = AliraUserMessage(content=[TextContent("hi")])
        answer = await bot.invoke([user], api_key="test")
        assert isinstance(answer.usage, Usage)
        assert answer.usage.input is not None and answer.usage.output is not None
        assert (await db.context.append_message({**payload, "message": answer}))[
            "success"
        ]
        await db.context.list_messages(payload)
        cached = (await db.context.list_messages(payload))["messages"]
        assert cached["cache_hit"]
        assert cached["messages"][0].to_wire() == answer.to_wire()
        await db.stop()
        await db.start()
        cache.clear()
        row = (await db.context._read_messages(payload))["messages"][0]
        restored = AliraMessageExtension.from_record(row)
        assert restored.usage == answer.usage
        assert restored.to_wire() == answer.to_wire()
        reloaded = (await db.context.list_messages(payload))["messages"]
        assert not reloaded.get("cache_hit", False)
        assert reloaded["messages"][0].to_wire() == answer.to_wire()
        await bot.invoke(
            [
                user,
                restored,
                AliraUserMessage(content=[TextContent("continue")]),
            ],
            api_key="test",
        )
        assert "visible reasoning" in json.dumps(requests[1])
    finally:
        await db.stop()
