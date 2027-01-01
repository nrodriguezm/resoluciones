"""`reso crawl`: discover resolutions in the daily listings and download their raw pages."""
import datetime as dt
import sys
from collections import Counter
from contextlib import nullcontext

from pipeline import db, locks
from pipeline.collectors.document_fetcher import (
    Blocked, FetchError, PoliteClient, doc_url, fetch_document,
)
from pipeline.collectors.index_walker import fetch_index
from pipeline.storage import raw_writer

# Stop hammering a site that is clearly down or refusing us.
MAX_CONSECUTIVE_FAILURES = 5


def _dates(date_from: dt.date, date_to: dt.date):
    day = date_from
    while day <= date_to:
        yield day
        day += dt.timedelta(days=1)


def _office(numero: str | None) -> str:
    """'925/26/5110' -> '/5110' (delegated office); '5678/26' -> 'central'."""
    parts = (numero or "").split("/")
    return f"/{parts[2]}" if len(parts) == 3 else "central"


def upsert_entries(conn, date: dt.date, entries, new_entries: list | None = None) -> int:
    """Insert or refresh the index metadata of the listed documents. Returns how many are new
    (and appends (date, entry) of each to `new_entries`).

    Payload fields (payload_path, payload_hash, fetched_at) are never touched here.
    """
    new = 0
    for entry in entries:
        exists = conn.execute("select 1 from raw_documents where unid = ?", (entry.unid,)).fetchone()
        new += not exists
        if not exists and new_entries is not None:
            new_entries.append((date, entry))
        conn.execute(
            """
            insert into raw_documents (unid, source_url, fecha_aprobacion, numero, departamento, tema, resumen)
            values (?, ?, ?, ?, ?, ?, ?)
            on conflict (unid) do update set
              source_url = excluded.source_url,
              fecha_aprobacion = excluded.fecha_aprobacion,
              numero = excluded.numero,
              departamento = excluded.departamento,
              tema = excluded.tema,
              resumen = excluded.resumen
            """,
            (entry.unid, doc_url(entry.unid), date.isoformat(), entry.numero,
             entry.departamento, entry.tema, entry.resumen),
        )
    conn.commit()
    return new


def run_crawl(conn, date_from: dt.date, date_to: dt.date, limit=None, index_only=False,
              client=None, log=print) -> dict:
    """Crawl [date_from, date_to]. Safe to re-run: only documents without a payload are fetched.

    With its own client (the real site) it holds the crawl lock and raises locks.CrawlLocked when
    another crawler has it; a client passed in (tests) is the caller's business.
    """
    own_client = client is None
    with locks.crawl_lock() if own_client else nullcontext():
        client = client or PoliteClient()
        try:
            return _crawl(conn, client, date_from, date_to, limit, index_only, log)
        finally:
            if own_client:
                client.close()


