"""The three sequential Agent nodes. Apixis owns dispatch and state updates."""

import asyncio
from contextlib import aclosing
from dataclasses import replace
from typing import Annotated, TypedDict

from my_llm import ResponseFailedError

from alira.kernel.comlink import (
    AutoMerge, Command, KeepRef, ReqRespDTO, Reset, bus, check_event,
    get_graph_context, get_request, get_result,
)
from alira.shared import ModuleNotLoadedError

from ...helper.context_helper import (
    cut_compressed_context, divide_conversation_context, should_compress_context,
)
from ...helper.message_helper import save_messages
from ...shared.events import (
    AGENT_LOOP_PREPARE, AGENT_LOOP_TOOLS, GenerationRunRequest, LoopPrepareRequest,
    LoopToolsRequest, LoopToolsResponse,
)
from ...shared.model.identity import is_valid_conversation_identity
from ...shared.model.loop import GenerationOptions, LoopLimitError, LoopResult, LoopStream
from ...shared.model.message import (
    AliraAssistantMessage, AliraMessage, AliraSystemMessage, AliraToolMessage,
    AliraUserMessage, CompressedContext, TextContent, ToolCall,
)
from ..bot import AliraBot


class AgentState(TypedDict, total=False):
    """Append deltas without copying message contents. Only summaries replace history."""

    messages: Annotated[list[AliraMessage], AutoMerge(), KeepRef()]
    overflow: bool


class _InvalidReply(ValueError):
    """Invalid model output that can be retried before any tool is dispatched."""


def _retry_route(error: Exception) -> str | None:
    """Recognize provider errors without retrying unrelated request failures."""
    if isinstance(error, _InvalidReply):
        return "llm_call"
    # my-llm preserves SDK HTTP errors and exposes native stream failure details.
    details = error.details if isinstance(error, ResponseFailedError) else None
    code = getattr(error, "code", None)
    if isinstance(details, dict):
        failure = details.get("error") or details
        if isinstance(failure, dict):
            code = failure.get("code") or failure.get("type")
    if code in ("context_length_exceeded", "context_window_exceeded"):
        return "context_summary"
    if getattr(error, "status_code", None) == 400 and "prompt is too long" in str(error).lower():
        return "context_summary"
    if getattr(error, "status_code", None) == 429 or code in ("rate_limit_exceeded", "rate_limit_error"):
        return "llm_call"
    return None


class AgentNodes:
    """Own one bot and its execution resources for a single generation.

    Main and delegated agents share the same graph. Role and available tools
    are supplied for this run. No service, event core or tool manager is started.
    """

    def __init__(self, request: GenerationRunRequest) -> None:
        self.request = request
        self.generation = request.generation
        parameters = self.generation.loop_parameter
        self.config = parameters["config"]
        self.runtime = parameters["runtime"]
        self.context = parameters["context"]
        self.active_task: asyncio.Task | None = None
        self.node_id = self.generation.get_node_id("assistant")
        self.remaining_tokens = self.config["max_output_tokens"]
        self.emitted = False
        if self.remaining_tokens < 1:
            raise ValueError("max_output_tokens must be positive")
        if self.config["max_llm_calls"] <= self.runtime["llm_calls"]:
            raise ValueError("No model call budget remaining.")
        if self.config["max_llm_retries"] < 0:
            raise ValueError("max_llm_retries must be nonnegative")
        for key in ("compress_rate", "compress_trigger"):
            if not 0 <= self.config[key] <= 1:
                raise ValueError(f"{key} must be in [0, 1]")

    async def _save(self, messages: list[AliraMessage]) -> None:
        # A subscriber may have aborted this graph during the preceding await.
        if not get_graph_context().is_active:
            raise asyncio.CancelledError
        if self.persist:
            await save_messages(messages, self.generation.identity)
        self.leaf_id = messages[-1].node_id

    def _prepare_inputs(self) -> tuple[list[AliraMessage], list[AliraMessage]]:
        """Separate new input from loaded history without changing caller objects."""
        generation = self.generation
        identity = generation.identity
        self.persist = identity is not None and is_valid_conversation_identity(identity)
        messages = self.context["messages"] or []
        start = len(messages) - generation.input_count
        self.leaf_id = messages[start - 1].node_id if start else "-"
        self.prompts = list(self.request.system_prompt)
        inputs = []
        for message in messages[start:]:
            if isinstance(message, AliraSystemMessage):
                self.prompts.append(message)
                continue
            if not isinstance(message, AliraUserMessage) or message.name == "__COMPRESSOR__":
                # Stateless callers may supply a complete middleware transcript.
                # Persisted history is loaded once by GenerationManager instead.
                if self.persist:
                    raise ValueError("Only new user inputs can be saved by a generation.")
                inputs.append(message)
                continue
            inputs.append(replace(
                message, user_uid=generation.user_uid, conversation_uid=generation.conversation_uid,
                generation_id=generation.generation_id, node_id=generation.get_node_id("user"),
                parent_id=self.leaf_id,
            ))
        history = messages[:start]
        history.extend(inputs)
        return cut_compressed_context(history), inputs

    async def context_prepare(self, state: AgentState) -> Command:
        """Prepare current inputs once. Loaded history is already branch-selected."""
        self.active_task = asyncio.current_task()
        messages, inputs = self._prepare_inputs()
        options = GenerationOptions(
            api_key=self.config["api_key"], reasoning=self.config["enable_think"],
            max_tokens=self.config["max_output_tokens"],
        )
        options.update(self.request.parameters)
        event = await bus.post_and_wait(
            event_name=AGENT_LOOP_PREPARE,
            context=ReqRespDTO(request=LoopPrepareRequest(
                self.generation, list(messages), self.prompts, options,
                list(self.request.tools),
            )),
        )
        prepared: LoopPrepareRequest = get_request(check_event(event))
        if not prepared.messages:
            raise ValueError("Agent generation requires input or conversation history.")
        # A plugin can add transient context or replace history. Never persist
        # a summary of that private projection or anchor it to an unstored row.
        self.persist_summaries = self.persist and prepared.messages == messages
        self.bot = AliraBot(
            provider=self.config["models_provider"], model=self.config["model_name"],
            role_schema=self.context["role_definition"],
        )
        self.bot.bind_tools(prepared.tools)
        self.tools = {tool.name for tool in prepared.tools}
        self.prompts = prepared.system_prompt
        self.options = dict(prepared.parameters)
        if inputs:
            await self._save(inputs)
        self.generation.input_count = 0
        self.parent_id = self.leaf_id
        return Command(update={"messages": prepared.messages}, goto="context_summary")

    async def context_summary(self, state: AgentState) -> Command:
        """Compress a safe prefix on reported usage or a provider overflow."""
        self.active_task = asyncio.current_task()
        history = state["messages"]
        overflow = state.get("overflow", False)
        rate = self.config["compress_rate"]
        trigger = self.config["compress_trigger"]
        if not rate or not trigger:
            return Command(goto="llm_call")
        if not overflow:
            usage = next((
                msg.usage for msg in reversed(history) if isinstance(msg, AliraAssistantMessage)
            ), None)
            window = self.bot.llm.model.max_context_window.default_value
            if not should_compress_context(usage, window, trigger):
                return Command(goto="llm_call")

        prefix, tail = divide_conversation_context(history, int(len(history) * rate))
        if not prefix or (len(prefix) == 1 and prefix[0].name == "__COMPRESSOR__"):
            if overflow:
                raise self.runtime["errors"][-1]
            return Command(goto="llm_call")

        summary = await self.bot.compress(prefix, compress_schema=CompressedContext, **self.options)
        # Append to the selected leaf. Attaching directly to the compressed prefix
        # would make the existing tail a sibling, invisible after a cold reload.
        summary.node_id = f"{summary.message_uid}-user"
        summary.parent_id = self.leaf_id
        if tail:
            summary.extensions["retained_from_uid"] = tail[0].message_uid
        if self.persist_summaries:
            await self._save([summary])
            self.parent_id = summary.node_id
            if self.runtime["llm_calls"]:
                # A group cannot be both an ancestor and a child of this summary.
                self.node_id = f"{summary.message_uid}-alira"
        return Command(
            update={"messages": Reset([summary, *tail]), "overflow": False},
            goto="llm_call",
        )

    async def _generate(self, messages: list[AliraMessage]) -> AliraAssistantMessage:
        # Rebuild transient instructions after tools update the task or todo list.
        prompts = self.prompts
        goal, todos = self.context["goal"], self.context["todos"]
        if goal or todos:
            lines = [f"Goal: {goal}"] if goal else []
            lines.extend(f"- [{item['status']}] {item['content']}" for item in todos or [])
            prompts = [*prompts, AliraSystemMessage(content=[TextContent("\n".join(lines))])]
        if not self.request.stream:
            return await self.bot.invoke(messages, prompts, **self.options)

        async with aclosing(self.bot.stream(messages, prompts, **self.options)) as events:
            async for event in events:
                self.emitted = True
                await self.generation.stream_pipe.put(LoopStream(self.runtime["llm_calls"] + 1, event))
            # Read the instance-owned result before stream cleanup can yield.
            response = self.bot.get_last_completed_message()
            if response is None:
                raise _InvalidReply("Model stream ended without a completed message.")
            return response

    def _tool_calls(self, response: AliraAssistantMessage) -> list[ToolCall]:
        """Validate the entire batch before giving any executor a side effect."""
        if not response.content or all(
            isinstance(part, TextContent) and not part.text.strip() for part in response.content
        ):
            raise _InvalidReply("Empty assistant response.")
        calls = []
        seen = set()
        for part in response.content:
            if not isinstance(part, ToolCall):
                continue
            if not part.call_id or part.name not in self.tools:
                raise _InvalidReply("Tool call has no ID or requests an unavailable tool.")
            if part.call_id in seen:
                raise _InvalidReply("Duplicate tool call IDs.")
            seen.add(part.call_id)
            calls.append(part)
        return calls

    async def _execute_tools(self, calls: list[ToolCall]) -> list[AliraToolMessage]:
        """Ask a foreground executor for a complete, ordered tool batch."""
        generation = self.generation
        self.context["tool_calls"] = calls
        try:
            event = await bus.post_and_wait(
                event_name=AGENT_LOOP_TOOLS,
                context=ReqRespDTO(request=LoopToolsRequest(generation, calls)),
            )
            result: LoopToolsResponse | None = get_result(event)
            if result is None:
                raise ModuleNotLoadedError("tool")
            messages = result.messages
            if len(messages) != len(calls) or any(
                not isinstance(message, AliraToolMessage) or message.call_id != call.call_id
                for call, message in zip(calls, messages)
            ):
                raise ValueError("Tool results must match the requested call IDs in order.")
            return [
                replace(
                    message, user_uid=generation.user_uid, conversation_uid=generation.conversation_uid,
                    generation_id=generation.generation_id, node_id=self.node_id,
                    parent_id=self.parent_id,
                )
                for message in messages
            ]
        finally:
            self.context["tool_calls"] = None

    async def llm_call(self, state: AgentState) -> Command:
        """Generate and pair tool results before saving a new message delta."""
        self.active_task = asyncio.current_task()
        history = state["messages"]
        self.context["messages"] = history
        self.emitted = False
        limit = self.options.get("max_tokens")
        self.options["max_tokens"] = (
            min(self.remaining_tokens, limit) if isinstance(limit, int)
            else self.remaining_tokens
        )
        try:
            response = await self._generate(history)
            calls = self._tool_calls(response)
        except Exception as error:
            self.runtime["errors"].append(error)
            route = _retry_route(error)
            if self.emitted or route is None or self.runtime["retries"] >= self.config["max_llm_retries"]:
                raise
            overflow = route == "context_summary"
            if overflow and not (self.config["compress_trigger"] and self.config["compress_rate"]):
                raise
            if not overflow and not isinstance(error, _InvalidReply):
                await asyncio.sleep(5)
            self.runtime["retries"] += 1
            return Command(update={"overflow": overflow}, goto=route)

        self.runtime["llm_calls"] += 1
        if response.usage is not None and response.usage.output is not None:
            self.remaining_tokens -= response.usage.output
        # Assistant and tool rows in the same node share its external parent.
        response.node_id = self.node_id
        response.parent_id = self.parent_id
        delta: list[AliraMessage] = [response]
        if calls:
            delta.extend(await self._execute_tools(calls))
        await self._save(delta)
        if calls and (
            self.runtime["llm_calls"] >= self.config["max_llm_calls"]
            or self.remaining_tokens <= 0
        ):
            self.context["messages"] = history + delta
            raise LoopLimitError(LoopResult(
                self.generation, response, tuple(self.context["messages"]), self.runtime["llm_calls"],
            ))
        return Command(update={"messages": delta}, goto="context_summary" if calls else None)
