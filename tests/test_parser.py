"""Parser stage. Fixtures are real pages with names, C.I., expediente and invoice numbers
replaced by invented ones; structure and ISO-8859-1 encoding are untouched."""
import argparse
import hashlib
import json
import re
from pathlib import Path

import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import parse as parse_job
from pipeline.transforms.html_parser import ParseError, parse_document

FIXTURES = Path(__file__).parent / "fixtures"


def _raw(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _assert_clean(texto: str) -> None:
    lines = texto.split("\n")
    assert all(line and line == line.strip() for line in lines)  # no blank or padded lines
    assert "  " not in texto and "\xa0" not in texto
    assert not re.search(r"<\w+|window\.|function |ecblank|Buscar por|&\w+;", texto)
    assert "2.16.1.0" not in texto  # hidden browser-extension marker pasted into some documents


def test_short_delegated_resolution():
    p = parse_document(_raw("doc_short.html"))
    assert p.numero == "9001/26/5110"
    assert p.expediente == "2026-9999-98-000001"
    assert p.departamento == "ADMINISTRACION DE RECURSOS HUMANOS"
    assert p.tema == "LICENCIAS"
    assert p.fecha == "2026-12-21"
    assert p.resumen == "Se autoriza licencia adelantada al funcionario Joaquín Ibáñez."
    assert p.firmante == "Ramón Añasco, Dir (I) Servicio de Administración de Gestión Humana"
    lines = p.texto.split("\n")
    assert len(lines) == 13
    assert lines[0] == "Montevideo, 21 de Diciembre de 2026.-"
    assert lines[1] == ("VISTO: las presentes actuaciones promovidas por el funcionario Joaquín Ibáñez "
                        "quien se desempeña en el Municipio F - Base Operativa;")
    assert lines[2].startswith("RESULTANDO: 1º.) que solicita el adelanto de 1 (un) día")
    assert "al funcionario Joaquín Ibáñez, C.I. Nº 9123456, el día 26 de octubre de 2026.-" in lines[-3]
    assert lines[-1] == "Ramón Añasco, Dir (I) Servicio de Administración de Gestión Humana.-"
    assert "Resumen:" not in p.texto and "Nro de Expediente" not in p.texto
    _assert_clean(p.texto)


def test_resolution_with_table():
    p = parse_document(_raw("doc_table.html"))
    assert p.numero == "9002/26/1000"
    assert p.expediente == "2026-9999-98-000002"
    assert p.departamento == "SECRETARIA GENERAL"
    assert p.tema == "REITERACION DE GASTOS"
    assert p.fecha == "2026-12-21"
    assert p.resumen == ("Se reitera el gasto de las sumas que se indican a favor de COTRASUR, "
                         "correspondiente a boletos para concejales vecinales de enero a diciembre de 2025.-")
    assert p.firmante == "Dra. Lucía Peñalva, Secretaria General"
    lines = p.texto.split("\n")
    assert lines[0] == "Montevideo, 21 de Diciembre de 2026.-"
    assert lines[1].startswith("VISTO: las presentes actuaciones relacionadas con el gasto")
    header = lines.index("Factura | Monto | Referencia")
    table = lines[header:header + 13]
    assert table[1] == "5900000097 | $ 7.875,oo | Enero/25"
    assert table[12] == "5900000555 | $ 9.780,oo | Febrero/25"
    assert all(row.count(" | ") == 2 for row in table)
    assert sum(" | " in line for line in lines) == 13  # layout tables do not leak separators
    assert lines[header + 13].startswith("2.- Comuníquese al Departamento de Recursos Financieros")
    assert lines[-1] == "Dra. Lucía Peñalva, Secretaria General.-"
    _assert_clean(p.texto)


def test_intendente_resolution_two_signers():
    raw = _raw("doc_intendente.html")
    assert b"2.16.1.0" in raw  # the fixture really carries the hidden junk the parser must drop
    p = parse_document(raw)
    assert p.numero == "9003/26"
    assert p.expediente == "2026-9999-98-000003"
    assert p.departamento == "GESTIÓN HUMANA Y RECURSOS MATERIALES"
    assert p.tema == "CONTRATACIONES"
    assert p.fecha == "2026-12-21"
    assert p.resumen.startswith("CONTRATACIONES - SE CONTRATAR AL/ A LA CIUDADANO/A BRUNO ACUÑA Y OTROS/AS,")
    assert p.resumen.endswith("EN LOS DESTINOS QUE SE INDICAN.-")
    assert p.firmante == ("ANDRÉS NICOLÁS QUIROGA BENÍTEZ, INTENDENTE DE MONTEVIDEO; "
                          "LUCÍA INÉS PEÑALVA SUÁREZ, SECRETARIA GENERAL")
    lines = p.texto.split("\n")
    assert len(lines) == 24
    assert lines[0] == "Montevideo, 21 de Diciembre de 2026.-"
    assert "EL INTENDENTE DE MONTEVIDEO" in lines and "RESUELVE:" in lines
    header = lines.index("C.I. | NOMBRE | DESTINO")
    assert lines[header + 1] == "9234561 | BRUNO ACUÑA | 8000 - DEPARTAMENTO DE CULTURA"
    assert lines[header + 4] == ("9234564 | IVÁN ZUBIRÍA MORA | DESARROLLO AMBIENTAL - Unidad 4400 - "
                                 "División Limpieza y Gestión de Residuos")
    assert lines[-2:] == ["ANDRÉS NICOLÁS QUIROGA BENÍTEZ, INTENDENTE DE MONTEVIDEO.-",
                          "LUCÍA INÉS PEÑALVA SUÁREZ, SECRETARIA GENERAL.-"]
    _assert_clean(p.texto)


@pytest.mark.parametrize("name", ["doc_short.html", "doc_table.html", "doc_intendente.html"])
def test_visible_header_fallback_matches_hidden_fields(name):
    """Without the hidden form fields the visible header yields the same metadata;
    the signer is not guessed."""
    full = parse_document(_raw(name))
    stripped = re.sub(rb'<input name="[^"]+" type="hidden" value="[^"]*">\r?\n?', b"", _raw(name))
    assert b"Res_Numero\" type" not in stripped
    p = parse_document(stripped)
    for field in ("numero", "expediente", "departamento", "tema", "fecha", "resumen", "texto"):
        assert getattr(p, field) == getattr(full, field), field
    assert p.firmante is None


def test_missing_fields_are_none_and_missing_body_raises():
    html = ('<html><body><div id="cuerpores"><p>Montevideo, 3 de Marzo de 2020.-</p>'
            "<p>VISTO: algo;</p><p>RESUELVE: 1.- Nada.</p></div></body></html>").encode("iso-8859-1")
    p = parse_document(html)
    assert p.texto == "Montevideo, 3 de Marzo de 2020.-\nVISTO: algo;\nRESUELVE: 1.- Nada."
    assert (p.numero, p.expediente, p.departamento, p.tema, p.fecha, p.resumen, p.firmante) == (None,) * 7

    with pytest.raises(ParseError):
        parse_document(b"<html><body><p>Error 404</p></body></html>")
    with pytest.raises(ParseError):
        parse_document(b'<html><body><div id="cuerpores"><p>Sin contenido</p></div></body></html>')


# --- job -------------------------------------------------------------------------------------

@pytest.fixture
def env(tmp_path, monkeypatch):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "RAW_DATA_DIR", raw_dir)
    conn = db.connect()
    yield conn, raw_dir
    conn.close()


