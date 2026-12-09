"""Agent event names and foreground request results.

generation.create carries ReqRespDTO whose request contains the keyword
arguments of AgentHost.create_generation. Its handler assigns result to the
returned Generation, retaining the request for observers.

context.load.messages accepts user_uid, conversation_uid, platform and
previous_response_id in ReqRespDTO.request. Its handler assigns result to the
branch-ordered AliraMessage list; an empty list is a valid result. Callers use
get_result to propagate processing errors and cancellation.

context.save.messages accepts user_uid, conversation_uid, platform and an
ordered messages list in ReqRespDTO.request. Messages carry prepared node and
parent IDs; request plugins may modify them before storage. Compressed messages
use parent_id to identify the last ordinary node of their compressed prefix and
are stored separately.
The result is the number saved, including zero for an empty list. Each message
commits independently; a later failure does not roll back earlier messages.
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
