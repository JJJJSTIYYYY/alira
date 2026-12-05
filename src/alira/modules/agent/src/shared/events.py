"""Agent loop extension points using the kernel bus's foreground completion.

The Agent publishes these events; modules subscribe during startup and remove
their subscriptions during shutdown. Payload contracts live in shared.model.loop.
Constants contain local names; the bus prefixes publications with agent and
subscribers select module="agent". Subscription groups follow their call sites.
All events use post_and_wait, which correlates by event ID. Handlers may mutate
only the documented preparation fields or tool execution result. Stream and
persistence payloads are read-only. Handler failures abort the run.

No listener is required for preparation, persistence or stream observation.
TOOLS requires an executor whenever the model requests tools. Background
handlers cannot supply preparation/tool results or acknowledge persistence.
Cancellation/timeout stops the caller's wait, not an already admitted handler;
subscribers own their side effects and resource cleanup. Requests are not retried.
"""

from alira.modules.agent.src.shared.model.loop import (
    GenerationOptions,
    LoopLimitError,
    LoopPersist,
    LoopPrepare,
    LoopResult,
    LoopStream,
    LoopTools,
)

AGENT_LOOP_PREPARE = "loop.prepare"
AGENT_LOOP_TOOLS = "loop.tools"
AGENT_LOOP_PERSIST = "loop.persist"
AGENT_LOOP_STREAM = "loop.stream"

__all__ = [
    "AGENT_LOOP_PERSIST",
    "AGENT_LOOP_PREPARE",
    "AGENT_LOOP_STREAM",
    "AGENT_LOOP_TOOLS",
    "GenerationOptions",
    "LoopLimitError",
    "LoopPersist",
    "LoopPrepare",
    "LoopResult",
    "LoopStream",
    "LoopTools",
]
