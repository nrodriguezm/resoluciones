"""`reso status`: database and state files only. Every row below is invented."""
import datetime as dt
import json
import os
import time

import pytest

from pipeline import cli, db, locks
from pipeline.config import settings
from pipeline.jobs import status

NOW = dt.datetime(2026, 3, 10, 12, 0, tzinfo=dt.timezone.utc)


def crawl_run(conn, started, metrics, state="ok"):
    conn.execute("insert into pipeline_runs (job_name, started_at, finished_at, status, metrics) "
                 "values ('crawl', ?, ?, ?, ?)", (started, started, state, json.dumps(metrics)))


def span(a, b, **extra):
    return {"date_from": a, "date_to": b, "failed_dates": [], "listed": 1, "discovered": 1, "fetched": 1, "pending": 0, **extra}


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    for name in ("RESO_START_YEAR", "RESO_MAX_GB", "RESO_HEARTBEAT_MAX_AGE"):
        monkeypatch.delenv(name, raising=False)
    conn = db.connect()
    for unid, fecha, path in (("a", "2026-03-02", "x"), ("b", "2026-02-03", "x"), ("c", "2026-02-04", None),
                              ("d", "2026-01-05", "x")):
        conn.execute("insert into raw_documents (unid, source_url, fecha_aprobacion, payload_path) values (?, 'u', ?, ?)",
                     (unid, fecha, path))
    crawl_run(conn, "2026-03-10 01:00:00", span("2026-03-01", "2026-03-09"))
    crawl_run(conn, "2026-03-10 02:00:00", span("2026-02-01", "2026-02-28", pending=1))
    crawl_run(conn, "2026-03-10 03:00:00", span("2026-01-01", "2026-01-31", failed_dates=["2026-01-07"]))
    blocked = span("2025-12-01", "2025-12-31", error="Blocked('bot-protection challenge page')")
    crawl_run(conn, "2026-03-09 05:00:00", blocked, "error")
    crawl_run(conn, "2026-02-01 05:00:00", blocked, "error")                 # older than a week
    crawl_run(conn, "2026-03-09 06:00:00", span("2025-12-01", "2025-12-31", error="KeyError()"), "error")
    conn.commit()
    conn.close()
    (tmp_path / ".backfill-next-month").write_text("2025-12-01\n")
    (tmp_path / ".crawl.lock").write_text("pid=7\nhost=box\nstarted=2026-03-10T00:00:00+00:00\nstart_year=2025\nmax_gb=50\n")
    return tmp_path


def test_collect(data):
    s = status.collect(NOW)
    assert s["last_crawl_ok"]["at"] == "2026-03-10T03:00:00+00:00"
    assert (s["phase"], s["current_month"], s["start_year"]) == ("backfill", "2025-12", 2025)
    assert [b["at"] for b in s["blocks_last_7_days"]] == ["2026-03-09T05:00:00+00:00"]
    assert s["months"]["complete"] == ["2026-03"]                            # up to yesterday
    left = {m["month"]: m for m in s["months"]["incomplete"]}
    assert left["2026-02"]["pending"] == 1 and left["2026-02"]["days_not_listed"] == 0
    assert left["2026-01"]["days_not_listed"] == 1                           # a listing failed that day
    assert left["2025-12"]["days_not_listed"] == 31 and len(left) == 14      # failed runs cover nothing
    assert s["pending"] == {"to_download": 1, "to_parse": 3}
    assert s["disk"]["limit_gb"] == 50 and s["disk"]["used_bytes"] > 0
    assert s["versions"]["facts"]["code"].endswith("+multas-v3")
    assert s["loop"]["healthy"] is False and s["loop"]["lock_held"] is False


def test_month_listed_as_empty_is_not_complete(data):
    conn = db.connect()
    crawl_run(conn, "2026-03-10 04:00:00", span("2025-11-01", "2025-11-30", listed=0))
    conn.commit()
    conn.close()
    assert "2025-11" in [m["month"] for m in status.collect(NOW)["months"]["incomplete"]]


def test_lock_heartbeat_block_and_phase(data):
    (data / ".backfill-next-month").write_text("2024-12-01\n")
    (data / ".backfill-heartbeat").write_text("waiting after a block\n")
    (data / ".blocked-until").write_text(str(int(time.time()) + 600))
    (data / ".keep-last-recent").write_text("1767225600")
    with locks.crawl_lock():
        s = status.collect()
        assert s["loop"]["lock_held"] and s["loop"]["holder"]["pid"] == str(os.getpid())
    (data / ".crawl.lock").write_text("start_year=2025\n")
    s = status.collect()
    assert not s["loop"]["lock_held"] and s["loop"]["healthy"] and s["loop"]["blocked_until"]
    assert (s["phase"], s["current_month"]) == ("keep-current", None)
    assert s["last_recent_check"] == "2026-01-01T00:00:00+00:00"
    assert "no request until" in status.render(s)
    os.utime(data / ".backfill-heartbeat", (time.time() - 11000,) * 2)
    assert not status.collect()["loop"]["healthy"]


def test_cli_text_and_json_and_no_writes(data, capsys):
    before = (data / "t.db").read_bytes()
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    assert "free (last holder below) [pid 7" in text and "phase:         backfill, month 2025-12" in text
    assert cli.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["pending"]["to_download"] == 1
    assert (data / "t.db").read_bytes() == before


def test_empty_data_dir(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "none.db")
    assert cli.main(["status"]) == 1 and "not found" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []
