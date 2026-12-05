"""Sequential Agent orchestration using AliraBot and module-owned bus events."""

import asyncio
from contextlib import aclosing
from dataclasses import replace
from typing import Any, cast

from alira.kernel.comlink import EventType, bus
from alira.modules.agent.src.core.bot.alira_bot import AliraBot
from alira.modules.agent.src.helper.context_helper import (
    cut_compressed_context,
    divide_conversation_context,
    should_compress_context,
)
from alira.modules.agent.src.shared.events import (
    AGENT_LOOP_PERSIST,
    AGENT_LOOP_PREPARE,
    AGENT_LOOP_STREAM,
    AGENT_LOOP_TOOLS,
    GenerationOptions,
    LoopLimitError,
    LoopPersist,
    LoopPrepare,
    LoopResult,
    LoopStream,
    LoopTools,
)
from alira.modules.agent.src.shared.model.generation import (
    Generation,
    generation_context,
)
from alira.modules.agent.src.shared.model.message import (
    AliraAssistantMessage,
    AliraMessage,
    AliraToolMessage,
    CompressedContext,
    ToolCall,
)
from alira.modules.agent.src.shared.model.tools import ToolExecution
from alira.shared import ModuleNotLoaded, ModuleNotLoadedError


async def _dispatch(
    event_name: str, payload: LoopPrepare | LoopTools | LoopPersist | LoopStream,
) -> None:
    event = await bus.post_and_wait(
        event_name=event_name, event_type=EventType.TRANSIENT, context=payload,
    )
    if event is None:
        raise asyncio.CancelledError
    if event.has_error:
        failure = event.error_stack[0]
        raise RuntimeError(
            f"{event_name}: {failure.handler_name}: "
            f"{failure.exception_type}: {failure.message}"
        )