def _crawl(conn, client, date_from, date_to, limit, index_only, log) -> dict:
    new_entries: list = []
    with db.pipeline_run(conn, "crawl") as metrics:
        metrics.update(
            date_from=date_from.isoformat(), date_to=date_to.isoformat(),
            dates=0, empty_dates=0, failed_dates=[],
            listed=0, discovered=0, fetched=0, skipped=0, failed=0, pending=0,
        )
        index_streak = 0
        for day in _dates(date_from, date_to):
            if index_streak >= MAX_CONSECUTIVE_FAILURES:
                metrics["aborted"] = f"{index_streak} consecutive listing failures"
                metrics["failed_dates"].append(day.isoformat())      # not asked for: still to do
                continue
            try:
                entries = fetch_index(client, day)
            except Blocked:
                raise
            except FetchError as exc:
                metrics["failed_dates"].append(day.isoformat())
                index_streak += 1
                log(f"crawl: index {day} failed: {exc}", file=sys.stderr)
                continue
            index_streak = 0
            metrics["dates"] += 1
            metrics["empty_dates"] += not entries
            metrics["listed"] += len(entries)
            metrics["discovered"] += upsert_entries(conn, day, entries, new_entries)

        in_range = "fecha_aprobacion between ? and ?"
        span = (date_from.isoformat(), date_to.isoformat())
        metrics["skipped"] = conn.execute(
            f"select count(*) from raw_documents where {in_range} and payload_path is not null", span
        ).fetchone()[0]
        pending = conn.execute(
            f"select unid, fecha_aprobacion from raw_documents where {in_range} and payload_path is null"
            " order by fecha_aprobacion, rowid",
            span,
        ).fetchall()

        # By month and by office: how late publication shows up (docs/deploy-spider1.md).
        metrics["new_by_month"] = dict(sorted(Counter(d.isoformat()[:7] for d, _ in new_entries).items()))
        metrics["new_by_office"] = dict(Counter(_office(e.numero) for _, e in new_entries).most_common())

        if not index_only and "aborted" not in metrics:
            todo = pending if limit is None else pending[: max(limit, 0)]
            streak = 0
            for row in todo:
                try:
                    content = fetch_document(client, row["unid"])
                except Blocked:
                    raise
                except FetchError as exc:
                    metrics["failed"] += 1
                    streak += 1
                    log(f"crawl: {exc}", file=sys.stderr)
                    if streak >= MAX_CONSECUTIVE_FAILURES:
                        metrics["aborted"] = f"{streak} consecutive failures"
                        log("crawl: too many consecutive failures, stopping", file=sys.stderr)
                        break
                    continue
                streak = 0
                path, sha256 = raw_writer.write_raw(row["unid"], row["fecha_aprobacion"], content)
                conn.execute(
                    "update raw_documents set payload_path = ?, payload_hash = ?,"
                    " fetched_at = datetime('now') where unid = ?",
                    (path, sha256, row["unid"]),
                )
                conn.commit()  # per document: an interrupted run resumes where it stopped
                metrics["fetched"] += 1
        metrics["pending"] = len(pending) - metrics["fetched"]
        metrics["requests"] = getattr(client, "requests_made", None)
        return metrics


def summary_line(m: dict) -> str:
    line = (
        f"crawl {m['date_from']}..{m['date_to']}: dates={m['dates']} (empty={m['empty_dates']})"
        f" listed={m['listed']} discovered={m['discovered']} fetched={m['fetched']}"
        f" skipped={m['skipped']} failed={m['failed']} pending={m['pending']}"
    )
    if m["failed_dates"]:
        line += f" failed_dates={','.join(m['failed_dates'])}"
    if "listing" in m.get("aborted", ""):
        line += " aborted=listings"          # the site is down: the loop waits and retries without limit
    return line


def new_line(m: dict) -> str:
    """What this run listed for the first time, for the log of the keep-current checks."""
    def join(counts):
        return ", ".join(f"{k}={n}" for k, n in counts.items()) or "-"
    return (f"crawl new: {m['discovered']} newly listed in {m['date_from']}..{m['date_to']}"
            f" by month [{join(m['new_by_month'])}] by office [{join(m['new_by_office'])}]")


def _run(args) -> int:
    yesterday = dt.date.today() - dt.timedelta(days=1)
    date_to = args.date_to or yesterday
    date_from = args.date_from or date_to - dt.timedelta(days=6)
    if date_from > date_to:
        print(f"crawl: --from {date_from} is after --to {date_to}", file=sys.stderr)
        return 2
    conn = db.connect()
    try:
        metrics = run_crawl(conn, date_from, date_to, limit=args.limit, index_only=args.index_only)
    except Blocked as exc:
        # Do not retry, do not work around it: report and let the caller wait.
        print(f"crawl: BLOCKED by the site's bot protection, stopping ({exc})")
        return 3
    except locks.CrawlLocked as exc:
        print(f"crawl: REFUSED, {exc}. Only one crawler may run against the site.", file=sys.stderr)
        return locks.EXIT_LOCKED
    finally:
        conn.close()
    if args.report_new:
        print(new_line(metrics))
    print(summary_line(metrics))
    return 0


def register(subparsers):
    parser = subparsers.add_parser("crawl", help="discover and download resolutions by approval date")
    parser.add_argument("--from", dest="date_from", type=dt.date.fromisoformat, metavar="YYYY-MM-DD",
                        help="first approval date (default: 7 days ending at --to)")
    parser.add_argument("--to", dest="date_to", type=dt.date.fromisoformat, metavar="YYYY-MM-DD",
                        help="last approval date (default: yesterday)")
    parser.add_argument("--limit", type=int, metavar="N", help="fetch at most N documents this run")
    parser.add_argument("--index-only", action="store_true", help="only read the listings, fetch no documents")
    parser.add_argument("--report-new", action="store_true",
                        help="also print what was listed for the first time, by month and office")
    parser.set_defaults(func=_run)
