"""MCP server (stdio, or streamable HTTP with `--http`) exposing exactly pipeline.tools.core.TOOLS.

The low-level SDK server (MCP Python SDK v2) is used, not MCPServer, so the tool names, descriptions and input
schemas are the registry's own, byte for byte. Tool results are JSON text; a tool failure is
the registry's structured `{"error": {...}}` with isError set, so the client model can fix
its call. stdout belongs to the protocol: nothing else may print there.

stdio serves the full database to a local client. HTTP serves somebody else: `http_app` always reads the
sanitized copy, masks, caps the size, bounds time, memory and concurrency and, unless it listens on loopback
only, requires a token. None of that can be turned off by the caller of `http_app`.
"""
import hmac
import json
import os
import sys
import threading
import time
from dataclasses import dataclass

import anyio
import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

from pipeline.tools import core, public

SERVER_NAME = "resoluciones"
LOOPBACK = ("127.0.0.1", "localhost", "::1")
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


# stdio only: a local client gets the raw registry unless RESO_MASK_CI=1.
OPTIONS = {"mask_ci": os.getenv("RESO_MASK_CI", "") == "1",
           "max_chars": int(os.getenv("RESO_MCP_MAX_RESULT_CHARS", "0") or 0)}
HTTP_MAX_RESULT_CHARS = 200_000
ENVELOPE_CHARS = 1_000          # of a result around its rows: note, counters
MIN_TOKEN_CHARS = 24
MAX_BODY_BYTES = 256 * 1024
MAX_ARGUMENT_CHARS = 1_000      # any text argument but the SQL
SQL_WORKERS = 4                 # queries at the same time
SCHEMA_CALLS = 2                # describe_schema, in the server's own process: one cached answer for all
MAX_CONNECTIONS = 32


@dataclass(frozen=True)
class HttpConfig:
    """What `http_app` fixes for every request. Picklable: the workers get it too."""
    db_path: str
    max_chars: int = HTTP_MAX_RESULT_CHARS


def _as_text(result: dict) -> tuple[str, bool]:
    return json.dumps(result, ensure_ascii=False, default=str), "error" in result


def render_error(error: core.ToolError) -> tuple[str, bool]:
    return _as_text(error.to_dict())


MASK_NOTE = ("••• is a personal datum (name, identity card, plate, account) that THIS service hides: the official text, at the link, has it, "
             "so never say that the Intendencia or the published text hides it")


