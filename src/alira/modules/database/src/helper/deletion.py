"""Shared soft/physical deletion policy for persisted business records."""

from sqlalchemy import Table, delete, update
from sqlalchemy.sql.dml import Delete, Update


def deletion_statement(
    table: Table, payload: dict, *, allow_forever: bool = True, **soft_values
) -> Delete | Update:
    """Delete physically only for a boolean forever=True; otherwise mark deleted.

    Callers add their own row scope and invalidate caches after commit. Physical
    deletion also matches previously soft-deleted rows. Soft deletion matches
    live rows only. Extra values update the same row atomically; account
    deletion uses this to increment token_version and revoke existing tokens.
    No related rows are modified here.
    Callers retaining message-chain records disable physical deletion.
    """
    forever = payload.get("forever", False)
    if not isinstance(forever, bool):
        raise ValueError("forever must be a boolean")
    if forever:
        if not allow_forever:
            raise ValueError("These records support soft deletion only")
        return delete(table)
    return (
        update(table).where(table.c.is_deleted == 0).values(is_deleted=1, **soft_values)
    )
