"""`reso ask "pregunta"` (one shot) and `reso ask` (interactive, with history).

The question goes to a chat engine (pipeline.chat.engines) that answers from the local DB
through the query tools. Default engine: claude-cli (Claude Code headless, no API key).
"""
import json
import sys


def _print_tool(call) -> None:
    arguments = json.dumps(call.arguments, ensure_ascii=False)
    if len(arguments) > 300:
        arguments = arguments[:299] + "…"
    took = f"{call.seconds:.2f}s" if call.seconds is not None else "?"
    flag = " ERROR" if call.error else ""
    print(f"  [tool {took}{flag}] {call.name} {arguments}", file=sys.stderr, flush=True)


def _summary(answer) -> str:
    meta = answer.meta
    parts = [f"{answer.seconds:.1f}s total", f"engine {answer.engine}", f"model {answer.model}",
             f"{len(answer.tool_calls)} tool call(s)"]
    for key, label in (("cli_startup_s", "cli startup"), ("model_api_s", "model"), ("tools_s", "tools")):
        if meta.get(key) is not None:
            parts.append(f"{label} {meta[key]}s")
    if meta.get("cost_usd") is not None:
        parts.append(f"${meta['cost_usd']:.3f} list price")
    return "(" + ", ".join(parts) + ")"


def _ask(engine, question, history, args) -> int:
    from pipeline.chat.engines import EngineError

    try:
        answer = engine.answer(question, history, on_tool=_print_tool if args.show_tools and not args.json else None)
    except EngineError as exc:
        if args.json:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(answer.to_dict(), ensure_ascii=False, indent=2, default=str))
    else:
        print(answer.text)
        if args.show_tools:
            print(_summary(answer), file=sys.stderr)
    return 0


def _cmd_ask(args) -> int:
    from pipeline import chat
    from pipeline.chat.engines import Conversation, EngineError, get_engine

    chat.load_dotenv()
    try:
        engine = get_engine(args.engine, args.model, timeout=args.timeout, channel="terminal")
    except EngineError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    history = Conversation()
    if args.question:
        return _ask(engine, " ".join(args.question), history, args)

    print(f"reso ask ({engine.name}, {engine.model}). /reset = nueva conversación, /quit o Ctrl-D = salir.",
          file=sys.stderr)
    while True:
        try:
            question = input("> ").strip()
        except (EOFError, KeyboardInterrupt):
            print(file=sys.stderr)
            return 0
        if not question:
            continue
        if question in ("/quit", "/exit"):
            return 0
        if question == "/reset":
            history.reset()
            print("(conversación nueva)", file=sys.stderr)
            continue
        _ask(engine, question, history, args)
        print()


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "ask", help="ask a question in natural language (one shot, or interactive without arguments)"
    )
    p.add_argument("question", nargs="*", help="the question; omit for an interactive session")
    p.add_argument("--engine", choices=["claude-cli", "anthropic"], default=None,
                   help="default: $RESO_CHAT_ENGINE or claude-cli")
    p.add_argument("--model", default=None, help="default: $RESO_CHAT_MODEL or opus")
    p.add_argument("--timeout", type=float, default=None, help="seconds per question (default 240)")
    p.add_argument("--json", action="store_true", help="print the answer, tool calls and timings as JSON")
    p.add_argument("--show-tools", action="store_true",
                   help="print each tool call with its arguments and timing (stderr)")
    p.set_defaults(func=_cmd_ask)