def render_result(name: str, arguments: dict, http: HttpConfig | None = None) -> tuple[str, bool]:
    """Run a tool and return (JSON text, is_error), with masking and the size cap applied."""
    from pipeline.tools import privacy

    if http is None:
        limit, known = OPTIONS["max_chars"], None
        result = core.call_tool(name, arguments)
        if OPTIONS["mask_ci"]:
            try:
                known = privacy.known_ci_digits()
            except Exception:
                return render_error(core.ToolError("internal_error", "the C.I. index cannot be read, so the result cannot be masked"))
    else:
        limit, known = http.max_chars, frozenset()      # the copy has no numbers to know: patterns only
        for key, value in arguments.items() if isinstance(arguments, dict) else ():
            if isinstance(value, str) and len(value) > MAX_ARGUMENT_CHARS and key not in ("sql", "query", "sql_query"):
                return render_error(core.ToolError("invalid_arguments", "an argument is too long", "send a short text"))
        if name != "sql_query" and len(str((arguments or {}).get("query") or "")) > MAX_ARGUMENT_CHARS:
            return render_error(core.ToolError(
                "invalid_arguments", f"query has more than {MAX_ARGUMENT_CHARS} characters", "send a short text"))
        with core.using(core.Access(public=True, db_path=http.db_path,
                                    max_chars=max(limit - ENVELOPE_CHARS, limit // 2))):
            result = core.call_tool(name, arguments)
    if known is not None:
        result = privacy.mask_result(result, known)
    text, is_error = _as_text(result)
    if privacy.MASK in text and not is_error:
        noted = _as_text({**result, "datos_ocultos": MASK_NOTE})[0]
        text = noted if not limit or len(noted) <= limit else text
    if limit and len(text) > limit:
        return render_error(core.ToolError(
            "result_too_large", f"the result is {len(text)} characters, over the limit of {limit}",
            core.TOO_LARGE_HINT, truncated=True))
    return text, is_error


def build_server(http: HttpConfig | None = None) -> Server:
    """The MCP server: for stdio, or with `http` for `http_app`."""
    pool = None
    if http is not None:
        from pipeline.tools import sandbox

        pool = sandbox.Pool(http, SQL_WORKERS)
        waiting, here = anyio.CapacityLimiter(MAX_CONNECTIONS), anyio.CapacityLimiter(SCHEMA_CALLS)

    async def call_tool(ctx, params) -> types.CallToolResult:
        # core.call_tool validates the arguments and never raises; it runs outside the event loop
        # so a slow query does not block the protocol.
        arguments = params.arguments or {}
        if pool is None:
            text, is_error = await anyio.to_thread.run_sync(render_result, params.name, arguments)
        elif params.name == "describe_schema":
            text, is_error = await anyio.to_thread.run_sync(render_result, params.name, arguments, http, limiter=here)
        else:
            text, is_error = await anyio.to_thread.run_sync(pool.run, params.name, arguments, limiter=waiting)
        return types.CallToolResult(content=[types.TextContent(type="text", text=text)], is_error=is_error)

    server = Server(
        SERVER_NAME, version="0.1.0", instructions=INSTRUCTIONS,
        on_list_tools=_list_tools, on_call_tool=call_tool,
    )
    server.reso_pool = pool
    return server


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


class Gate:
    """ASGI wrapper around everything. With a token, every request must carry `Authorization: Bearer <token>`.
    Without one, only a direct request from this machine passes: what a proxy or a tunnel forwards also comes
    from this machine, but says so in its headers."""

    _FORWARDED = (b"x-forwarded-for", b"x-forwarded-host", b"x-real-ip", b"forwarded", b"tailscale-user-login")

    def __init__(self, app, token: str | None):
        self.app, self.expected = app, f"Bearer {token}".encode() if token else None
        self.rejected, self.logged_at = 0, 0.0

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            return                       # no websockets here
        headers = dict(scope.get("headers") or [])
        client = (scope.get("client") or ("?",))[0]
        if self.expected is not None:
            allowed = hmac.compare_digest(headers.get(b"authorization", b""), self.expected)
            problem = "missing or wrong bearer token"
        else:
            allowed = client in LOOPBACK and not any(name in headers for name in self._FORWARDED)
            problem = "this server has no token: only direct local requests"
        if allowed:
            await self.app(scope, receive, send)
            return
        self._log(client, headers)
        body = json.dumps({"error": {"type": "unauthorized", "message": problem}}).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/json"), (b"www-authenticate", b"Bearer"),
            (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    def _log(self, client, headers) -> None:
        """At most one line a second, with how many since the last one. Never what was sent as a token."""
        self.rejected += 1
        now = time.monotonic()
        if self.logged_at and now - self.logged_at < 1:
            return
        sent = "no token" if b"authorization" not in headers else "wrong token"
        origin = headers.get(b"x-forwarded-for", b"").decode("ascii", "replace")[:64]
        origin = "".join(ch for ch in origin if ch.isalnum() or ch in ".:, ")
        print(f"reso mcp: 401 {sent} from {client}{f' (forwarded for {origin})' if origin else ''}; "
              f"{self.rejected} rejected since the last line", file=sys.stderr, flush=True)
        self.rejected, self.logged_at = 0, now


def http_app(host: str, allowed_hosts: list[str] | None = None, token: str | None = None,
             max_chars: int | None = None):
    """ASGI app serving the registry over streamable HTTP on /mcp, from the sanitized copy. `host` is the address it
    will listen on: anything but loopback, or a name in `allowed_hosts`, needs a token, and a short token is refused everywhere (ValueError).
    Requests whose Host header is not the bind address, loopback or an explicitly allowed
    name are rejected (DNS-rebinding protection)."""
    from mcp.server.transport_security import TransportSecuritySettings

    token = (token or "").strip() or None
    if token is None and any(name not in LOOPBACK for name in allowed_hosts or ()):
        raise ValueError("another host name means that something forwards requests from outside: set RESO_MCP_TOKEN "
                         f"({MIN_TOKEN_CHARS} characters or more)")
    if token is None and host not in LOOPBACK:
        raise ValueError(f"refusing to serve {host} without authentication: set RESO_MCP_TOKEN "
                         f"({MIN_TOKEN_CHARS} characters or more) or bind loopback")
    if token is not None and len(token) < MIN_TOKEN_CHARS:
        raise ValueError(f"the token is too short: {MIN_TOKEN_CHARS} characters or more")
    server = build_server(HttpConfig(str(public.serve_db_path()),
                                     max_chars if max_chars and max_chars > 0 else HTTP_MAX_RESULT_CHARS))
    names = ["127.0.0.1", "localhost", "[::1]", f"[{host}]" if ":" in host else host, *(allowed_hosts or [])]
    names = list(dict.fromkeys(n for n in names if n and n not in ("0.0.0.0", "[::]")))
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[f"{n}:*" for n in names] + names,
        allowed_origins=[f"http://{n}:*" for n in names] + [f"http://{n}" for n in names],
    )
    # Stateless + JSON responses: every request stands alone, so a restart of this server
    # or of the client never leaves a dead session behind.
    app = Gate(server.streamable_http_app(
        streamable_http_path="/mcp", host=host, stateless_http=True, json_response=True,
        transport_security=security, max_request_body_size=MAX_BODY_BYTES,
    ), token)
    app.pool = server.reso_pool
    return app


def _warm_up_http(pool, config: HttpConfig) -> None:
    pool.warm()
    core.warm_up()
    render_result("describe_schema", {}, config)


def run(warm: bool = True, http: str | None = None, allowed_hosts: list[str] | None = None) -> int:
    if http:
        import uvicorn

        host, port = parse_bind(http)
        try:
            app = http_app(host, allowed_hosts, os.getenv("RESO_MCP_TOKEN"), OPTIONS["max_chars"])
        except ValueError as exc:
            print(f"reso mcp: {exc}", file=sys.stderr)
            return 2
        config = app.pool.config
        if not os.path.exists(config.db_path):
            print(f"reso mcp: {config.db_path} does not exist yet: every tool answers no_database until "
                  "`reso publish` writes it", file=sys.stderr)
        elif warm:
            threading.Thread(target=_warm_up_http, args=(app.pool, config), name="reso-warm-up", daemon=True).start()
        print(f"reso mcp: serving {len(core.TOOLS)} tools on http://{host}:{port}/mcp (streamable HTTP, "
              f"{'bearer token' if app.expected else 'no auth, loopback'}, sanitized copy, "
              f"result cap {config.max_chars} chars)", file=sys.stderr)
        try:
            # proxy_headers off: the address of the client is the one of the connection, not what a header says.
            uvicorn.run(app, host=host, port=port, log_level="warning", limit_concurrency=MAX_CONNECTIONS,
                        proxy_headers=False, server_header=False)
        finally:
            app.pool.close()
        return 0
    if warm:
        threading.Thread(target=core.warm_up, name="reso-warm-up", daemon=True).start()
    print(f"reso mcp: serving {len(core.TOOLS)} tools on stdio", file=sys.stderr)
    anyio.run(_serve, build_server())
    return 0
