"""`reso web`: local web explorer over the database (pipeline.web). Read-only, no authentication."""
import sys

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


def warning_for(host: str) -> str | None:
    if host in LOOPBACK:
        return None
    return (
        f"WARNING: binding to {host}, not loopback. This app has NO authentication and the corpus holds\n"
        "personal data from public records (names, and C.I. numbers through /consulta and /api). Anyone who\n"
        "can reach this address can read and query all of it. Use only on a trusted private network."
    )


def _cmd_web(args) -> int:
    import uvicorn

    from pipeline.tools import core
    from pipeline.web.app import create_app

    warning = warning_for(args.host)
    if warning:
        print(warning, file=sys.stderr, flush=True)
    extra = [] if args.host in LOOPBACK else ["*" if args.host in ("0.0.0.0", "::") else args.host]
    extra += args.allow_host or []
    if not args.no_warm:
        import threading
        threading.Thread(target=core.warm_up, daemon=True).start()   # first semantic search is not slow
    print(f"reso web: http://{args.host}:{args.port}/  (Ctrl+C to stop)", file=sys.stderr, flush=True)
    uvicorn.run(create_app(allowed_hosts=extra), host=args.host, port=args.port, log_level=args.log_level)
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("web", help="local web explorer (search, topics, fines, observed spending, SQL)")
    p.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1; anything else prints a warning)")
    p.add_argument("--port", type=int, default=8787)
    p.add_argument("--allow-host", action="append", metavar="NAME",
                   help="extra Host header value to accept (e.g. a private DNS name); repeatable")
    p.add_argument("--no-warm", action="store_true", help="do not preload the embedding model at start")
    p.add_argument("--log-level", default="warning")
    p.set_defaults(func=_cmd_web)
