"""Agent generation state available to dependent modules."""

import time
from asyncio import Queue
from dataclasses import dataclass, field
from typing import ClassVar, Literal
from uuid import uuid4

from alira.modules.agent.src.shared.model.controller import LoopParameter
from alira.modules.agent.src.shared.model.identity import ConversationIdentity


@dataclass(kw_only=True)
class Generation:
    """
    State for a single AI generation.
    """

    _valid_transitions: ClassVar[dict[str, list[str]]] = {
        "pending": ["running", "aborted"],
        "running": ["suspended", "finished", "aborted"],
        "suspended": ["pending", "running", "aborted"],
        "finished": [],
        "aborted": [],
    }

    generation_id: str = field(default_factory=lambda: uuid4().hex)
    identity: ConversationIdentity | None = None
    created_at: float = field(default_factory=time.time)
    loop_parameter: LoopParameter = field(default_factory=LoopParameter)
    # Only the trailing inputs supplied at creation need to be persisted.
    input_count: int = 0
    stream_pipe: Queue = field(default_factory=Queue, repr=False)
    status: Literal["pending", "running", "suspended", "finished", "aborted"] = (
        "pending"
    )

    @property
    def user_uid(self):
        return self.identity["id"] if self.identity else None

    @property
    def conversation_uid(self):
        return self.identity["conversation_uid"] if self.identity else None

    @property
    def platform(self):
        return self.identity["platform"] if self.identity else None

    def transition_to(
        self,
        new_status: Literal["pending", "running", "suspended", "finished", "aborted"],
    ):
        """Transition the generation to a new status."""
        if new_status not in self._valid_transitions[self.status]:
            raise RuntimeError(
                f"Invalid generation status transition from {self.status} to {new_status}."
            )

        self.status = new_status

    def get_node_id(self, role: Literal["user", "assistant", "tool", "system"]) -> str:
        """Get the node ID bound with this generation for a given role."""
        if role == "user":
            suffix = "-user"
        elif role == "assistant" or role == "tool":
            suffix = "-alira"
        elif role == "system":
            suffix = "-system"
        else:
            raise ValueError(
                f"Invalid role: {role}. Must be one of 'user', 'assistant', 'tool', 'system'."
            )
        if isinstance(self.generation_id, str):
            return self.generation_id + suffix
        return type(self.generation_id)((gid + suffix) for gid in self.generation_id)
