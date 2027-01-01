"""`reso status`: is the retrieval loop healthy, and how far has it got?

Reads the database (read-only connection) and the small state files that scripts/backfill.sh keeps in
the data directory. No network, no writes; safe at any time, from any container that mounts the data.
"""
from __future__ import annotations

import calendar
import datetime as dt
import json
import os
import re
import time
from pathlib import Path

from pipeline import locks
from pipeline.config import settings

UTC = dt.timezone.utc
HEARTBEAT = ".backfill-heartbeat"
DEFAULT_START_YEAR, DEFAULT_MAX_GB = 2022, 50
DEFAULT_HEARTBEAT_MAX_AGE = 10800        # seconds; same default in scripts/healthcheck.sh


def _read(name: str) -> str | None:
    try:
        return (settings.DATA_DIR / name).read_text(errors="replace").strip() or None
    except OSError:
        return None


def _int(value, default=None):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _epoch_file(name: str) -> str | None:
    """State file holding an epoch -> ISO UTC."""
    value = _int(_read(name))
    return dt.datetime.fromtimestamp(value, UTC).isoformat() if value is not None else None


def _utc(text: str | None) -> str | None:
    """SQLite datetime('now') text -> ISO UTC."""
    return dt.datetime.fromisoformat(text).replace(tzinfo=UTC).isoformat() if text else None


def _disk_bytes(root: Path) -> int:
    """Allocated bytes, like the `du` of the loop's own ceiling check."""
    total = 0
    for folder, _, files in os.walk(root):
        for name in files:
            try:
                total += os.lstat(os.path.join(folder, name)).st_blocks * 512
            except OSError:                  # removed meanwhile
                pass
    return total


def _metrics(text: str | None) -> dict:
    try:
        return json.loads(text or "{}")
    except ValueError:
        return {}


def _months(conn, runs, start_year: int, today: dt.date) -> dict:
    """Month by month from the floor to yesterday. A month is complete when every one of its days was
    listed by a successful crawl, something was listed, and every listed document was downloaded."""
    covered: set[dt.date] = set()
    for run in runs:
        m = _metrics(run["metrics"])
        if run["status"] != "ok" or not m.get("date_from") or not m.get("date_to"):
            continue
        failed = set(m.get("failed_dates") or ())
        day, last = dt.date.fromisoformat(m["date_from"]), dt.date.fromisoformat(m["date_to"])
        while day <= last:
            if day.isoformat() not in failed:
                covered.add(day)
            day += dt.timedelta(days=1)
    docs = {row[0]: (row[1], row[2]) for row in conn.execute(
        "select substr(fecha_aprobacion, 1, 7), count(*), sum(payload_path is null) from raw_documents group by 1")}
    yesterday = today - dt.timedelta(days=1)
    complete, incomplete = [], []
    year, month = start_year, 1
    while (year, month) <= (yesterday.year, yesterday.month):
        key = f"{year:04d}-{month:02d}"
        days = [dt.date(year, month, d) for d in range(1, calendar.monthrange(year, month)[1] + 1)]
        missing = sum(day <= yesterday and day not in covered for day in days)
        listed, pending = docs.get(key, (0, 0))
        if not missing and not pending and listed:
            complete.append(key)
        else:
            incomplete.append({"month": key, "days_not_listed": missing, "listed": listed, "pending": pending})
        year, month = (year, month + 1) if month < 12 else (year + 1, 1)
    return {"complete": complete, "incomplete": incomplete}


def _versions(conn) -> dict:
    """Extractor versions of this code, and how many stored rows each version wrote."""
    from pipeline.jobs import embed, facts
    from pipeline.transforms import knn_classifier
    from pipeline.transforms.entity_extractor import EXTRACTOR

    def stored(table, column):
        if not conn.execute("select 1 from sqlite_master where name = ?", (table,)).fetchone():
            return {}
        return {str(row[0]): row[1] for row in conn.execute(
            f"select {column}, count(*) from {table} group by 1 order by 2 desc")}

    return {
        "entities": {"code": EXTRACTOR, "stored": stored("entity_extractions", "extractor")},
        "facts": {"code": facts.VERSION, "stored": stored("actos", "extractor")},
        "embeddings": {"code": embed.model_tag(), "stored": stored("chunks", "embedding_model")},
        "classifier": {"code": knn_classifier.VERSION, "stored": stored("cls_labels", "version")},
    }


