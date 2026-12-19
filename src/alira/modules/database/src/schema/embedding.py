"""Model-specific vector table declarations."""

from sqlalchemy import CheckConstraint, Column, Integer, LargeBinary, MetaData, Table


def create_embedding_table(identity: str, dimension: int) -> Table:
    """Declare one vector table for an encoder identity and float32 dimension."""
    return Table(
        f"messages_embedding_{identity}",
        MetaData(),
        Column("message_id", Integer, primary_key=True),
        Column("embedding", LargeBinary, nullable=False),
        CheckConstraint(f"length(embedding) = {dimension * 4}"),
    )
