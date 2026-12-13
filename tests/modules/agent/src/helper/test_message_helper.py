"""Saving acknowledges event handling independently of response payloads."""

import asyncio

import pytest

from alira.kernel.comlink import bus, get_request, set_result
from alira.modules.agent.src.helper.message_helper import save_messages
from alira.modules.agent.src.shared.events import AGENT_CONTEXT_SAVE_MESSAGES

pytestmark = pytest.mark.usefixtures("agent_sources")


@pytest.mark.parametrize("response", [None, 0, "optional response"])
@pytest.mark.parametrize("accept", [False, True])
async def test_save_succeeds_after_handling_without_requiring_a_response(identity, response, accept):
    received = []

    @bus.subscribe(AGENT_CONTEXT_SAVE_MESSAGES, module="agent")
    async def handle(event):
        received.append(get_request(event))
        set_result(event, response)
        if accept:
            event.accept()

    messages = []
    assert await save_messages(messages, identity) is None
    assert len(received) == 1
    assert received[0].messages is messages


async def test_save_reports_no_handler_execution(identity):
    with pytest.raises(RuntimeError, match="No handler execution was recorded") as caught:
        await save_messages([], identity)
    diagnostic = str(caught.value)
    assert "agent.context.save.messages" in diagnostic
    assert "seen=[]" in diagnostic
    assert "error_stack=[]" in diagnostic
    assert "cancelled=False" in diagnostic


async def test_save_reports_execution_failure_even_when_a_response_was_written(identity):
    @bus.subscribe(AGENT_CONTEXT_SAVE_MESSAGES, module="agent")
    async def failing(event):
        set_result(event, "written before failure")
        raise ValueError("save handler failed")

    with pytest.raises(RuntimeError, match="save handler failed") as caught:
        await save_messages([], identity)
    assert "seen=['caller.failing']" in str(caught.value)
    assert "cancelled=False" in str(caught.value)


async def test_save_propagates_handler_cancellation(identity):
    @bus.subscribe(AGENT_CONTEXT_SAVE_MESSAGES, module="agent")
    async def cancelled(event):
        raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await save_messages([], identity)
