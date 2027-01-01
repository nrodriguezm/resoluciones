"""Collector stage: index parsing, raw storage and the crawl job. No network."""
import datetime as dt
import hashlib
import json
from pathlib import Path

import httpx
import pytest

from pipeline import cli, db
from pipeline.collectors import index_walker
from pipeline.collectors.document_fetcher import FetchError, PoliteClient, fetch_document
from pipeline.collectors.index_walker import IndexTruncated, fetch_index, parse_index
from pipeline.config import settings
from pipeline.jobs import crawl
from pipeline.storage import raw_writer

FIXTURE = Path(__file__).parent / "fixtures" / "index_sample.html"
DAY = dt.date(2026, 12, 29)
EMPTY_PAGE = (
    "<html><body><b>Resoluciones aprobadas el 2026/12/27</b>"
    "<h2>No se ha hallado ning\u00fan documento</h2></body></html>"
).encode("iso-8859-1")


def doc_page(unid: str) -> bytes:
    return (
        f'<html><body><div id="cuerpores">Resoluci\u00f3n {unid}: VISTO...</div></body></html>'
    ).encode("iso-8859-1")


@pytest.fixture
def index_bytes() -> bytes:
    return FIXTURE.read_bytes()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "RAW_DATA_DIR", tmp_path / "raw")
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "reso.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)          # the crawl lock lives here
    return tmp_path


class FakeSite:
    """httpx.MockTransport handler: the fixture on DAY, an empty listing on other dates."""

    def __init__(self, index_bytes):
        self.index_bytes = index_bytes
        self.requests: list[str] = []
        self.broken: set[str] = set()    # unids answered with a page that has no body
        self.failures: dict[str, int] = {}  # unid -> how many 503s to serve first

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        assert request.headers["user-agent"] == settings.USER_AGENT
        if "BetaWebFechaAp" in url:
            listed = "RestrictToCategory=2026/12/29" in url
            return httpx.Response(200, content=self.index_bytes if listed else EMPTY_PAGE)
        unid = url.split("/0/")[1].split("?")[0]
        if self.failures.get(unid, 0) > 0:
            self.failures[unid] -= 1
            return httpx.Response(503)
        if unid in self.broken:
            return httpx.Response(200, content=b"<html>Entry not found in index</html>")
        return httpx.Response(200, content=doc_page(unid))

    def client(self) -> PoliteClient:
        return PoliteClient(transport=httpx.MockTransport(self), delay=0)

    def doc_requests(self) -> list[str]:
        return [url for url in self.requests if "OpenDocument" in url]


# --- index_walker ---------------------------------------------------------------------------

def test_parse_index_reads_hierarchy_and_rows(index_bytes):
    entries = parse_index(index_bytes.decode(settings.SOURCE_ENCODING))
    assert len(entries) == 8
    first = entries[0]
    assert first.unid == "a1" * 16
    assert first.numero == "901/26/5110"
    assert first.departamento == "ADMINISTRACION DE RECURSOS HUMANOS"
    assert first.tema == "DESCANSOS COMPENSATORIOS"
    assert first.resumen == "Se prorroga descanso compensatorio a la funcionaria Jacinta Ejemplo."
    assert [e.tema for e in entries[:3]] == [
        "DESCANSOS COMPENSATORIOS", "DESCANSOS COMPENSATORIOS", "HORAS EXTRAS (175.6)",
    ]


def test_parse_index_decodes_accents_and_entities(index_bytes):
    by_numero = {e.numero: e for e in parse_index(index_bytes.decode(settings.SOURCE_ENCODING))}
    recurso = by_numero["5901/26"]
    assert recurso.departamento == "ASESOR\u00cdA JUR\u00cdDICA"
    assert "REPOSICI\u00d3N" in recurso.resumen and "N.\u00b0 999999" in recurso.resumen
    convenio = by_numero["5902/26"]
    assert convenio.tema == "OBRAS & CONVENIOS"
    assert '"La Imaginaria"' in convenio.resumen


def test_parse_index_lowercases_unid_and_allows_missing_tema(index_bytes):
    html = index_bytes.decode(settings.SOURCE_ENCODING)
    assert "A3" * 16 in html  # listed in uppercase in the page
    entries = parse_index(html)
    assert "a3" * 16 in {e.unid for e in entries}
    direct = [e for e in entries if e.departamento == "SECRETARIA GENERAL"]
    assert len(direct) == 2 and all(e.tema is None for e in direct)


