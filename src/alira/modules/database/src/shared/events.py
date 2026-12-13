"""Public database query event and its typed request/response envelope."""

from dataclasses import dataclass, field
from typing import Any

from alira.kernel.comlink import Request, Response


@dataclass(slots=True)
class DatabaseQueryRequest(Request):
    """Store action and action-specific arguments, published by the caller."""

    action: str
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class DatabaseQueryResponse(Response):
    """Store outcome; code and messages retain the selected action's semantics.

    A nonzero business code may accompany success=True. messages varies by
    action: records, rows, typed messages or a human-readable error string.
    """

    success: bool
    code: int
    messages: Any


DATABASE_QUERY = "store.query"
