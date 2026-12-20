"""Model-specific vector table declarations."""

from sqlalchemy import (
    CheckConstraint,
    Column,
    ForeignKey,
    Integer,
    LargeBinary,
    MetaData,
    Table,
)

from alira.modules.database.src.schema.tables import messages


def create_embedding_table(identity: str, dimension: int) -> Table:
    """Declare one vector table for an encoder identity and float32 dimension."""
    return Table(
        f"messages_embedding_{identity}",
        MetaData(),
        Column(
            "message_id",
            Integer,
            ForeignKey(messages.c.id, ondelete="CASCADE"),
            primary_key=True,
        ),
        Column("embedding", LargeBinary, nullable=False),
        CheckConstraint(f"length(embedding) = {dimension * 4}"),
    )
