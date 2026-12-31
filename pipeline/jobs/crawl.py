"""`reso crawl`: discover resolutions in the daily listings and download their raw pages."""
import datetime as dt
import sys

from pipeline import db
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


def upsert_entries(conn, date: dt.date, entries) -> int:
    """Insert or refresh the index metadata of the listed documents. Returns how many are new.

    Payload fields (payload_path, payload_hash, fetched_at) are never touched here.
    """
    new = 0
    for entry in entries:
        exists = conn.execute("select 1 from raw_documents where unid = ?", (entry.unid,)).fetchone()
        new += not exists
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
    """Crawl [date_from, date_to]. Safe to re-run: only documents without a payload are fetched."""
    own_client = client is None
    client = client or PoliteClient()
    try:
        with db.pipeline_run(conn, "crawl") as metrics:
            metrics.update(
                date_from=date_from.isoformat(), date_to=date_to.isoformat(),
                dates=0, empty_dates=0, failed_dates=[],
                listed=0, discovered=0, fetched=0, skipped=0, failed=0, pending=0,
            )
            for day in _dates(date_from, date_to):
                try:
                    entries = fetch_index(client, day)
                except Blocked:
                    raise
                except FetchError as exc:
                    metrics["failed_dates"].append(day.isoformat())
                    log(f"crawl: index {day} failed: {exc}", file=sys.stderr)
                    continue
                metrics["dates"] += 1
                metrics["empty_dates"] += not entries
                metrics["listed"] += len(entries)
                metrics["discovered"] += upsert_entries(conn, day, entries)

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

            if not index_only:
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
    finally:
        if own_client:
            client.close()


def summary_line(m: dict) -> str:
    line = (
        f"crawl {m['date_from']}..{m['date_to']}: dates={m['dates']} (empty={m['empty_dates']})"
        f" listed={m['listed']} discovered={m['discovered']} fetched={m['fetched']}"
        f" skipped={m['skipped']} failed={m['failed']} pending={m['pending']}"
    )
    if m["failed_dates"]:
        line += f" failed_dates={','.join(m['failed_dates'])}"
    return line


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
    finally:
        conn.close()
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
    parser.set_defaults(func=_run)
