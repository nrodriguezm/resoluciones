"""MCP server (stdio, or streamable HTTP with `--http`) exposing exactly pipeline.tools.core.TOOLS.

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


def parse_bind(value: str) -> tuple[str, int]:
    """'PORT', 'HOST:PORT' or '[::1]:PORT' -> (host, port). A bare port binds loopback."""
    host, sep, port = value.rpartition(":")
    if not sep:
        host = "127.0.0.1"
    host = host.strip("[]") or "127.0.0.1"
    return host, int(port)


def http_app(server: Server, host: str, allowed_hosts: list[str] | None = None):
    """Starlette app serving the registry over streamable HTTP on /mcp. There is NO
    authentication: bind it to loopback or to a private (Tailscale/VPN) address only.
    Requests whose Host header is not the bind address, loopback or an explicitly allowed
    name are rejected (DNS-rebinding protection)."""
    from mcp.server.transport_security import TransportSecuritySettings

    names = ["127.0.0.1", "localhost", "[::1]", f"[{host}]" if ":" in host else host, *(allowed_hosts or [])]
    names = list(dict.fromkeys(n for n in names if n and n not in ("0.0.0.0", "[::]")))
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{n}:*" for n in names] + names,
        allowed_origins=[f"http://{n}:*" for n in names] + [f"http://{n}" for n in names],
    )
    # Stateless + JSON responses: every request stands alone, so a restart of this server
    # or of the client never leaves a dead session behind.
    return server.streamable_http_app(
        streamable_http_path="/mcp", host=host, stateless_http=True, json_response=True,
        transport_security=security,
    )


def run(warm: bool = True, http: str | None = None, allowed_hosts: list[str] | None = None) -> int:
    if warm:
        threading.Thread(target=core.warm_up, name="reso-warm-up", daemon=True).start()
    if http:
        import uvicorn

        host, port = parse_bind(http)
        if host not in ("127.0.0.1", "localhost", "::1"):
            print(f"reso mcp: WARNING: binding {host}; this endpoint has no authentication, "
                  "expose it only on a private (Tailscale/VPN) interface", file=sys.stderr)
        print(f"reso mcp: serving {len(core.TOOLS)} tools on http://{host}:{port}/mcp (streamable HTTP)",
              file=sys.stderr)
        uvicorn.run(http_app(build_server(), host, allowed_hosts), host=host, port=port, log_level="warning")
        return 0
    print(f"reso mcp: serving {len(core.TOOLS)} tools on stdio", file=sys.stderr)
    anyio.run(_serve, build_server())
    return 0
