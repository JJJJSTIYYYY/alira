"""Run Agent SDK calls with the generation context required by AliraBot."""

import pytest

from alira.modules.agent.src.shared.model.generation import Generation, generation_context


@pytest.fixture(autouse=True)
def agent_generation():
    generation = Generation(identity={
        "id": "sdk-user", "name": "SDK User", "platform": "test",
        "conversation_uid": "sdk-conversation",
    })
    with generation_context(generation):
        yield generation
