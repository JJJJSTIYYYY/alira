"""Exercise the Agent graph and SQLite across real module restarts."""

from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from my_llm import AssistantMessage, MyLLM, TextContent, ToolCall, Usage

from alira.kernel.comlink import ReqRespDTO, bus, get_request, get_result, set_result
from alira.modules.agent.main import AgentModule
from alira.modules.agent.src.agent_host import AgentHost
from alira.modules.agent.src.shared.events import (
    AGENT_GENERATION_CREATE,
    AGENT_GENERATION_RUN,
    AGENT_LOOP_TOOLS,
    GenerationCreateRequest,
    GenerationRunRequest,
    LoopToolsResponse,
)
from alira.modules.agent.src.shared.model.message import (
    AliraCompressedMessage,
    AliraAssistantMessage,
    AliraUserMessage,
)
from alira.modules.database.main import DatabaseModule
from alira.modules.database.src import StoreManager, database_host
from alira.modules.database.src.shared.events import DATABASE_QUERY, DatabaseQueryRequest
from alira.modules.tool.src import ToolNode


async def request(name, payload):
    event = await bus.post_and_wait(
        event_name=name, context=ReqRespDTO(request=payload), time_out=5,
    )
    return get_result(event)


@pytest.fixture
async def conversation(tmp_path, monkeypatch, comlink_test_sources, database_computer):
    comlink_test_sources(Path(__file__).resolve().parent, "caller")
    monkeypatch.setattr(AgentHost, "_instance", None)
    monkeypatch.setattr(
        database_host, "StoreManager", lambda: StoreManager(db_path=tmp_path / "agent.sqlite3")
    )
    database = DatabaseModule("database", "1")
    agent = AgentModule("agent", "1")

    async def restart():
        # Reload the persisted tree without relying on a warm message cache.
        await agent.shutdown()
        await database.shutdown()
        await database.startup()
        await agent.startup()

    try:
        await database.startup()
        await agent.startup()
        user = await request(DATABASE_QUERY, DatabaseQueryRequest(
            "account.create_user", {"user_name": "graph", "password": "test-password"},
        ))
        uid = user.messages["user_uid"]
        created = await request(DATABASE_QUERY, DatabaseQueryRequest(
            "account.create_conversation", {"user_uid": uid},
        ))
        yield {
            "id": uid, "name": "graph", "platform": "test",
            "conversation_uid": created.messages["conversation_uid"],
        }, restart
    finally:
        await agent.shutdown()
        await database.shutdown()


async def create(identity, text=None):
    response = await request(AGENT_GENERATION_CREATE, GenerationCreateRequest(
        inputs=AliraUserMessage(content=[TextContent(text)]) if text else None,
        identity=identity,
        config={
            "models_provider": "deepseek", "model_name": "deepseek-flash",
            "api_key": "test", "sandbox": None, "enable_think": False,
            "compress_trigger": 0.01, "compress_rate": 1.0,
            "max_llm_calls": 3, "max_llm_retries": 0, "max_output_tokens": 100,
        },
    ))
    assert response.generation.status == "pending"
    return response.generation


async def run(generation, **options):
    response = await request(AGENT_GENERATION_RUN, GenerationRunRequest(
        generation=generation, stream=False, **options,
    ))
    assert generation.status == "finished"
    return response.result


@pytest.fixture
def lookup_tool(conversation):
    call = ToolCall("lookup-1", "lookup", {})

    def lookup():
        return "ok"

    executor = ToolNode([lookup])

    @bus.subscribe(AGENT_LOOP_TOOLS, module="agent")
    async def execute(event):
        calls = get_request(event).tool_calls
        assert calls == [call]
        command = await executor.execute({"messages": [AliraAssistantMessage(content=calls)]})
        set_result(event, LoopToolsResponse(command.update["messages"]))

    return call, executor.get_schemas()


