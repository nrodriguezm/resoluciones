from pipeline import db


def test_schema_applies_and_fts_syncs(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    conn.execute("insert into raw_documents (unid, source_url) values ('a', 'u')")
    conn.execute(
        "insert into resoluciones (unid, numero, resumen, tema, texto) values ('a', '1/26', 'r', 't', 'prórroga de licitación')"
    )
    hit = conn.execute("select rowid from resoluciones_fts where resoluciones_fts match 'prorroga'").fetchall()
    assert len(hit) == 1
    assert conn.execute("select vec_version()").fetchone()[0]


def test_pipeline_run_records_metrics(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    with db.pipeline_run(conn, "demo") as metrics:
        metrics["n"] = 3
    row = conn.execute("select status, metrics from pipeline_runs").fetchone()
    assert row["status"] == "ok" and '"n": 3' in row["metrics"]