def _add_raw(conn, raw_dir, unid, payload: bytes, **index):
    path = f"2026/12/21/{unid}.html"
    (raw_dir / path).parent.mkdir(parents=True, exist_ok=True)
    (raw_dir / path).write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    conn.execute(
        "insert into raw_documents (unid, source_url, fecha_aprobacion, numero, departamento, tema, "
        "resumen, payload_path, payload_hash) values (?, ?, ?, ?, ?, ?, ?, ?, ?) "
        "on conflict(unid) do update set payload_hash = excluded.payload_hash",
        (unid, f"https://example.test/0/{unid}?OpenDocument", index.get("fecha", "2026-12-21"),
         index.get("numero"), index.get("departamento"), index.get("tema"), index.get("resumen"),
         path, digest),
    )
    conn.commit()
    return digest


def _fts(conn, query):
    return [r[0] for r in conn.execute(
        "select rowid from resoluciones_fts where resoluciones_fts match ? order by rowid", (query,))]


def _run(**kwargs):
    args = argparse.Namespace(limit=kwargs.get("limit"), reparse=kwargs.get("reparse", False))
    return parse_job.run(args)


def _last_metrics(conn):
    row = conn.execute("select status, metrics from pipeline_runs where job_name = 'parse' "
                       "order by id desc limit 1").fetchone()
    assert row["status"] == "ok"
    return json.loads(row["metrics"])


def test_register_adds_parse_subcommand():
    parser = argparse.ArgumentParser()
    parse_job.register(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["parse", "--limit", "5", "--reparse"])
    assert args.limit == 5 and args.reparse is True and args.func is parse_job.run
    assert parser.parse_args(["parse"]).limit is None


