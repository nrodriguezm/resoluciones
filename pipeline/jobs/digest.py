"""`reso digest`: what is new in a period, per watch and in general. See docs/alerts.md."""
import os
import sys


def _cmd_digest(args) -> int:
    from pipeline import chat, db
    from pipeline.alerts import digest as digest_mod

    fmt = args.format or ("telegram" if args.send else "md")
    if args.send and fmt != "telegram":
        print("reso digest: --send posts the telegram format; drop --format or use --format telegram", file=sys.stderr)
        return 2
    try:
        since, until = digest_mod.period(args.since, args.days, args.until)
    except ValueError as exc:
        print(f"reso digest: {exc}", file=sys.stderr)
        return 2
    token = chat_ids = None
    if args.send:
        from pipeline.chat import telegram as tg

        chat.load_dotenv()
        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        try:
            chat_ids = tg.parse_allowed(os.getenv("RESO_TELEGRAM_ALLOWED"))
        except tg.TelegramError as exc:
            print(f"reso digest: {exc}", file=sys.stderr)
            return 2
        if not token or not chat_ids:
            # Checked before the run so that no hit is recorded as reported without being sent.
            print("reso digest: --send needs TELEGRAM_BOT_TOKEN and RESO_TELEGRAM_ALLOWED; nothing sent, "
                  "nothing recorded", file=sys.stderr)
            return 2
    conn = db.connect()
    try:
        options = {"replay": args.replay, "record": not args.dry_run and not args.replay, "by": args.by,
                   "watch_ids": set(args.watch) if args.watch else None}
        if args.max_per_watch:
            options["max_per_watch"] = args.max_per_watch
        with db.pipeline_run(conn, "digest") as metrics:
            # With --send the hits are recorded only after Telegram accepted the messages.
            record = options["record"]
            if args.send:
                options["record"] = False
            digest, text = digest_mod.run(conn, since, until, fmt, **options)
            metrics.update({
                "since": since, "until": until, "format": fmt, "new_by_fecha": digest["new_by_fecha"],
                "new_late": digest["new_late"], "watches": len(digest["watches"]),
                "hits": sum(len(w["hits"]) for w in digest["watches"]), "sent": 0,
            })
            if args.send:
                from pipeline.chat import telegram as tg

                try:
                    metrics["sent"] = tg.send_text(token, chat_ids, text)
                except tg.TelegramError as exc:
                    print(f"reso digest: not sent ({exc}); nothing recorded", file=sys.stderr)
                    return 1
                if record:
                    digest_mod.record_hits(conn, digest)
    finally:
        conn.close()
    if args.output:
        with open(args.output, "w", encoding="utf-8") as handle:
            handle.write(text + ("" if text.endswith("\n") else "\n"))
        print(f"wrote {args.output}", file=sys.stderr)
    else:
        print(text)
    if args.send:
        print(f"sent to {metrics['sent']} chat(s)", file=sys.stderr)
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("digest", help="what is new: hits per watch and a general summary (no model call)")
    when = p.add_mutually_exclusive_group()
    when.add_argument("--since", help="first day of the period, YYYY-MM-DD")
    when.add_argument("--days", type=int, help="the last N days (default 7)")
    p.add_argument("--until", help="last day of the period (default today)")
    p.add_argument("--format", choices=["md", "html", "telegram"], default=None, help="default md (telegram with --send)")
    p.add_argument("--by", choices=["fecha", "seen", "both"], default="both",
                   help="which resolutions the watches look at: approved in the period (fecha), approved before it "
                        "but first stored in it (seen), or both (default)")
    p.add_argument("--replay", action="store_true",
                   help="ignore what earlier runs already reported (and record nothing)")
    p.add_argument("--dry-run", action="store_true", help="do not record the hits as reported")
    p.add_argument("--watch", type=int, action="append", help="only this watch id (repeatable)")
    p.add_argument("--max-per-watch", type=int, default=None, help="hits shown per watch (default 15, telegram 5)")
    p.add_argument("--output", "-o", help="write to this file instead of stdout")
    p.add_argument("--send", action="store_true",
                   help="post to the chats in RESO_TELEGRAM_ALLOWED (needs TELEGRAM_BOT_TOKEN)")
    p.set_defaults(func=_cmd_digest)