class AgentLoop:
    """Own one bot's sequential model/tool cycle without a graph runtime.

    The kernel owns the running bus. This object starts no services, registers
    no subscriptions and creates no background tasks. The caller owns the run
    task and cancels/joins it before module shutdown. Use one loop per bot and
    do not call that bot separately while a run is active.
    """

    def __init__(
        self,
        bot: AliraBot,
        *,
        max_llm_calls: int = 32,
        compress_trigger: float | None = 0.8,
        keep_tail_messages: int = 8,
        compress_schema: type | dict[str, Any] | None = CompressedContext,
    ) -> None:
        """Configure the cycle; model profiles, role and tools belong to bot.

        Args:
            bot: Exclusively used AliraBot with role/tools already bound.
            max_llm_calls: Positive regular model call budget. Requested tools
                still finish after the final allowed call; a further model call
                raises LoopLimitError. Compression is not counted in this budget.
            compress_trigger: Usage.total / model context window threshold in
                [0, 1]. None disables compression. Zero compresses on any positive
                usage. Only the latest regular response in this run is examined.
            keep_tail_messages: Initial number of messages to retain during
                compression. The existing divider adjusts the split to preserve
                latest user input and complete tool exchanges.
            compress_schema: Schema forwarded to AliraBot.compress; defaults to
                CompressedContext. None requests a free-text summary.

        Raises:
            ValueError: A budget, threshold or tail length is out of range.
        """
        if max_llm_calls < 1:
            raise ValueError("max_llm_calls must be positive")
        if compress_trigger is not None and not 0 <= compress_trigger <= 1:
            raise ValueError("compress_trigger must be in [0, 1] or None")
        if keep_tail_messages < 0:
            raise ValueError("keep_tail_messages must be nonnegative")
        self.bot = bot
        self.max_llm_calls = max_llm_calls
        self.compress_trigger = compress_trigger
        self.keep_tail_messages = keep_tail_messages
        self.compress_schema = compress_schema
        self._running = False

    async def run(
        self,
        messages: list[AliraMessage],
        *,
        generation: Generation,
        system_prompt: list[AliraMessage] | None = None,
        parameters: GenerationOptions | None = None,
        stream: bool = True,
    ) -> LoopResult:
        """Prepare context, generate, execute tools and finish on a plain reply.

        Args:
            messages: Chronological history including current user input. The
                input list and message objects are not modified by the loop.
                A preparation subscriber may replace history for regeneration.
            generation: Fresh running Generation bound for all model calls and
                events. Finished only after the final persistence hook completes;
                any error or cancellation marks it aborted. Never reuse a run.
            system_prompt: Runtime-only fixed/dynamic instructions, separate from
                history and persistence. The bot adds its bound role itself.
            parameters: Typed AliraBot overrides, also forwarded to compression.
                The mapping is copied before publishing the preparation request.
            stream: When True, forward native AliraBot events through
                AGENT_LOOP_STREAM with backpressure. When False, use invoke.

        Returns:
            The final assistant response, active history and regular call count.
            New assistant/tool/summary messages are delivered to the persistence
            hook. With no persistence subscriber they remain in memory only.

        Raises:
            RuntimeError: Concurrent use of this loop, a consumed generation,
                or a foreground event handler failure.
            ModuleNotLoadedError: A tool batch has no execution subscriber.
            ValueError: A tool result batch is incomplete or miscorrelated.
            LoopLimitError: No final reply within the model call budget.

        Model/compression errors propagate without application-level retries.
        Use asyncio.timeout around run for an overall deadline. Cancellation
        closes the model stream and restores generation context. Already admitted
        bus handlers continue under their owning modules; they are not rolled
        back or automatically cancelled. Earlier persistence is not rolled back.
        """
        if self._running:
            raise RuntimeError("This AgentLoop is already running.")
        if generation.status != "running":
            raise RuntimeError("AgentLoop requires a fresh running Generation.")
        self._running = True
        try:
            with generation_context(generation):
                result = await self._run(
                    messages, generation, system_prompt, parameters, stream,
                )
                generation.status = "finished"
                return result
        except BaseException:
            generation.status = "aborted"
            raise
        finally:
            self._running = False

    async def _run(
        self,
        messages: list[AliraMessage],
        generation: Generation,
        system_prompt: list[AliraMessage] | None,
        parameters: GenerationOptions | None,
        stream: bool,
    ) -> LoopResult:
        prepared = LoopPrepare(
            generation, list(messages), list(system_prompt or []),
            dict(parameters or {}),
        )
        await _dispatch(AGENT_LOOP_PREPARE, prepared)
        history = list(cut_compressed_context(prepared.messages))
        prompts = prepared.system_prompt
        options = prepared.parameters
        usage = None

        for llm_call in range(1, self.max_llm_calls + 1):
            if self.compress_trigger is not None and should_compress_context(
                usage, self.bot.llm.model.max_context_window.default_value,
                self.compress_trigger,
            ):
                prefix, tail = divide_conversation_context(
                    history, max(0, len(history) - self.keep_tail_messages),
                )
                if prefix:
                    summary = await self.bot.compress(
                        prefix, compress_schema=self.compress_schema, **options,
                    )
                    summary = replace(
                        summary,
                        user_uid=generation.user_uid,
                        conversation_uid=generation.conversation_uid,
                        generation_id=generation.generation_id,
                        node_id=f"{summary.message_uid}-user",
                        parent_id=prefix[-1].node_id,
                    )
                    history = [summary, *tail]
                    await self._persist(generation, [summary], history)

            if stream:
                async with aclosing(self.bot.stream(
                    history, prompts, **options,
                )) as events:
                    async for event in events:
                        await _dispatch(
                            AGENT_LOOP_STREAM, LoopStream(generation, llm_call, event),
                        )
                    # Read before cleanup can yield: the result is per instance.
                    response = cast(
                        AliraAssistantMessage, self.bot.get_last_completed_message(),
                    )
            else:
                response = await self.bot.invoke(history, prompts, **options)

            usage = response.usage
            history.append(response)
            await self._persist(generation, [response])
            calls = [part for part in response.content if isinstance(part, ToolCall)]
            if not calls:
                return LoopResult(generation, response, tuple(history), llm_call)

            request = LoopTools(generation, ToolExecution(calls))
            await _dispatch(AGENT_LOOP_TOOLS, request)
            results = request.execution.result
            if isinstance(results, ModuleNotLoaded):
                raise ModuleNotLoadedError(results.module_name)
            if not isinstance(results, list) or len(results) != len(calls) or any(
                not isinstance(message, AliraToolMessage)
                or message.call_id != call.call_id
                for call, message in zip(calls, results)
            ):
                raise ValueError("Tool results must match the requested call IDs in order.")
            tool_messages = [
                replace(
                    message,
                    user_uid=generation.user_uid,
                    conversation_uid=generation.conversation_uid,
                    generation_id=generation.generation_id,
                    node_id=generation.get_node_id("tool"),
                    parent_id=response.node_id,
                )
                for message in results
            ]
            history.extend(tool_messages)
            await self._persist(generation, tool_messages)

        raise LoopLimitError(LoopResult(
            generation, response, tuple(history), self.max_llm_calls,
        ))

    async def _persist(
        self,
        generation: Generation,
        messages: list[AliraMessage],
        history: list[AliraMessage] | None = None,
    ) -> None:
        await _dispatch(
            AGENT_LOOP_PERSIST,
            LoopPersist(
                generation, tuple(messages),
                tuple(history) if history is not None else None,
            ),
        )
