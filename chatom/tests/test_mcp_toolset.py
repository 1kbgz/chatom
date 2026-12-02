"""Tests for serving a BackendToolset over MCP."""

import json
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from fastmcp import Client

from chatom.agent.toolset import AccessPolicy, BackendToolset
from chatom.base import Channel, User
from chatom.mcp import serve_toolset


def _toolset():
    backend = MagicMock()
    backend.name = "test"
    backend.capabilities = None
    backend.normalize_channel_id = lambda channel_id: channel_id
    backend.lookup_channel = AsyncMock(return_value=Channel(id="C1", name="general"))
    backend.fetch_messages = AsyncMock(return_value=[])
    policy = AccessPolicy(requesting_user=User(id="U1"), invoking_channel_id="C1", restrict_to_invoking_channel=True, block_dm_reads=False)
    return BackendToolset(backend=backend, access_policy=policy)


@pytest.mark.asyncio
async def test_tools_run_through_the_toolset_and_its_policy():
    async with serve_toolset(_toolset()) as (url, token), Client(url, auth=token) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert {"read_channel_history", "send_message", "lookup_channel"} <= names
        allowed = await client.call_tool("read_channel_history", {"channel": {"id": "C1"}})
        assert json.loads(allowed.content[0].text) == []
        denied = await client.call_tool("read_channel_history", {"channel": {"id": "C2"}})
        assert json.loads(denied.content[0].text)["error"] == "access_denied"


@pytest.mark.asyncio
async def test_requests_without_the_token_are_rejected():
    async with serve_toolset(_toolset()) as (url, _token), httpx.AsyncClient() as http:
        response = await http.post(url, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert response.status_code == 401
