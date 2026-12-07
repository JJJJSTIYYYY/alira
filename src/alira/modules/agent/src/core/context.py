from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from alira.modules.agent.src.shared.model.generation import Generation

_current_generation: ContextVar["Generation | None"] = ContextVar(
    "agent_generation",
    default=None,
)


def get_generation() -> Generation:
    """Return the generation bound to the current execution context.

    Raises:
        RuntimeError: If called outside a generation context.
    """
    generation = _current_generation.get()
    if generation is None:
        raise RuntimeError(
            "get_generation() is only available inside generation_context()."
        )
    return generation


@contextmanager
def generation_context(generation: Generation) -> Generator[None]:
    """Bind a generation for this context and restore the previous one on exit."""
    token = _current_generation.set(generation)
    try:
        yield
    finally:
        _current_generation.reset(token)


def get_node_id(role: str) -> str:
    """Get the node ID bound with the current generation for a given role."""
    generation = get_generation()
    return generation.get_node_id(role)
