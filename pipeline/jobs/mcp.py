"""`reso mcp`: stdio MCP server exposing the query tools (pipeline.tools) to any MCP client."""


def _cmd_mcp(args) -> int:
    from pipeline.tools import mcp_server   # imports the MCP SDK only when serving

    return mcp_server.run(warm=not args.no_warm)


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "mcp", help="run the MCP server (stdio) with the query tools, for Claude Code and other clients"
    )
    p.add_argument("--no-warm", action="store_true",
                   help="do not preload the embedding model in the background at start")
    p.set_defaults(func=_cmd_mcp)
