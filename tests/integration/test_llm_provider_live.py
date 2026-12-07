"""Opt-in provider smoke tests; credentials are supplied by the runner."""

import os

import pytest
from my_llm import Attribute, Config, InputParameter, MessageEvent, TextContent

from alira.modules.agent.src.core.bot import (
    AliraBot,
    BaseProvider,
    CustomProvider,
    ModelProfile,
    ProviderProfile,
)
from alira.modules.agent.src.core.context import generation_context
from alira.modules.agent.src.shared.model.generation import Generation
from alira.modules.agent.src.shared.model.message import AliraUserMessage

pytestmark = pytest.mark.skipif(
    not all(
        os.environ.get(name)
        for name in ("ALIRA_LIVE_PROTOCOL", "ALIRA_LIVE_MODEL", "ALIRA_LIVE_API_KEY")
    ),
    reason="Set ALIRA_LIVE_PROTOCOL, ALIRA_LIVE_MODEL and ALIRA_LIVE_API_KEY to enable paid tests",
)


@pytest.fixture
def live_generation():
    with generation_context(
        Generation(
            identity={
                "id": "live-test",
                "name": "Live Test",
                "platform": "test",
                "conversation_uid": "live-conversation",
            }
        )
    ):
        yield


@pytest.mark.parametrize("streaming", [False, True])
async def test_live_chat(streaming, live_generation):
    protocol = os.environ["ALIRA_LIVE_PROTOCOL"]
    token_paths = {
        "openai_chat": "$.max_completion_tokens",
        "openai_responses": "$.max_output_tokens",
        "anthropic": "$.max_tokens",
    }
    endpoint = os.environ.get("ALIRA_LIVE_ENDPOINT")
    BaseProvider.register(
        CustomProvider(
            name="live-test",
            profile=ProviderProfile(
                protocol=Config(default_value=protocol),
                base_url=Config(default_value=endpoint) if endpoint else None,
                models=Attribute(
                    default_value=[
                        ModelProfile(
                            model=Attribute(
                                default_value=os.environ["ALIRA_LIVE_MODEL"]
                            ),
                            max_tokens=InputParameter(
                                path=token_paths[protocol],
                                default_value=100,
                            ),
                        )
                    ]
                ),
            ),
        ),
        replace_existing=True,
    )
    bot = AliraBot(
        provider="live-test",
        model=os.environ["ALIRA_LIVE_MODEL"],
    )
    history = [AliraUserMessage(content=[TextContent("Reply with exactly: OK")])]
    if streaming:
        async for event in bot.stream(
            history, api_key=os.environ["ALIRA_LIVE_API_KEY"]
        ):
            assert isinstance(event, MessageEvent)
        assert bot.get_last_completed_message().content
    else:
        assert (
            await bot.invoke(history, api_key=os.environ["ALIRA_LIVE_API_KEY"])
        ).content
