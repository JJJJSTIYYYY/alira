"""Verify Alira business data against the actual SDK request serialization."""

import json
from copy import deepcopy

import httpx
import pytest
from my_llm import (
    Attribute,
    Config,
    InputParameter,
    ModelProfile,
    ProviderProfile,
    TextContent,
    ToolCall,
    Usage,
)

from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraSystemMessage,
    AliraToolMessage,
    AliraUserMessage,
)
from tests.modules.agent.src.sdk.test_bot import make_profile_bot, weather
from tests.modules.agent.src.sdk.test_bot_protocols import install_sdk, wire


@pytest.mark.parametrize("protocol", ["openai_chat", "openai_responses", "anthropic"])
@pytest.mark.parametrize("streaming", [False, True])
async def test_middleware_sdk_requests_exclude_business_fields(
    monkeypatch, protocol, streaming
):
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return httpx.Response(
            200, text=wire(protocol), headers={"content-type": "text/event-stream"}
        )

    install_sdk(monkeypatch, protocol, handler)
    token_path = {
        "openai_chat": "$.max_completion_tokens",
        "openai_responses": "$.max_output_tokens",
        "anthropic": "$.max_tokens",
    }[protocol]
    business_fields = {
        "user_uid": "business-user",
        "conversation_uid": "business-conversation",
        "generation_id": "business-generation",
        "node_id": "business-node",
        "parent_id": "business-parent",
        "metadata": {"private": "business-metadata"},
        "extensions": {"task": {"private": "business-extension"}},
    }
    messages = [
        AliraSystemMessage(content=[TextContent("Use tools.")], **business_fields),
        AliraUserMessage(content=[TextContent("weather?")], **business_fields),
        AliraAssistantMessage(
            content=[ToolCall("call-1", "weather", {"city": "Tokyo"})],
            usage=Usage(input=12, output=5, total=17),
            **business_fields,
        ),
        AliraToolMessage(
            call_id="call-1",
            name="weather",
            content=[TextContent("sunny")],
            **business_fields,
        ),
        AliraUserMessage(content=[TextContent("continue")], **business_fields),
    ]
    before = deepcopy(messages)
    bot = make_profile_bot(
        provider=ProviderProfile(
            protocol=Config(default_value=protocol),
            api_key=InputParameter(path="$.api_key", default_value="test"),
        ),
        model=ModelProfile(
            model=Attribute(default_value="test"),
            max_tokens=InputParameter(path=token_path, default_value=100),
            supports_function_calling=Config(default_value=True),
        ),
    )
    bot.bind_tools([weather.get_schema()])
    if streaming:
        async for _ in bot.stream(messages):
            pass
        result = bot.get_last_completed_message()
    else:
        result = await bot.invoke(messages)
    assert result.content[0].text == "hello"

    assert messages == before
    assert len(requests) == 1
    for request in requests:
        serialized = json.dumps(request)
        assert "business-" not in serialized
        assert "message_uid" not in serialized
        assert not business_fields.keys() & request.keys()
        assert "call-1" in serialized and "sunny" in serialized
        assert "weather" in serialized and "Tokyo" in serialized
        assert all(
            "usage" not in message
            for message in request.get("messages", request.get("input", []))
        )