def collect(now: dt.datetime | None = None) -> dict:
    from pipeline.tools import core

    now = now or dt.datetime.now().astimezone()
    holder = locks.read_holder()
    start_year = _int(holder.get("start_year")) or _int(os.getenv("RESO_START_YEAR"), DEFAULT_START_YEAR)
    max_gb = _int(holder.get("max_gb")) or _int(os.getenv("RESO_MAX_GB"), DEFAULT_MAX_GB)

    conn = core.connect_ro()
    try:
        runs = conn.execute("select started_at, finished_at, status, metrics from pipeline_runs "
                            "where job_name = 'crawl' order by id").fetchall()
        week_ago = (now.astimezone(UTC) - dt.timedelta(days=7)).strftime("%Y-%m-%d %H:%M:%S")
        blocks, last_ok = [], None
        for run in runs:
            m = _metrics(run["metrics"])
            if str(m.get("error", "")).startswith("Blocked(") and (run["finished_at"] or "") >= week_ago:
                blocks.append({"at": _utc(run["finished_at"]), "date_from": m.get("date_from"),
                               "date_to": m.get("date_to")})
            if run["status"] == "ok" and run["finished_at"]:
                last_ok = {"at": _utc(run["finished_at"]), **{k: m.get(k) for k in (
                    "date_from", "date_to", "listed", "discovered", "fetched", "pending", "failed_dates")}}
        one = lambda sql: conn.execute(sql).fetchone()[0]       # noqa: E731
        pending = {
            "to_download": one("select count(*) from raw_documents where payload_path is null"),
            "to_parse": one("select count(*) from raw_documents d left join resoluciones r on r.unid = d.unid "
                            "where d.payload_path is not null and (r.id is null or r.payload_hash is not d.payload_hash)"),
        }
        months = _months(conn, runs, start_year, now.date())
        versions = _versions(conn)
    finally:
        conn.close()

    month = _read(".backfill-next-month")
    valid = bool(month and re.fullmatch(r"\d{4}-\d{2}-\d{2}", month))
    heartbeat = settings.DATA_DIR / HEARTBEAT
    try:
        age = max(0, int(time.time() - heartbeat.stat().st_mtime))
    except OSError:
        age = None
    limit = _int(os.getenv("RESO_HEARTBEAT_MAX_AGE"), DEFAULT_HEARTBEAT_MAX_AGE)
    used = _disk_bytes(settings.DATA_DIR)
    blocked_until = _int(_read(".blocked-until"))
    return {
        "now": now.isoformat(timespec="seconds"),
        "data_dir": str(settings.DATA_DIR),
        "loop": {
            "lock_held": locks.is_held(), "holder": holder,       # holder of the past when not held
            "activity": _read(HEARTBEAT), "heartbeat_age_seconds": age,
            "healthy": age is not None and age <= limit,
            "blocked_until": (dt.datetime.fromtimestamp(blocked_until, UTC).isoformat()
                              if blocked_until and blocked_until > now.timestamp() else None),
        },
        "phase": None if not valid else "keep-current" if int(month[:4]) < start_year else "backfill",
        "current_month": month[:7] if valid and int(month[:4]) >= start_year else None,
        "start_year": start_year,
        "last_crawl_ok": last_ok,
        "last_recent_check": _epoch_file(".keep-last-recent"),
        "last_late_check": _epoch_file(".keep-last-late"),
        "blocks_last_7_days": blocks,
        "months": months,
        "pending": pending,
        "disk": {"used_bytes": used, "used_gb": round(used / 2**30, 2), "limit_gb": max_gb,
                 "percent": round(100 * used / (max_gb * 2**30), 1) if max_gb else None},
        "versions": versions,
    }


def _local(iso: str | None) -> str:
    return dt.datetime.fromisoformat(iso).astimezone().strftime("%Y-%m-%d %H:%M") if iso else "never"


def render(s: dict) -> str:
    loop, disk, last = s["loop"], s["disk"], s["last_crawl_ok"]
    who = ", ".join(f"{k} {v}" for k, v in loop["holder"].items()) or "no holder recorded"
    out = [f"lock:          {'HELD' if loop['lock_held'] else 'free (last holder below)'} [{who}]"]
    beat = "never" if loop["heartbeat_age_seconds"] is None else f"{loop['heartbeat_age_seconds'] // 60} min ago"
    out.append(f"heartbeat:     {beat} ({'ok' if loop['healthy'] else 'STALE'}) {loop['activity'] or ''}".rstrip())
    if loop["blocked_until"]:
        out.append(f"waiting:       blocked by the site, no request until {_local(loop['blocked_until'])}")
    out.append(f"phase:         {s['phase'] or 'unknown (no state file)'}"
               + (f", month {s['current_month']} (down to {s['start_year']})" if s["current_month"] else ""))
    if last:
        out.append(f"last crawl ok: {_local(last['at'])}  {last['date_from']}..{last['date_to']} listed={last['listed']}"
                   f" new={last['discovered']} fetched={last['fetched']} pending={last['pending']}")
    else:
        out.append("last crawl ok: never")
    out.append(f"checks:        recent {_local(s['last_recent_check'])}, late {_local(s['last_late_check'])}")
    blocks = s["blocks_last_7_days"]
    out.append(f"blocks (7 d):  {len(blocks)}" + "".join(f"\n  {_local(b['at'])}  {b['date_from']}..{b['date_to']}" for b in blocks))
    months = s["months"]
    out.append(f"months:        {len(months['complete'])} complete, {len(months['incomplete'])} not"
               + (f" (complete ones between {months['complete'][0]} and {months['complete'][-1]})" if months["complete"] else ""))
    started = [m for m in months["incomplete"] if m["listed"] or not m["days_not_listed"]]
    out += [f"  {m['month']}: {m['days_not_listed']} days not listed, {m['listed']} listed, {m['pending']} pending"
            for m in started]
    if len(started) < len(months["incomplete"]):
        out.append(f"  not started: {len(months['incomplete']) - len(started)}")
    out.append(f"pending:       {s['pending']['to_download']} to download, {s['pending']['to_parse']} to parse")
    out.append(f"disk:          {disk['used_gb']} of {disk['limit_gb']} GB ({disk['percent']}%)")
    out.append("versions:")
    for name, v in s["versions"].items():
        old = sum(n for version, n in v["stored"].items() if not version.startswith(v["code"]))
        out.append(f"  {name:<11} {v['code']}" + (f"  ({old} stored rows from another version)" if old else ""))
    return "\n".join(out)


def _run(args) -> int:
    from pipeline.tools import core

    try:
        status = collect()
    except core.ToolError as exc:
        print(f"status: {exc}")
        return 1
    print(json.dumps(status, ensure_ascii=False, indent=2) if args.json else render(status))
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("status", help="state of the retrieval loop: lock, progress, blocks, disk (no network)")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_run)
