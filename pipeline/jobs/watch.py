"""`reso watch add|list|remove`: what the digest follows. See docs/alerts.md."""
import json
import sys


def _connect():
    from pipeline import db

    return db.connect()


def _cmd_add(args) -> int:
    from pipeline.alerts import watches

    conn = _connect()
    try:
        watch = watches.add(conn, args.kind, " ".join(args.value), args.label, args.min_similarity)
    except watches.WatchError as exc:
        print(f"reso watch: {exc}", file=sys.stderr)
        return 2
    finally:
        conn.close()
    print(json.dumps(watch, ensure_ascii=False) if args.json else f"ok: {watches.describe(watch)}")
    return 0


def _cmd_list(args) -> int:
    from pipeline.alerts import watches

    conn = _connect()
    try:
        rows = watches.list_all(conn, active_only=args.active)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no watches; add one with: reso watch add KIND VALUE")
        return 0
    for row in rows:
        print(f"{watches.describe(row)}  value={row['value']}  hits reported: {row['hits']}  since {row['created_at']}")
    return 0


def _cmd_remove(args) -> int:
    from pipeline.alerts import watches

    conn = _connect()
    try:
        removed = [watch_id for watch_id in args.id if watches.remove(conn, watch_id)]
    finally:
        conn.close()
    missing = [watch_id for watch_id in args.id if watch_id not in removed]
    if removed:
        print("removed: " + ", ".join(f"#{i}" for i in removed))
    if missing:
        print("no such watch: " + ", ".join(f"#{i}" for i in missing), file=sys.stderr)
        return 1
    return 0


def register(subparsers) -> None:
    from pipeline.alerts.watches import KINDS

    p = subparsers.add_parser("watch", help="follow an entity, RUT, padrón, expediente, plate, topic, kind of act or phrase")
    sub = p.add_subparsers(dest="watch_command", required=True)

    add = sub.add_parser("add", help="add a watch")
    add.add_argument("kind", choices=KINDS)
    add.add_argument("value", nargs="+", help="entity id or name, RUT, padrón, expediente, plate, tema, "
                                              "tipo_acto, FTS5 expression or phrase")
    add.add_argument("--label", default=None, help="name shown in the digest")
    add.add_argument("--min-similarity", type=float, default=None,
                     help="semantic watches: cosine floor (default 0.6)")
    add.add_argument("--json", action="store_true")
    add.set_defaults(func=_cmd_add)

    lst = sub.add_parser("list", help="list watches")
    lst.add_argument("--active", action="store_true", help="only active ones")
    lst.add_argument("--json", action="store_true")
    lst.set_defaults(func=_cmd_list)

    rm = sub.add_parser("remove", help="delete watches and the record of their hits")
    rm.add_argument("id", nargs="+", type=int)
    rm.set_defaults(func=_cmd_remove)
