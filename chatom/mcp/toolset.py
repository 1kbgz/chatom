"""Serve a BackendToolset over MCP so agents in other processes can use it.

The tools call the toolset, so its access policy and tool budgets apply to
every call, the same as for an in-process agent.
"""

from __future__ import annotations

import asyncio
import json
import secrets
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.tools import Tool
from pydantic import Field
from starlette.responses import PlainTextResponse

from chatom.agent.toolset import BackendToolset

try:
    from fastmcp.tools import ToolResult
except ImportError:  # fastmcp 2
    from fastmcp.tools.tool import ToolResult

__all__ = ("build_toolset_mcp_server", "serve_toolset")


class _ToolsetTool(Tool):
    toolset: Any = Field(exclude=True)

    async def run(self, arguments: dict[str, Any]) -> ToolResult:
        return ToolResult(content=json.dumps(await self.toolset.call(self.name, arguments)))


def build_toolset_mcp_server(toolset: BackendToolset, name: str = "chatom") -> FastMCP:
    """Build a FastMCP server with one tool for each of the toolset's tools."""
    mcp = FastMCP(name)
    for definition in toolset.tool_definitions().values():
        mcp.add_tool(
            _ToolsetTool(
                name=definition.name,
                description=definition.description or definition.name,
                parameters=definition.parameters_json_schema,
                toolset=toolset,
            )
        )
    return mcp


@asynccontextmanager
async def serve_toolset(toolset: BackendToolset, name: str = "chatom") -> AsyncIterator[tuple[str, str]]:
    """Serve ``toolset`` over streamable HTTP on localhost while the context is open.

    Yields the server's URL and a bearer token. Requests without the token are
    rejected, so other local processes cannot use the bot's tools.
    """
    token = secrets.token_urlsafe(32)
    expected = f"Bearer {token}".encode()
    app = build_toolset_mcp_server(toolset, name).http_app(path="/mcp")

    async def guarded(scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] == "http" and dict(scope["headers"]).get(b"authorization") != expected:
            await PlainTextResponse("Unauthorized", status_code=401)(scope, receive, send)
            return
        await app(scope, receive, send)

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(guarded, log_level="warning"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        while not server.started:
            if task.done():
                task.result()
                raise RuntimeError("MCP server stopped before it started")
            await asyncio.sleep(0.01)
        yield f"http://127.0.0.1:{sock.getsockname()[1]}/mcp", token
    finally:
        server.should_exit = True
        await task
        sock.close()
