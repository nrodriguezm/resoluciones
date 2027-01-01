"""`reso mcp`: MCP server exposing the query tools (pipeline.tools) to any MCP client.

Default transport is stdio (Claude Code, `reso ask`). `--http HOST:PORT` serves the same
tools over streamable HTTP on /mcp for remote clients (OpenClaw gateway, omnius), from the
sanitized copy that `reso publish` writes.
"""
import os


def _cmd_mcp(args) -> int:
    from pipeline.tools import mcp_server   # imports the MCP SDK only when serving

    allowed = [h.strip() for h in (args.allow_host or []) + os.getenv("RESO_MCP_ALLOWED_HOSTS", "").split(",")
               if h.strip()]
    return mcp_server.run(warm=not args.no_warm, http=args.http, allowed_hosts=allowed)


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "mcp", help="run the MCP server with the query tools (stdio by default, --http for remote clients)"
    )
    p.add_argument("--no-warm", action="store_true",
                   help="do not preload the embedding model in the background at start")
    p.add_argument("--http", metavar="[HOST:]PORT", default=None,
                   help="serve streamable HTTP on /mcp instead of stdio; HOST defaults to 127.0.0.1. "
                        "Reads only the copy written by `reso publish`. Any address but loopback needs "
                        "$RESO_MCP_TOKEN (24+ characters)")
    p.add_argument("--allow-host", action="append", metavar="NAME",
                   help="extra Host header value to accept with --http (e.g. a Tailscale MagicDNS name); "
                        "repeatable, also $RESO_MCP_ALLOWED_HOSTS")
    p.set_defaults(func=_cmd_mcp)