def test_parse_index_empty_day_is_no_documents():
    assert parse_index(EMPTY_PAGE.decode(settings.SOURCE_ENCODING)) == []
    assert parse_index("") == []


def test_fetch_index_builds_dated_url(index_bytes):
    site = FakeSite(index_bytes)
    entries = fetch_index(site.client(), DAY)
    assert len(entries) == 8
    assert site.requests == [index_walker.index_url(DAY)]
    assert "RestrictToCategory=2026/12/29" in site.requests[0]


def test_fetch_index_reports_a_listing_cut_at_count(index_bytes, monkeypatch):
    # the fixture has 16 view rows (8 categories + 8 documents)
    assert index_walker.count_rows(index_bytes.decode(settings.SOURCE_ENCODING)) == 16
    monkeypatch.setattr(
        settings, "INDEX_URL_TEMPLATE", settings.INDEX_URL_TEMPLATE.replace("Count=2000", "Count=16")
    )
    with pytest.raises(IndexTruncated):
        fetch_index(FakeSite(index_bytes).client(), DAY)


# --- document_fetcher -----------------------------------------------------------------------

def test_fetch_document_rejects_page_without_body(index_bytes):
    site = FakeSite(index_bytes)
    site.broken.add("b1" * 16)
    assert fetch_document(site.client(), "a1" * 16) == doc_page("a1" * 16)
    with pytest.raises(FetchError):
        fetch_document(site.client(), "b1" * 16)


def test_client_retries_5xx_then_gives_up(index_bytes):
    site = FakeSite(index_bytes)
    site.failures = {"a1" * 16: 2, "a2" * 16: 3}
    client = site.client()
    assert fetch_document(client, "a1" * 16) == doc_page("a1" * 16)  # third try works
    with pytest.raises(FetchError):
        fetch_document(client, "a2" * 16)
    assert len(site.requests) == 6


def test_client_does_not_retry_4xx():
    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(404)

    with pytest.raises(FetchError):
        PoliteClient(transport=httpx.MockTransport(handler), delay=0).get("https://example.test/x")
    assert len(calls) == 1


def test_client_pauses_between_requests():
    naps = []
    client = PoliteClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"ok")),
        delay=30, sleep=naps.append,
    )
    client.get("https://example.test/1")
    assert naps == []
    client.get("https://example.test/2")
    assert len(naps) == 1 and 29 < naps[0] <= 30


# --- raw_writer -----------------------------------------------------------------------------

def test_write_raw_is_untouched_and_idempotent(workspace):
    content = "<p>Resoluci\u00f3n</p>\r\n".encode("iso-8859-1")
    unid = "ab" * 16
    path, sha256 = raw_writer.write_raw(unid, "2026-12-29", content)
    assert path == f"2026/12/{unid}.html"
    assert sha256 == hashlib.sha256(content).hexdigest()
    target = settings.RAW_DATA_DIR / path
    assert target.read_bytes() == content
    mtime = target.stat().st_mtime_ns

    assert raw_writer.write_raw(unid, dt.date(2026, 12, 29), content) == (path, sha256)
    assert target.stat().st_mtime_ns == mtime  # same bytes: not rewritten
    assert [p.name for p in target.parent.iterdir()] == [f"{unid}.html"]  # no tmp left behind

    _, other = raw_writer.write_raw(unid, "2026-12-29", b"changed")
    assert target.read_bytes() == b"changed" and other != sha256


def test_write_raw_rejects_bad_unid(workspace):
    with pytest.raises(ValueError):
        raw_writer.write_raw("../../etc/passwd", "2026-12-29", b"x")


# --- crawl job ------------------------------------------------------------------------------