def test_job_insert_skip_update_and_fts(env, capsys):
    conn, raw_dir = env
    digest_a = _add_raw(conn, raw_dir, "a" * 32, _raw("doc_short.html"), numero="INDEX/1", tema="INDEX TEMA")
    _add_raw(conn, raw_dir, "b" * 32, _raw("doc_table.html"))
    conn.execute("insert into raw_documents (unid, source_url) values ('nofetch', 'u')")  # no payload yet
    conn.commit()

    # insert
    assert _run() == 0
    assert "parse: 2 parsed, 0 updated, 0 failed" in capsys.readouterr().out
    m = _last_metrics(conn)
    assert (m["parsed"], m["updated"], m["failed"]) == (2, 0, 0)
    assert (m["null_expediente"], m["null_firmante"]) == (0, 0)
    row = conn.execute("select * from resoluciones where unid = ?", ("a" * 32,)).fetchone()
    assert row["numero"] == "9001/26/5110" and row["tema"] == "LICENCIAS"  # document wins over index
    assert row["expediente"] == "2026-9999-98-000001" and row["fecha"] == "2026-12-21"
    assert row["firmante"].startswith("Ramón Añasco")
    assert row["source_url"] == "https://example.test/0/" + "a" * 32 + "?OpenDocument"
    assert row["payload_hash"] == digest_a
    id_a = row["id"]
    assert _fts(conn, "operativa") == [id_a] and _fts(conn, "ibanez") == [id_a]
    assert conn.execute("select count(*) from resoluciones").fetchone()[0] == 2

    # unchanged: nothing to do
    _run()
    m = _last_metrics(conn)
    assert (m["candidates"], m["parsed"], m["updated"], m["failed"]) == (0, 0, 0, 0)

    # changed payload: same row id, new content, FTS follows
    changed = _raw("doc_short.html").replace(b"Base Operativa", b"Base Zeppelin")
    digest_a2 = _add_raw(conn, raw_dir, "a" * 32, changed)
    assert digest_a2 != digest_a
    _run()
    m = _last_metrics(conn)
    assert (m["parsed"], m["updated"], m["failed"]) == (0, 1, 0)
    row = conn.execute("select * from resoluciones where unid = ?", ("a" * 32,)).fetchone()
    assert row["id"] == id_a and row["payload_hash"] == digest_a2
    assert "Base Zeppelin" in row["texto"]
    assert _fts(conn, "operativa") == [] and _fts(conn, "zeppelin") == [id_a]
    assert _fts(conn, "COTRASUR") != []
    assert conn.execute("select count(*) from resoluciones").fetchone()[0] == 2

    # --reparse touches everything, ids stay
    _run(reparse=True)
    m = _last_metrics(conn)
    assert (m["parsed"], m["updated"]) == (0, 2)
    assert conn.execute("select id from resoluciones where unid = ?", ("a" * 32,)).fetchone()[0] == id_a

    # the same page read differently: facts and label are marked stale, the act keeps its row
    conn.execute("create table if not exists cls_labels (resolucion_id integer, x text)")
    for rid in (id_a, id_a + 1):
        conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                     "values (?, 'INTENDENTE', 'otros', 'directa', 'otros', 'x', 'alta', '', 'facts-v0')", (rid,))
        conn.execute("insert into cls_labels (resolucion_id) values (?)", (rid,))
    conn.execute("update resoluciones set texto = 'leído mal' where id = ?", (id_a,))
    conn.commit()
    _run(reparse=True)
    assert dict(conn.execute("select resolucion_id, extractor from actos")) == {id_a: "facts-v0?", id_a + 1: "facts-v0"}
    assert [row[0] for row in conn.execute("select resolucion_id from cls_labels")] == [id_a + 1]

    # --limit
    _run(reparse=True, limit=1)
    assert _last_metrics(conn)["updated"] == 1


def test_job_bad_document_is_counted_and_index_metadata_is_the_fallback(env, capsys):
    conn, raw_dir = env
    _add_raw(conn, raw_dir, "bad", b"<html><body>Error 500</body></html>")
    bare = ('<html><body><div id="cuerpores"><p>Montevideo, 21 de Diciembre de 2026.-</p>'
            "<p>VISTO: la gestión;</p><p>RESUELVE: 1.- Archívese.</p></div></body></html>")
    _add_raw(conn, raw_dir, "bare", bare.encode("iso-8859-1"), numero="77/26", departamento="CULTURA",
             tema="VARIOS", resumen="Se archiva.", fecha="2026-12-21")
    conn.execute("insert into raw_documents (unid, source_url, payload_path, payload_hash) "
                 "values ('gone', 'u', 'missing/file.html', 'x')")
    conn.commit()

    assert _run() == 0
    assert "1 parsed, 0 updated, 2 failed" in capsys.readouterr().out
    m = _last_metrics(conn)
    assert (m["parsed"], m["failed"], m["null_expediente"], m["null_firmante"]) == (1, 2, 1, 1)
    assert m["index_fallbacks"] == 1 and len(m["errors"]) == 2
    row = conn.execute("select * from resoluciones").fetchone()
    assert (row["unid"], row["numero"], row["departamento"], row["tema"], row["resumen"], row["fecha"]) == (
        "bare", "77/26", "CULTURA", "VARIOS", "Se archiva.", "2026-12-21")
    assert row["expediente"] is None and row["firmante"] is None
    assert row["texto"].endswith("RESUELVE: 1.- Archívese.")
