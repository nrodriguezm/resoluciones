"""`reso telegram`: the Telegram bot (long polling). See docs/chatbot.md before running it."""
import os
import sys


def _rate(value: str) -> tuple[int, float]:
    count, _, window = value.partition("/")
    return int(count), float(window or 600)


def _cmd_telegram(args) -> int:
    from pipeline import chat
    from pipeline.chat import telegram as tg
    from pipeline.chat.engines import EngineError, get_engine

    chat.load_dotenv()
    tg.configure_logging()
    try:
        allowed = tg.parse_allowed(os.getenv("RESO_TELEGRAM_ALLOWED"))
        timeout = float(os.getenv("RESO_CHAT_TIMEOUT", "240"))
        engine = get_engine(args.engine, args.model, timeout=timeout, channel="telegram")
        bot = tg.TelegramBot(
            os.getenv("TELEGRAM_BOT_TOKEN", ""), allowed, engine,
            workers=int(os.getenv("RESO_TELEGRAM_WORKERS", "3")),
            rate_limit=_rate(os.getenv("RESO_TELEGRAM_RATE", "10/600")),
            question_timeout=timeout + 30,   # the engine's own deadline fires first
        )
    except (tg.TelegramError, EngineError, ValueError) as exc:
        print(f"reso telegram: {exc}", file=sys.stderr)
        return 2
    if args.check:
        try:
            me = bot.check_token()
        except tg.TelegramError as exc:
            print(f"reso telegram: {exc}", file=sys.stderr)
            return 2
        print(f"ok: bot @{me.get('username')}, no webhook set, allowed ids {sorted(allowed)}, engine {engine.name}")
        return 0
    try:
        bot.run_forever()
    except KeyboardInterrupt:
        pass
    except tg.TelegramError as exc:
        print(f"reso telegram: {exc}", file=sys.stderr)
        return 2
    finally:
        bot.stop()
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "telegram",
        help="run the Telegram bot (long polling; needs a NEW dedicated bot token, see docs/chatbot.md)",
    )
    p.add_argument("--engine", choices=["claude-cli", "anthropic"], default=None,
                   help="default: $RESO_CHAT_ENGINE or claude-cli")
    p.add_argument("--model", default=None, help="default: $RESO_CHAT_MODEL or opus")
    p.add_argument("--check", action="store_true",
                   help="verify the token (getMe, no webhook set) and the allow-list, then exit")
    p.set_defaults(func=_cmd_telegram)
