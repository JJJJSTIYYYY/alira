"""Agent-owned user and conversation identity contracts for dependent modules."""

from typing import TypedDict


class AgentIdentity(TypedDict):
    """Identify an Alira user on a platform. It is used to distinguish between user-level resources."""

    id: str  # user_uid
    name: str  # username
    platform: str


class ConversationIdentity(AgentIdentity):
    """Identify one conversation belonging to an Alira user. It is used to distinguish between conversation-level resources."""

    conversation_uid: str


def key(identity: AgentIdentity) -> str:
    """Return a unique key for the identity."""
    conversation_uid = identity.get("conversation_uid")
    if conversation_uid:
        return f"{conversation_uid}:{identity['id']}:{identity['platform']}"
    return f"{identity['id']}:{identity['platform']}"


def is_valid_agent_identity(identity: AgentIdentity) -> bool:
    """Check if the agent identity is valid."""
    return bool(identity.get("id") and identity.get("platform"))


def is_valid_conversation_identity(identity: ConversationIdentity) -> bool:
    """Check if the conversation identity is valid."""
    return bool(identity.get("id") and identity.get("platform") and identity.get("conversation_uid"))