def test_crawl_discovers_fetches_and_is_idempotent(workspace, index_bytes):
    site = FakeSite(index_bytes)
    conn = db.connect()
    first = crawl.run_crawl(conn, dt.date(2026, 12, 27), DAY, client=site.client())
    assert (first["dates"], first["empty_dates"], first["failed_dates"]) == (3, 2, [])
    assert (first["discovered"], first["fetched"], first["skipped"], first["failed"]) == (8, 8, 0, 0)

    rows = conn.execute("select * from raw_documents order by rowid").fetchall()
    assert len(rows) == 8
    for row in rows:
        raw = (settings.RAW_DATA_DIR / row["payload_path"]).read_bytes()
        assert raw == doc_page(row["unid"])
        assert row["payload_path"] == f"2026/12/{row['unid']}.html"
        assert row["payload_hash"] == hashlib.sha256(raw).hexdigest()
        assert row["fetched_at"] and row["fecha_aprobacion"] == "2026-12-29"
        assert row["source_url"] == settings.DOC_URL_TEMPLATE.format(unid=row["unid"])
    assert rows[-1]["tema"] is None and rows[0]["tema"] == "DESCANSOS COMPENSATORIOS"

    before = [tuple(row) for row in rows]
    second = crawl.run_crawl(conn, dt.date(2026, 12, 27), DAY, client=site.client())
    assert (second["discovered"], second["fetched"], second["skipped"], second["failed"]) == (0, 0, 8, 0)
    assert len(site.doc_requests()) == 8  # nothing downloaded twice
    assert [tuple(r) for r in conn.execute("select * from raw_documents order by rowid")] == before

    runs = conn.execute("select job_name, status, metrics from pipeline_runs order by id").fetchall()
    assert [(r["job_name"], r["status"]) for r in runs] == [("crawl", "ok"), ("crawl", "ok")]
    assert json.loads(runs[0]["metrics"])["fetched"] == 8


def test_crawl_limit_resumes_and_index_only_fetches_nothing(workspace, index_bytes):
    site = FakeSite(index_bytes)
    conn = db.connect()
    only_index = crawl.run_crawl(conn, DAY, DAY, index_only=True, client=site.client())
    assert (only_index["discovered"], only_index["fetched"], only_index["pending"]) == (8, 0, 8)
    assert site.doc_requests() == []

    part = crawl.run_crawl(conn, DAY, DAY, limit=3, client=site.client())
    assert (part["discovered"], part["fetched"], part["skipped"], part["pending"]) == (0, 3, 0, 5)
    rest = crawl.run_crawl(conn, DAY, DAY, client=site.client())
    assert (rest["fetched"], rest["skipped"], rest["pending"]) == (5, 3, 0)
    assert len(set(site.doc_requests())) == len(site.doc_requests()) == 8


def test_crawl_keeps_payload_when_index_metadata_changes(workspace, index_bytes):
    site = FakeSite(index_bytes)
    conn = db.connect()
    crawl.run_crawl(conn, DAY, DAY, client=site.client())
    unid = "a1" * 16
    payload = tuple(conn.execute(
        "select payload_path, payload_hash, fetched_at from raw_documents where unid = ?", (unid,)
    ).fetchone())

    site.index_bytes = index_bytes.replace(b"Jacinta Ejemplo", b"Jacinta Corregida")
    crawl.run_crawl(conn, DAY, DAY, client=site.client())
    row = conn.execute("select * from raw_documents where unid = ?", (unid,)).fetchone()
    assert row["resumen"].endswith("Jacinta Corregida.")
    assert (row["payload_path"], row["payload_hash"], row["fetched_at"]) == payload


def test_crawl_does_not_store_failed_documents_and_retries_them_later(workspace, index_bytes):
    site = FakeSite(index_bytes)
    bad = "c1" * 16
    site.broken.add(bad)
    conn = db.connect()
    metrics = crawl.run_crawl(conn, DAY, DAY, client=site.client(), log=lambda *a, **k: None)
    assert (metrics["fetched"], metrics["failed"], metrics["pending"]) == (7, 1, 1)
    row = conn.execute("select * from raw_documents where unid = ?", (bad,)).fetchone()
    assert row["payload_path"] is None and row["fetched_at"] is None
    assert not (settings.RAW_DATA_DIR / "2026" / "12" / f"{bad}.html").exists()

    site.broken.clear()
    again = crawl.run_crawl(conn, DAY, DAY, client=site.client())
    assert (again["fetched"], again["skipped"], again["failed"]) == (1, 7, 0)


