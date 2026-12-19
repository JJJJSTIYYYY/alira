"""Application role and tool binding around my-llm-py's middleware interface."""

from __future__ import annotations

import json
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import replace
from types import EllipsisType
from typing import Any, AsyncGenerator, Self

import yaml
from my_llm import Omit, ReasoningEffort
from pydantic import TypeAdapter

from alira.modules.agent.src.core.bot.provider import BaseProvider
from alira.modules.agent.src.core.context import get_generation
from alira.modules.agent.src.helper.context_helper import cut_compressed_context
from alira.modules.agent.src.shared.model.controller import RoleDefinition
from alira.modules.agent.src.shared.model.message import *
from alira.modules.agent.src.shared.model.tools import *
from alira.modules.agent.src.shared.prompt.compressor import (
    SYSTEM_COMPRESS_NO_STRUCTURE,
    SYSTEM_COMPRESS_WITH_TOOL,
    SYSTEM_COMPRESS_WITHOUT_TOOL,
    USER_COMPRESS_PROMPT,
)


class AliraBot:
    """Use my-llm-py profiles and middleware messages/tools for every provider.

    Profiles configure model/connection behavior; my-llm-py owns per-request SDK clients,
    protocol conversion, stream assembly and terminal validation.
    """

    def __init__(
        self,
        *,
        provider: str,
        model: str,
        role_schema: RoleDefinition | None = None,
    ) -> None:
        """Select a registered provider, an exact model ID and an optional role.

        Args:
            provider: Registered provider name. Register custom catalogues through
                BaseProvider before constructing the bot.
            model: Exact model ID in the provider's catalogue.
            role_schema: Optional RoleDefinition, copied through bind_role_schema.

        Raises:
            ValueError: The provider or model is unknown.
            TypeError: The role definition is invalid.

        Profile resolution errors propagate from my-llm-py before inference.
        """
        self.provider = BaseProvider.get(provider)
        self.llm = self.provider.create_llm(model)
        self.model = self.llm.model.model.default_value
        self.role_schema = None
        self.last_completed_message: AliraAssistantMessage | None = None
        self._tool_schemas: list[FunctionTool] = []
        self._tool_permissions: set[str] | None = None
        self._filtered_tool_schemas: list[FunctionTool] = []
        if role_schema is not None:
            self.bind_role_schema(role_schema)

    @property
    def name(self) -> str:
        """Return the trimmed role name, or ``"assistant"`` without a role."""
        return self.role_schema["name"].strip() if self.role_schema else "assistant"

    def bind_role_schema(self, role_schema: RoleDefinition) -> Self:
        """Replace the assistant role with an isolated copy of a schema.

        Args:
            role_schema: Dictionary with a non-empty string name, a string
                definition, and an optional string or None tag.

        Returns:
            This bot, allowing chained configuration calls.

        Raises:
            TypeError: The schema or one of its required fields is invalid.
        """
        if (
            not isinstance(role_schema, dict)
            or not isinstance(role_schema.get("name"), str)
            or not role_schema["name"].strip()
            or not isinstance(role_schema.get("definition"), str)
            or role_schema.get("tag") is not None
            and not isinstance(role_schema["tag"], str)
        ):
            raise TypeError("role_schema must be a RoleDefinition object")
        self.role_schema = deepcopy(role_schema)
        return self

    @property
    def tool_schemas(self) -> list[FunctionTool]:
        """Return an independent copy of the currently bound function schemas."""
        return deepcopy(self._tool_schemas)

    def _filter_tools(self) -> None:
        """Refresh the active schemas after bindings or permissions change."""
        self._filtered_tool_schemas = (
            self._tool_schemas
            if self._tool_permissions is None
            else [
                tool for tool in self._tool_schemas
                if tool.name in self._tool_permissions
            ]
        )

    def bind_tools(
        self,
        tool_set: Iterable[FunctionTool],
    ) -> Self:
        """Replace the function tools available to subsequent requests.

        Args:
            tool_set: Iterable of validated my-llm-py FunctionTool schemas with
                unique names, guaranteed by the caller. The iterable is consumed
                once. An empty iterable clears the current tools. Binding keeps
                the current permission selection; all tools are allowed by default.

        Returns:
            This bot, allowing chained configuration calls.

        Example:
            bot.bind_tools([weather.get_schema()]).set_tool_permission({"weather"})
        """
        self._tool_schemas = list(tool_set)
        self._filter_tools()
        return self

    def set_tool_permission(
        self,
        tool_permission_set: set[str] | None = None,
    ) -> Self:
        """Select which bound functions are offered to subsequent model requests.

        Args:
            tool_permission_set: Allowed function names. None selects all bound
                tools; an empty set selects none. Unknown names are ignored.
                The selection is copied and retained when tools are rebound.

        Returns:
            This bot, allowing chained configuration calls. The full bound schema
            collection remains available through tool_schemas.

        This selection controls model tool declarations. Tool execution remains
        the responsibility of the caller.
        """
        self._tool_permissions = (
            None if tool_permission_set is None else tool_permission_set.copy()
        )
        self._filter_tools()
        return self

    def _to_prompt(self) -> list[AliraSystemMessage] | None:
        """Build a role system message, or return None when no role is bound."""
        name = self.role_schema["name"] if self.role_schema else ""
        definition = self.role_schema["definition"] if self.role_schema else ""
        tag = (self.role_schema.get("tag") or "") if self.role_schema else ""
        if not definition.strip() and not name.strip() and not tag.strip():
            return None

        structured = "ROLE DEFINITION\n"
        if name.strip():
            structured += f"- NAME: {name.strip()}\n"
        if tag.strip():
            structured += f"- TAG: {tag.strip()}\n"
        if definition.strip():
            structured += f"- DESCRIPTION: {definition.strip()}\n"

        return [AliraSystemMessage(
            role="system",
            content=[TextContent(structured)],
        )]

    def _messages(
        self, messages: list[AliraMessage], fixed_system_prompt: list[AliraMessage] | None
    ) -> list[AliraMessage]:
        """Order fixed prompts, the role prompt and history from the last summary."""
        history = cut_compressed_context(messages)
        if fixed_system_prompt is not None and not isinstance(fixed_system_prompt, list):
            raise TypeError("system_prompt must be a list or None")
        result = list(fixed_system_prompt or [])
        result.extend(self._to_prompt() or [])
        result.extend(history)
        return result

    def _get_parent_id(self, messages: list[AliraMessage]) -> str:
        if not messages:
            return '-'
        return messages[-1].node_id

    def _fill_business_extension(
        self, message: AliraMessage, parent_id: str = '-', role: str = 'assistant',
    ) -> None:
        """Fill generation identity and node fields."""
        generation = get_generation()
        user_uid = generation.user_uid
        conversation_uid = generation.conversation_uid
        generation_id = generation.generation_id
        node_id = generation.get_node_id(role)
        message.user_uid = user_uid
        message.conversation_uid = conversation_uid
        message.generation_id = generation_id
        message.node_id = node_id
        message.parent_id = parent_id

    async def invoke(
        self,
        messages: list[AliraMessage],
        system_prompt: list[AliraMessage] | None = None,
        *,
        api_key: str | Omit | None = None,
        max_tokens: int | Omit | None | EllipsisType = ...,
        reasoning: bool | None = None,
        reasoning_effort: ReasoningEffort = "none",
        extra_headers: dict[str, str | Omit] | Omit | None = None,
        extra_body: dict[str, Any] | Omit | None = None,
        previous_response_id: str | Omit | None = None,
    ) -> AliraAssistantMessage:
        """Generate an Alira assistant message using the configured tool selection.

        Args:
            messages: Conversation history in application middleware message form.
                Only the last message named __COMPRESSOR__ and subsequent messages
                are sent when a compressed summary is present.
            system_prompt: Optional fixed prompts placed before the bound role
                prompt and history. The input lists are not modified.
            api_key: Authentication override for this call. None inherits the
                profile value; omit removes it.
            max_tokens: Positive output limit. Leaving it unspecified (...) inherits
                the profile default. None is forwarded explicitly; omit removes
                the configured target key.
            reasoning: Enable reasoning with medium effort when no effort is given.
                False conflicts with a non-"none" reasoning_effort.
            reasoning_effort: Requested reasoning level: none, low, medium, high,
                xhigh or max, subject to the model's configured support and mapping.
            extra_headers: Request headers merged over profile defaults by key.
                None inherits defaults; omit clears them. An omit value removes
                an individual header.
            extra_body: Native generation options merged over profile defaults by
                key. Managed fields such as model, messages and tools cannot be
                replaced. None inherits defaults; omit clears them. Individual
                option values may also use omit to remove configured keys.
            previous_response_id: Server-side history ID for openai_responses.
                None or omit leaves it out. Other upstream protocols handle it
                according to the configured semantic-loss policy.

        Configure tools through bind_tools and set_tool_permission. Provider
        defaults belong in profiles.

        Returns:
            A complete AliraAssistantMessage. Function calls are returned as
            content for the caller to execute. Application fields come from the
            active generation_context; parent_id comes from the last input node,
            or '-' for empty history. usage is the middleware's request-owned
            Usage model, or None when no counters were reported.
            The same result is available through get_last_completed_message().

        Raises:
            TypeError: messages or a supplied system_prompt is not a list.
            RuntimeError: No generation_context is bound when filling the result.

        Validation, provider and generation errors from my-llm-py propagate.
        """
        self.last_completed_message = None
        parent_id = self._get_parent_id(messages)
        completed_message = AliraAssistantMessage.from_middleware(
            await self.llm.generate(
                messages=self._messages(messages, system_prompt),
                tools=self._filtered_tool_schemas,
                stream=False,
                api_key=api_key,
                reasoning=reasoning,
                reasoning_effort=reasoning_effort,
                extra_headers=extra_headers,
                extra_body=extra_body,
                previous_response_id=previous_response_id,
                **({} if max_tokens is ... else {"max_tokens": max_tokens}),
            )
        )
        self._fill_business_extension(completed_message, parent_id)
        self.last_completed_message = completed_message
        return completed_message

    async def stream(
        self,
        messages: list[AliraMessage],
        system_prompt: list[AliraMessage] | None = None,
        *,
        api_key: str | Omit | None = None,
        max_tokens: int | Omit | None | EllipsisType = ...,
        reasoning: bool | None = None,
        reasoning_effort: ReasoningEffort = "none",
        extra_headers: dict[str, str | Omit] | Omit | None = None,
        extra_body: dict[str, Any] | Omit | None = None,
        previous_response_id: str | Omit | None = None,
    ) -> AsyncGenerator[AliraMessageEvent, None]:
        """Yield middleware events and publish a completed application message.

        Args:
            messages: Conversation history in application middleware message form.
                Only the last message named __COMPRESSOR__ and subsequent messages
                are sent when a compressed summary is present.
            system_prompt: Optional fixed prompts placed before the bound role
                prompt and history. The input lists are not modified.
            api_key: Authentication override for this call. None inherits the
                profile value; omit removes it.
            max_tokens: Positive output limit. Leaving it unspecified (...) inherits
                the profile default. None is forwarded explicitly; omit removes
                the configured target key.
            reasoning: Enable reasoning with medium effort when no effort is given.
                False conflicts with a non-"none" reasoning_effort.
            reasoning_effort: Requested reasoning level: none, low, medium, high,
                xhigh or max, subject to the model's configured support and mapping.
            extra_headers: Request headers merged over profile defaults by key.
                None inherits defaults; omit clears them. An omit value removes
                an individual header.
            extra_body: Native generation options merged over profile defaults by
                key. Managed fields such as model, messages and tools cannot be
                replaced. None inherits defaults; omit clears them. Individual
                option values may also use omit to remove configured keys.
            previous_response_id: Server-side history ID for openai_responses.
                None or omit leaves it out. Other upstream protocols handle it
                according to the configured semantic-loss policy.

        Configure tools through bind_tools and set_tool_permission. Provider
        defaults belong in profiles.

        Yields:
            Middleware AliraMessageEvent objects from the underlying stream.
            After successful exhaustion and resource cleanup, retrieve the
            completed AliraAssistantMessage through get_last_completed_message().
            Its identity, node and parent fields come from the current generation;
            usage is preserved from stream.result as Usage or None. Early closure,
            cancellation or failure leaves that result unset. Consume the generator
            inside generation_context.

        Raises:
            TypeError: messages or a supplied system_prompt is not a list.

        The underlying stream closes on exhaustion, failure or cancellation. Use
        contextlib.aclosing when the consumer may stop early, so leaving its scope
        also closes this generator and the underlying response. Library validation
        and generation errors propagate while iterating.

        Example:
            from contextlib import aclosing

            async with aclosing(bot.stream(messages)) as events:
                async for event in events:
                    handle(event)
            answer = bot.get_last_completed_message()
        """
        self.last_completed_message = None
        parent_id = self._get_parent_id(messages)
        streaming: AliraMessageStream = await self.llm.generate(
            messages=self._messages(messages, system_prompt),
            tools=self._filtered_tool_schemas,
            stream=True,
            api_key=api_key,
            reasoning=reasoning,
            reasoning_effort=reasoning_effort,
            extra_headers=extra_headers,
            extra_body=extra_body,
            previous_response_id=previous_response_id,
            **({} if max_tokens is ... else {"max_tokens": max_tokens}),
        )
        async with streaming:
            async for streaming_chunk in streaming:
                yield streaming_chunk
        completed_message = AliraAssistantMessage.from_middleware(streaming.result)
        self._fill_business_extension(completed_message, parent_id)
        self.last_completed_message = completed_message

    async def generate_json(
        self,
        messages: list[AliraMessage],
        system_prompt: list[AliraMessage] | None = None,
        *,
        schema: type | dict[str, Any],
        fake_tool_name: str = None,
        max_retries: int = 0,
        api_key: str | Omit | None = None,
        max_tokens: int | Omit | None | EllipsisType = ...,
        reasoning: bool | None = None,
        reasoning_effort: ReasoningEffort = "none",
        extra_headers: dict[str, str | Omit] | Omit | None = None,
        extra_body: dict[str, Any] | Omit | None = None,
        previous_response_id: str | Omit | None = None,
    ) -> AliraAssistantMessage:
        """Generate a JSON object through the library's structured-output API.

        Args:
            messages: Conversation history in application middleware message form.
                Only the last message named __COMPRESSOR__ and subsequent messages
                are sent when a compressed summary is present.
            system_prompt: Optional fixed prompts placed before the bound role
                prompt and history. The input lists are not modified.
            schema: JSON Schema dictionary or a Pydantic-supported object type,
                such as a BaseModel, dataclass or TypedDict. The root must describe
                an object. The library validates the generated object against its
                JSON Schema without coercion; Python-only validators do not run.
            max_retries: Additional attempts after JSON or schema errors. Must be a
                nonnegative integer; 0 allows only the initial attempt. Independent
                of SDK connection retries configured in the profile.
            api_key: Authentication override for this call. None inherits the
                profile value; omit removes it.
            max_tokens: Positive output limit. Leaving it unspecified (...) inherits
                the profile default. None is forwarded explicitly; omit removes
                the configured target key.
            reasoning: Enable reasoning with medium effort when no effort is given.
                False conflicts with a non-"none" reasoning_effort.
            reasoning_effort: Requested reasoning level: none, low, medium, high,
                xhigh or max, subject to the model's configured support and mapping.
            extra_headers: Request headers merged over profile defaults by key.
                None inherits defaults; omit clears them. An omit value removes
                an individual header.
            extra_body: Native generation options merged over profile defaults by
                key. Managed fields such as model, messages and tools cannot be
                replaced. None inherits defaults; omit clears them. Individual
                option values may also use omit to remove configured keys.
            previous_response_id: Server-side history ID for openai_responses.
                None or omit leaves it out. Other upstream protocols handle it
                according to the configured semantic-loss policy.

        Returns:
            An AliraAssistantMessage whose final content block is TextContent
            containing the validated JSON object. Preceding text and reasoning
            are retained under the model's protocol capabilities. Application
            fields come from the current generation_context. parent_id
            comes from the last input node, or '-' for empty history. The same
            result is available through get_last_completed_message().
            The library selects a synthetic output tool or a JSON-only prompt from
            the model capabilities. Bound business tools are not supplied or executed.
            The complete response is consumed and its resources are closed before
            returning. usage is the middleware's Usage model accumulated across
            all attempts, or None when no counters were reported.

        Raises:
            TypeError: messages or system_prompt is not a list, or schema is not a
                dictionary or a supported Python type.
            RuntimeError: No generation_context is bound when filling the result.
            ValueError: The schema is unsupported or does not describe an object,
                or no valid JSON object is produced within the allowed attempts.

        Library configuration, validation and provider errors propagate unchanged.

        Example:
            result = await bot.generate_json(
                messages,
                schema={
                    "type": "object",
                    "properties": {"answer": {"type": "string"}},
                    "required": ["answer"],
                },
                max_retries=1,
            )
        """
        self.last_completed_message = None
        parent_id = self._get_parent_id(messages)
        completed_message = AliraAssistantMessage.from_middleware(
            await self.llm.generate_json(
                messages=self._messages(messages, system_prompt),
                schema=schema,
                fake_tool_name=fake_tool_name,
                max_retries=max_retries,
                api_key=api_key,
                reasoning=reasoning,
                reasoning_effort=reasoning_effort,
                extra_headers=extra_headers,
                extra_body=extra_body,
                previous_response_id=previous_response_id,
                **({} if max_tokens is ... else {"max_tokens": max_tokens}),
            )
        )
        self._fill_business_extension(completed_message, parent_id)
        self.last_completed_message = completed_message
        return completed_message

    def reuseable(self, new_provider: str, new_model: str) -> bool:
        """Compare provider and model IDs using this bot's middleware protocol."""
        return self.llm.compare(new_provider, new_model, "middleware")

    async def compress(
        self,
        messages: list[AliraMessage],
        compressor_system_prompt: list[AliraMessage] | None = None,
        *,
        compress_schema: type | dict[str, Any] | None = None,
        max_retries: int = 0,
        api_key: str | Omit | None = None,
        max_tokens: int | Omit | None | EllipsisType = ...,
        reasoning: bool | None = None,
        reasoning_effort: ReasoningEffort = "none",
        extra_headers: dict[str, str | Omit] | Omit | None = None,
        extra_body: dict[str, Any] | Omit | None = None,
        previous_response_id: str | Omit | None = None,
    ) -> AliraCompressedMessage:
        """Summarize every supplied message as a compressed user message.

        Args:
            messages: Nonempty context fragment already selected by the divider.
                All messages are sent without further splitting or summary
                trimming. Roles, images, reasoning feedback, tool calls and
                results are retained under the model's protocol capabilities.
                Each message is shallow-copied with a trailing message_uid text
                marker for provenance; its original content parts are shared.
            compressor_system_prompt: Optional replacement for the built-in
                compression system prompt. When None, select the prompt from
                shared.prompt.compressor for free text, structured tool output
                or structured text output according to compress_schema and the
                model's resolved function-calling capability. The built-in user
                compression instruction is always appended. The bot's bound role
                prompt and business tools are not included.
            compress_schema: None uses MyLLM.generate for a free-text summary.
                Otherwise MyLLM.generate_json uses this object schema.
                CompressedContext output uses its tagged message format; other
                schemas retain every field in tagged sections, with nested values
                rendered as YAML. Only the final content block is read as JSON;
                preceding response text and reasoning are excluded from the summary.
            max_retries: JSON generation retries; only used with compress_schema.
            api_key: Per-call authentication, as in invoke.
            max_tokens: Output limit, as in invoke. Unspecified (...) inherits the
                profile default; None and omit retain their usual meanings.
            reasoning: Enable or disable reasoning, as in invoke.
            reasoning_effort: Reasoning effort, as in invoke.
            extra_headers: Per-call header overrides, as in invoke.
            extra_body: Per-call native generation options, as in invoke.
            previous_response_id: Server-side Responses history ID, as in invoke.

        Returns:
            A new AliraCompressedMessage summarizing all supplied messages.
            Its business fields come from the current generation_context, using
            a user node ID and the last supplied message's node_id as parent_id.
            Summary length is controlled by the generation API's max_tokens.
            Input messages, prompts and tool permissions are not modified.
            get_last_completed_message() exposes the compression assistant result
            with its native Usage and current generation_context's application
            fields; parent_id comes from the last supplied message.

        Raises:
            TypeError: compressor_system_prompt is not a list or None.
            ValueError: messages is empty.
            RuntimeError: No generation_context is bound when filling the result.

        Schema, configuration, provider and cancellation errors propagate from
        the selected generation API.
        """
        self.last_completed_message = None
        if not messages:
            raise ValueError("messages must not be empty")
        if compressor_system_prompt is None:
            if compress_schema is None:
                system_prompt = SYSTEM_COMPRESS_NO_STRUCTURE
            elif self.llm.resolved_profile.get("supports_function_calling", False):
                system_prompt = SYSTEM_COMPRESS_WITH_TOOL.format(
                    tool_name="build_compressed_context"
                )
            else:
                system_prompt = SYSTEM_COMPRESS_WITHOUT_TOOL
            compressor_system_prompt = [AliraSystemMessage(content=[TextContent(system_prompt)])]
        elif not isinstance(compressor_system_prompt, list):
            raise TypeError("compressor_system_prompt must be a list or None")

        request_messages = list(compressor_system_prompt)
        request_messages.extend(
            replace(message, content=[
                *message.content, TextContent(f"[message_uid={message.message_uid}]")
            ])
            for message in messages
        )
        request_messages.append(AliraUserMessage(content=[TextContent(USER_COMPRESS_PROMPT)]))
        options = {
            "api_key": api_key,
            "reasoning": reasoning,
            "reasoning_effort": reasoning_effort,
            "extra_headers": extra_headers,
            "extra_body": extra_body,
            "previous_response_id": previous_response_id,
            **({} if max_tokens is ... else {"max_tokens": max_tokens}),
        }
        if compress_schema is None:
            response = await self.llm.generate(
                messages=request_messages, tools=[], stream=False, **options
            )
        else:
            response = await self.llm.generate_json(
                messages=request_messages, tools=[], schema=compress_schema,
                fake_tool_name="build_compressed_context", max_retries=max_retries, **options,
            )
        completed_message = AliraAssistantMessage.from_middleware(response)
        parent_id = self._get_parent_id(messages)
        self._fill_business_extension(completed_message, parent_id)
        self.last_completed_message = completed_message
        if compress_schema is not None:
            data = json.loads(completed_message.content[-1].text)
            if compress_schema is CompressedContext:
                compressed_message = CompressedContext.model_construct(**data).to_message()
                self._fill_business_extension(compressed_message, parent_id, role="user")
                return compressed_message
            sections = []
            for key, value in data.items():
                body = value if isinstance(value, str) else yaml.safe_dump(
                    value, allow_unicode=True, sort_keys=False,
                ).rstrip()
                sections.append(f"<{key}>\n{body}\n</{key}>")
            text = "\n\n".join(sections)
        else:
            text = "\n".join(
                part.text for part in completed_message.content if isinstance(part, TextContent)
            )
        compressed_message = AliraCompressedMessage(content=[TextContent(
            f"<compressed_context>\n{text}\n</compressed_context>"
        )])
        self._fill_business_extension(compressed_message, parent_id, role="user")
        return compressed_message

    async def decide(
        self,
        context: list[AliraMessage],
        system_prompt: list[AliraMessage] | None = None,
        choices: list[DecisionChoice] | None = None,
        *,
        max_retries: int = 0,
        api_key: str | Omit | None = None,
        max_tokens: int | Omit | None | EllipsisType = ...,
        reasoning: bool | None = None,
        reasoning_effort: ReasoningEffort = "none",
        extra_headers: dict[str, str | Omit] | Omit | None = None,
        extra_body: dict[str, Any] | Omit | None = None,
        previous_response_id: str | Omit | None = None,
    ) -> Decision:
        """Generate a rationale followed by a decision using structured output.

        Args:
            context: Conversation history, trimmed from the latest compressed
                message by generate_json. The input list is not modified.
            system_prompt: Optional fixed instructions, placed before the bound
                role prompt and context, as in generate_json.
            choices: Allowed decision values and their descriptions. None or an
                empty list allows a free-form decision. Supplied decision values
                must be unique; descriptions guide selection and are not returned
                in place of the selected value.
            max_retries: Additional attempts after JSON or schema errors. Must be
                a nonnegative integer; 0 allows only the initial attempt.
                Independent of SDK connection retries configured in the profile.
            api_key: Authentication override. None inherits the profile value;
                omit removes it.
            max_tokens: Positive output limit. Unspecified (...) inherits the
                profile default. None is forwarded explicitly; omit removes
                the configured target key.
            reasoning: Enable reasoning with medium effort when no effort is
                given. False conflicts with a non-"none" reasoning_effort.
            reasoning_effort: Requested reasoning level: none, low, medium, high,
                xhigh or max, subject to the model's support and mapping.
            extra_headers: Request headers merged over profile defaults by key.
                None inherits defaults; omit clears them. An omit value removes
                an individual header.
            extra_body: Native generation options merged over profile defaults
                by key. Managed request fields cannot be replaced. None inherits
                defaults; omit clears them. Individual values may use omit to
                remove configured keys.
            previous_response_id: Server-side history ID for openai_responses.
                None or omit leaves it out. Other protocols follow the configured
                semantic-loss policy.

        Returns:
            A Decision parsed from the final validated JSON content block.
            The schema places rationale before decision to prompt models without
            native reasoning to explain the evidence before committing to a
            choice. Field order guides generation but does not enforce the
            model's output order or guarantee decision accuracy.
            get_last_completed_message() retains the complete assistant response,
            including usage and fields from the active generation_context.
            Bound business tools are not supplied or executed.

        Raises:
            RuntimeError: No generation_context is bound when filling the result.

        Input, schema, provider, generation and cancellation errors propagate
        from generate_json.

        Example:
            decision = await bot.decide(context, choices=[
                DecisionChoice("reply", "The context is sufficient to answer."),
                DecisionChoice("clarify", "Essential information is missing."),
            ])
        """
        schema = TypeAdapter(Decision).json_schema()
        schema["additionalProperties"] = False
        schema["properties"]["rationale"]["description"] = (
            "Explain the evidence in the context before selecting a decision."
        )
        if choices:
            schema["properties"]["decision"].update(
                enum=[choice.decision for choice in choices],
                description="Select one of these decision values and descriptions: "
                + json.dumps(
                    {choice.decision: choice.description for choice in choices},
                    ensure_ascii=False,
                ),
            )
        completed_message = await self.generate_json(
            context, system_prompt, schema=schema, fake_tool_name="make_decision",
            max_retries=max_retries,
            api_key=api_key,
            reasoning=reasoning,
            reasoning_effort=reasoning_effort,
            extra_headers=extra_headers,
            extra_body=extra_body,
            previous_response_id=previous_response_id,
            **({} if max_tokens is ... else {"max_tokens": max_tokens}),
        )
        return Decision(**json.loads(completed_message.content[-1].text))

    def get_last_completed_message(self) -> AliraAssistantMessage | None:
        """Return the last successful result, or None before completion.

        invoke, generate_json, stream, compress and decide clear this value when
        generation starts. A stream starts on first iteration. Incomplete or
        failed requests leave it unset.

        This interface is not concurrency-safe: the result belongs to this bot
        instance, not to an asyncio task. You must retrieve it immediately after
        invoke, generate_json, compress or decide returns, or stream finishes
        iterating, before the next operation that yields control to the event
        loop. Concurrent requests on the same bot can clear or overwrite the
        stored result.
        """
        return self.last_completed_message
