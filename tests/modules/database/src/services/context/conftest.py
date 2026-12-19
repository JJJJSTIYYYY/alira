import pytest


@pytest.fixture
def message_row():
    def row(node_id, parent_id, cursor, role="user", **extra):
        return {
            "node_id": node_id,
            "parent_id": parent_id,
            "msg_cursor": cursor,
            "role": role,
            "is_deleted": False,
            "metadata": {},
            "extensions": {},
            "content": [{"type": "text", "text": f"{node_id}:{cursor}"}],
            "message_uid": f"{node_id}:{cursor}",
            **extra,
        }

    return row
