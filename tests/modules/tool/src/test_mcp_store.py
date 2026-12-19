"""MCP metadata discovery consumes the database result envelope."""

from unittest.mock import AsyncMock

import pytest

from alira.kernel.comlink import ApixEvent, EventType, ReqRespDTO
from alira.modules.database.src.shared.events import (
    DATABASE_QUERY, DatabaseQueryRequest, DatabaseQueryResponse,
)
from alira.modules.tool.src.mcp import mcp_tool_manager as manager_module
from alira.modules.tool.src.mcp.mcp_tool_manager import MCPToolManager


@pytest.mark.parametrize(("success", "code"), [(True, 0), (False, 3002), (True, 2001)])
async def test_get_mcp_meta_handles_structured_database_results(
    monkeypatch, success, code
):
    rows = [{"mcp_id": "server-1"}]
    result = {
        "success": success,
        "code": code,
        "messages": rows if code == 0 else "Standard error message.",
    }
    event = ApixEvent(
        event_id="mcp-query", event_type=EventType.DEFAULT,
        event_name="tool.store.query", timestamp=0,
        context=ReqRespDTO(request={}, result=DatabaseQueryResponse(**result)),
    )
    publish = AsyncMock(return_value=event)
    monkeypatch.setattr(manager_module.bus, "post_and_wait", publish)

    assert await MCPToolManager().get_mcp_meta() == (rows if code == 0 else [])
    publish.assert_awaited_once_with(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request=DatabaseQueryRequest("integration.list_enabled_mcp_servers")),
    )
