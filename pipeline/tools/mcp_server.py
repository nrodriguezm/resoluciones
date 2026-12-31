"""MCP server over stdio exposing exactly pipeline.tools.core.TOOLS.

The low-level SDK server (MCP Python SDK v2) is used, not MCPServer, so the tool names, descriptions and input
schemas are the registry's own, byte for byte. Tool results are JSON text; a tool failure is
the registry's structured `{"error": {...}}` with isError set, so the client model can fix
its call. stdout belongs to the protocol: nothing else may print there.
"""
import json
import sys
import threading

import anyio
import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from pipeline.tools import core

SERVER_NAME = "resoluciones"
INSTRUCTIONS = (
    "Resolutions of the Intendencia de Montevideo in a local database. Call describe_schema "
    "first. Use count_resoluciones / sql_query for exact numbers, search_resoluciones to find "
    "resolutions by topic, find_entities + entity_resolutions for people and companies, and "
    "get_resolucion before quoting one. Cite numero, fecha and source_url. Say what a count "
    "means (its `meaning` field) and which dates the database covers."
)


async def _list_tools(ctx, params) -> types.ListToolsResult:
    return types.ListToolsResult(
        tools=[
            types.Tool(name=tool.name, description=tool.description, input_schema=tool.parameters)
            for tool in core.TOOLS
        ]
    )


async def _call_tool(ctx, params) -> types.CallToolResult:
    # core.call_tool validates the arguments and never raises; it runs in a worker thread
    # so a slow query does not block the protocol loop.
    result = await anyio.to_thread.run_sync(core.call_tool, params.name, params.arguments or {})
    text = json.dumps(result, ensure_ascii=False, default=str)
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)],
        is_error="error" in result,
    )


def build_server() -> Server:
    return Server(
        SERVER_NAME, version="0.1.0", instructions=INSTRUCTIONS,
        on_list_tools=_list_tools, on_call_tool=_call_tool,
    )


async def _serve(server: Server) -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def run(warm: bool = True) -> int:
    if warm:
        threading.Thread(target=core.warm_up, name="reso-warm-up", daemon=True).start()
    print(f"reso mcp: serving {len(core.TOOLS)} tools on stdio", file=sys.stderr)
    anyio.run(_serve, build_server())
    return 0
