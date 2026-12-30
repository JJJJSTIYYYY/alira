"""Apixis graph lifecycle for one Alira generation.

Only preparation, compression and model calls are graph nodes. The model
publishes tool requests to independent executors through the module bus.
"""

import asyncio
from typing import get_type_hints

from alira.kernel.comlink import GraphManager, NodeGraph

from ...shared.events import GenerationRunRequest
from ...shared.model.loop import LoopResult
from ..context import generation_context
from .nodes import AgentNodes, AgentState


class AgentGraph(NodeGraph):
    """Alira agent graph using the Apixis execution lifecycle."""

    async def run_nodes(self, nodes: AgentNodes) -> AgentState:
        """Wait for this generation and close an in-flight node on cancellation."""
        context = self.create_context({})
        # A nested invoke may need to reacquire the last dispatch permit on
        # exit. Keep its cancellation separate so we can first stop the node
        # holding that permit, even when the model stream is blocked.
        invocation = asyncio.create_task(self.invoke(graph_context=context))
        try:
            state = await asyncio.shield(invocation)
            if context.status == "aborted":
                raise asyncio.CancelledError
            return state
        except asyncio.CancelledError:
            if context.is_active:
                context.abort()
            active = nodes.active_task
            if active is not None and not active.done():
                active.cancel()
                await asyncio.gather(active, return_exceptions=True)
            invocation.cancel()
            await asyncio.gather(invocation, return_exceptions=True)
            raise


class AgentGraphCreator(GraphManager):
    """Alira agent graph creator.

    Examples:
        ```python
        class MessageState(TypedDict):
            messages: Annotated[list[str], AutoMerge()]
            status: str

        agent_graph_manager = (
            AgentGraphCreator(MessageState)
            .add_node(first)
        )

        agent_graph = agent_graph_manager.compile_agent("first")
        ```
    """

    def __init__(self, state_schema: type, messages_key: str = "messages"):
        """Create an empty graph definition.

        Args:
            state_schema:
                Annotated state schema containing messages_key. :class:`AgentGraph`
                uses it to discover :class:`AutoMerge` and :class:`KeepRef` fields.
            messages_key: The key in the state dictionary that contains the message list.
        """
        if messages_key not in get_type_hints(state_schema):
            raise KeyError(
                f"The messages_key `{messages_key}` not found in state_schema."
            )
        super().__init__(state_schema)
        self.messages_key = messages_key

    def compile_graph(
        self,
        entry_point: str | list[str] | None,
        *,
        max_steps: int = 1024,
        max_snapshots: int | None = None,
        using_namespace: str | None = None,
        no_snapshot: bool = False,
        exist_ok: bool = False,
    ) -> AgentGraph:
        """Compile a Command-driven agent graph starting at entry_point."""
        return AgentGraph(
            self._nodes,
            entry_point,
            max_steps=max_steps,
            max_snapshots=max_snapshots,
            state_schema=self._state_schema,
            using_namespace=using_namespace,
            no_snapshot=no_snapshot,
            exist_ok=exist_ok,
        )

    def compile_agent(
        self,
        entry_point: str | list[str] | None,
        *,
        max_steps: int = 1024,
        max_snapshots: int | None = None,
        using_namespace: str | None = None,
        no_snapshot: bool = False,
        exist_ok: bool = False,
    ) -> AgentGraph:
        """Compile this definition using the agent-specific graph runtime."""
        return self.compile_graph(
            entry_point,
            max_steps=max_steps,
            max_snapshots=max_snapshots,
            using_namespace=using_namespace,
            no_snapshot=no_snapshot,
            exist_ok=exist_ok,
        )


async def run_generation(request: GenerationRunRequest) -> LoopResult:
    """Consume a pending generation and release its graph on every exit.

    Cancelling a graph invocation prevents further commits but does not stop a
    running Apixis node. Join that node before exposing a terminal generation.
    Already admitted module events remain owned by their respective handlers.
    """
    generation = request.generation
    if generation.status != "pending":
        raise RuntimeError("An Agent graph requires a pending generation.")
    generation.transition_to("running")
    try:
        nodes = AgentNodes(request)
        # One preparation plus at most one compression and one model node per attempt.
        attempts = nodes.config["max_llm_calls"] + nodes.config["max_llm_retries"]
        graph = (
            AgentGraphCreator(AgentState)
            .add_nodes([nodes.context_prepare, nodes.context_summary, nodes.llm_call])
            .compile_agent("context_prepare", max_steps=1 + 2 * attempts, no_snapshot=True)
        )
        with graph, generation_context(generation):
            state = await graph.run_nodes(nodes)
        messages = state["messages"]
        nodes.context["messages"] = messages
        result = LoopResult(generation, messages[-1], tuple(messages), nodes.runtime["llm_calls"])
        generation.transition_to("finished")
        return result
    except BaseException:
        generation.transition_to("aborted")
        raise
    finally:
        if request.stream:
            generation.stream_pipe.put_nowait(None)
