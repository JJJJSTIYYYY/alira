"""SQL visibility of accounts and their owned conversation data."""

from sqlalchemy import select
from sqlalchemy.sql import ColumnElement

from alira.modules.database.src.schema.tables import conversations, users


def active_account(user_uid: str | ColumnElement) -> ColumnElement[bool]:
    """Require a live owning account without invoking authentication services."""
    return (
        select(users.c.id)
        .where(users.c.user_uid == user_uid, users.c.is_deleted == 0)
        .correlate_except(users)
        .exists()
    )


def active_conversation(conversation_uid: str | ColumnElement) -> ColumnElement[bool]:
    """Require a live conversation and owning account, including in child queries."""
    return (
        select(conversations.c.id)
        .select_from(
            conversations.join(users, users.c.user_uid == conversations.c.user_uid)
        )
        .where(
            conversations.c.conversation_uid == conversation_uid,
            conversations.c.is_deleted == 0,
            users.c.is_deleted == 0,
        )
        .correlate_except(conversations, users)
        .exists()
    )