def test_cli_registers_crawl_with_defaults(workspace, index_bytes, monkeypatch, capsys):
    site = FakeSite(index_bytes)
    monkeypatch.setattr(crawl, "PoliteClient", site.client)
    assert cli.main(["crawl", "--from", "2026-12-29", "--to", "2026-12-29", "--limit", "2"]) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith("crawl 2026-12-29..2026-12-29:") and "\n" not in out
    assert "discovered=8 fetched=2 skipped=0 failed=0 pending=6" in out

    site.requests.clear()
    assert cli.main(["crawl", "--index-only"]) == 0  # last 7 days ending yesterday
    assert len(site.requests) == 7 and site.doc_requests() == []
    yesterday = dt.date.today() - dt.timedelta(days=1)
    assert site.requests[-1] == index_walker.index_url(yesterday)


# --- bot protection: the site answers HTTP 200 with a challenge page ---

CHALLENGE_PAGE = (
    b'<!DOCTYPE html><html><head><script>window["bobcmn"] = "1011/TSPD/300";</script></head>'
    b"<body>Please enable JavaScript to view the page content. Your support ID is: 1.</body></html>"
)


def test_challenge_page_raises_blocked_without_retrying():
    from pipeline.collectors.document_fetcher import Blocked, PoliteClient

    calls = []

    def handler(request):
        calls.append(request.url)
        return httpx.Response(200, content=CHALLENGE_PAGE)

    client = PoliteClient(transport=httpx.MockTransport(handler), delay=0, sleep=lambda s: None)
    with pytest.raises(Blocked):
        client.get("https://example.invalid/x")
    assert len(calls) == 1


def test_index_page_without_rows_or_empty_notice_is_an_error():
    import datetime as dt

    from pipeline.collectors.document_fetcher import FetchError, PoliteClient
    from pipeline.collectors.index_walker import fetch_index

    client = PoliteClient(
        transport=httpx.MockTransport(lambda r: httpx.Response(200, content=b"<html>mantenimiento</html>")),
        delay=0, sleep=lambda s: None,
    )
    with pytest.raises(FetchError):
        fetch_index(client, dt.date(2026, 1, 5))


def test_crawl_stops_asking_after_consecutive_listing_failures(workspace):
    """A site that is down must not be asked for the other 115 days of a late check."""
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(404)

    client = PoliteClient(transport=httpx.MockTransport(handler), delay=0)
    metrics = crawl.run_crawl(db.connect(), dt.date(2026, 12, 1), dt.date(2026, 12, 30), client=client,
                              log=lambda *a, **k: None)
    assert len(asked) == crawl.MAX_CONSECUTIVE_FAILURES
    assert len(metrics["failed_dates"]) == 30 and "listing" in metrics["aborted"]
    line = crawl.summary_line(metrics)
    assert "failed_dates=2026-12-01," in line and line.endswith(" aborted=listings")      # what the loop retries on


def test_report_new_says_which_months_and_offices_were_late(workspace, index_bytes, monkeypatch, capsys):
    site = FakeSite(index_bytes)
    monkeypatch.setattr(crawl, "PoliteClient", site.client)
    argv = ["crawl", "--from", "2026-12-29", "--to", "2026-12-29", "--index-only", "--report-new"]
    assert cli.main(argv) == 0
    first, summary = capsys.readouterr().out.strip().splitlines()
    assert first.startswith("crawl new: 8 newly listed in 2026-12-29..2026-12-29 by month [2026-12=8] by office [")
    assert summary.startswith("crawl 2026-12-29")
    cli.main(argv)
    assert capsys.readouterr().out.startswith("crawl new: 0 newly listed in 2026-12-29..2026-12-29 by month [-] by office [-]")
    assert (crawl._office("925/26/5110"), crawl._office("5678/26"), crawl._office(None)) == ("/5110", "central", "central")


def test_request_delay_has_a_floor():
    import subprocess
    import sys

    def delay(value):
        code = "from pipeline.config import settings; print(settings.REQUEST_DELAY_SECONDS)"
        env = {"PATH": ""} if value is None else {"PATH": "", "RESO_REQUEST_DELAY": value}
        return float(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=True).stdout)
    assert (delay(None), delay("0.1"), delay("-1"), delay("nan"), delay(""), delay("4")) == (2.5, 2.5, 2.5, 2.5, 2.5, 4.0)