async def test_tool_turn_and_followup_survive_restart(conversation, lookup_tool, monkeypatch):
    identity, restart = conversation
    call, tools = lookup_tool
    generate = AsyncMock(side_effect=[
        AssistantMessage("assistant", [call]),
        AssistantMessage("assistant", [TextContent("first answer")]),
        AssistantMessage("assistant", [TextContent("second answer")]),
    ])
    monkeypatch.setattr(MyLLM, "generate", generate)

    first = await run(await create(identity, "first"), tools=tools)
    assert first.llm_calls == 2
    assert generate.await_args_list[0].kwargs["tools"] == tools
    await restart()
    second = await run(await create(identity, "second"))
    history = (await create(identity)).loop_parameter["context"]["messages"]
    assert [message.role for message in history] == [
        "user", "assistant", "tool", "assistant", "user", "assistant",
    ]
    assert history[1].content[0].call_id == history[2].call_id == call.call_id
    assert history[2].content[0].text == "ok"
    assert history[4].parent_id == first.response.node_id
    assert all(message.node_id and message.parent_id != message.node_id for message in history)
    assert [m.message_uid for m in history] == [m.message_uid for m in second.messages]
    assert generate.await_args.kwargs["tools"] == []


@pytest.mark.parametrize("after_tool", [False, True], ids=["before-first-call", "after-tools"])
async def test_summary_retains_uncompressed_tail_after_restart(
    conversation, lookup_tool, monkeypatch, after_tool,
):
    identity, restart = conversation
    call, tools = lookup_tool
    high_usage = Usage(total=1_100_000)
    replies = [AssistantMessage(
        "assistant", [TextContent("old answer")], usage=None if after_tool else high_usage,
    )]
    if after_tool:
        replies.append(AssistantMessage("assistant", [call], usage=high_usage))
    replies.extend([
        AssistantMessage("assistant", [TextContent("new answer")]),
        AssistantMessage("assistant", [TextContent("final answer")]),
    ])
    generate = AsyncMock(side_effect=replies)
    compress = AsyncMock(return_value=AssistantMessage(
        "assistant", [TextContent('{"context":"old turn"}')],
    ))
    monkeypatch.setattr(MyLLM, "generate", generate)
    monkeypatch.setattr(MyLLM, "generate_json", compress)
    first = await run(await create(identity, "old"))
    second = await run(await create(identity, "new"), tools=tools)
    compress.assert_awaited_once()
    summary, *tail, answer = second.messages
    assert isinstance(summary, AliraCompressedMessage)
    assert [m.role for m in tail] == (["user", "assistant", "tool"] if after_tool else ["user"])
    assert tail[0].content == [TextContent("new")]
    assert summary.parent_id == tail[-1].node_id
    assert answer.parent_id == summary.node_id
    assert answer.node_id != tail[-1].node_id

    await restart()
    third = await create(identity, "followup")
    rows = third.loop_parameter["context"]["messages"]
    # The stored branch follows commit order. Only the model reorders the tail.
    assert [m.message_uid for m in rows[:-1]] == [
        m.message_uid for m in (*first.messages, *tail, summary, answer)
    ]
    followup_uid = rows[-1].message_uid
    await run(third)
    sent = [m for m in generate.await_args.kwargs["messages"] if m.role != "system"]
    assert [m.message_uid for m in sent] == [
        *(m.message_uid for m in second.messages), followup_uid,
    ]


async def test_prepare_edits_cannot_replace_the_stored_branch(conversation, monkeypatch):
    from alira.modules.agent.src.shared.events import AGENT_LOOP_PREPARE

    identity, restart = conversation
    generate = AsyncMock(side_effect=[
        AssistantMessage("assistant", [TextContent("old answer")], usage=Usage(total=1_100_000)),
        AssistantMessage("assistant", [TextContent("new answer")]),
    ])
    monkeypatch.setattr(MyLLM, "generate", generate)
    monkeypatch.setattr(MyLLM, "generate_json", AsyncMock(return_value=AssistantMessage(
        "assistant", [TextContent('{"context":"temporary summary"}')],
    )))
    first = await run(await create(identity, "old"))

    @bus.subscribe(AGENT_LOOP_PREPARE, module="agent")
    async def augment(event):
        get_request(event).messages.append(AliraUserMessage(content=[TextContent("private")]))

    second = await run(await create(identity, "new"))
    assert isinstance(second.messages[0], AliraCompressedMessage)
    assert second.messages[-2].content[0].text == "private"
    await restart()
    stored = (await create(identity)).loop_parameter["context"]["messages"]
    assert [m.message_uid for m in stored] == [
        *(m.message_uid for m in first.messages),
        second.messages[1].message_uid, second.response.message_uid,
    ]
