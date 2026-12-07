"""Agent event names and foreground request results.

generation.create accepts a dict of AgentHost.create_generation keyword
arguments. Its handler replaces event.context with the returned Generation;
callers inspect has_error before consuming the result.

context.load.messages accepts user_uid, conversation_uid, platform and
previous_response_id in a dict. Its handler replaces event.context with the
chronological AliraMessage list; an empty list is a valid result.
"""

AGENT_GENERATION_CREATE = "generation.create"
AGENT_GENERATION_RUN = "generation.run"
AGENT_GENERATION_SUSPEND = "generation.suspend"
AGENT_GENERATION_ABORT = "generation.abort"
AGENT_GENERATION_FINISH = "generation.finish"

AGENT_CONTEXT_LOAD_MESSAGES = "context.load.messages"
AGENT_CONTEXT_SAVE_MESSAGES = "context.save.messages"

AGENT_LOOP_PREPARE = "loop.prepare"
AGENT_LOOP_TOOLS = "loop.tools"
AGENT_LOOP_PERSIST = "loop.persist"
AGENT_LOOP_STREAM = "loop.stream"
