"""Data-quality layer: canonical categories, entity name index, extraction tracking, aliases.

Every name, number and document here is invented.
"""
import hashlib
import sqlite3

import pytest

from pipeline import cli, db
from pipeline.config import category_aliases as cats
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import entities as entities_job
from pipeline.jobs import parse as parse_job
from pipeline.search import query as q
from pipeline.tools import core
from pipeline.tools.core import call_tool
from pipeline.transforms.html_parser import parse_document


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "RAW_DATA_DIR", tmp_path / "raw")
    core._schema_cache.clear()
    connection = db.connect()
    yield connection
    connection.close()


def add_resolucion(conn, n, texto="VISTO: nada;", *, departamento=None, tema=None, firmante=None,
                   numero="auto", payload_hash=None, fecha="2044-05-01"):
    unid = f"{n:032x}"
    conn.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (unid,))
    conn.execute(
        "insert into resoluciones (id, unid, numero, departamento, tema, fecha, resumen, texto, firmante, payload_hash) "
        "values (?, ?, ?, ?, ?, ?, 'Resumen inventado.', ?, ?, ?)",
        (n, unid, f"{n}/44" if numero == "auto" else numero, departamento, tema, fecha, texto, firmante, payload_hash),
    )
    conn.commit()


def entity_id(conn, tipo, valor_norm):
    row = conn.execute("select id from entities where tipo = ? and valor_norm = ?", (tipo, valor_norm)).fetchone()
    return row[0] if row else None


# ------------------------------------------------------------------ 1. canonical categories

def test_canonical_category_functions():
    assert cats.canonical_departamento("Asesoría  Jurídica") == "ASESORIA JURIDICA"
    assert cats.canonical_departamento("ASESORIA JURIDICA") == "ASESORIA JURIDICA"
    assert cats.canonical_tema("REITERACIÓN DE GASTOS") == "REITERACION DE GASTO"
    assert cats.canonical_tema("REITERACIONES PAGO/GASTOS") == "REITERACION DE GASTO"
    assert cats.canonical_tema("AYUDA EONCÓMICA - PAGOS") == "AYUDA ECONOMICA - PAGOS"
    assert cats.canonical_tema("MULTAS CGM") == "MULTAS CGM"            # similar is not the same
    assert cats.canonical_tema("AUTORIZACIONES PAGO/GASTOS") == "AUTORIZACIONES PAGO/GASTOS"
    assert cats.canonical_tema("Resumen:") is None and cats.canonical_tema("  ") is None
    assert cats.canonical_tema(None) is None
    # the map is data: canonical values are never aliases themselves, keys are normalized
    for aliases in (cats.TEMA_ALIASES, cats.DEPARTAMENTO_ALIASES):
        assert not set(aliases) & set(aliases.values())
        assert all(key == q.norm(key) and value == q.norm(value) for key, value in aliases.items())
    merged = {frozenset((a, cats.canonical_tema(a))) for a in cats.TEMA_ALIASES}
    assert all(frozenset((a, b)) not in merged for a, b, _why in cats.NOT_MERGED)


def test_refresh_fills_and_follows_the_alias_map(conn, monkeypatch):
    rows = [
        ("GESTIÓN FICTICIA", "REITERACION DE GASTO"), ("GESTION FICTICIA", "REITERACION DE GASTOS"),
        ("GESTION FICTICIA", "REITERACIONES PAGO/GASTOS"), ("CULTURA", "Reiteración  de gasto"),
        ("CULTURA", "MULTAS"), ("CULTURA", "MULTAS CGM"), (None, None), ("CULTURA", "Resumen:"),
    ]
    for n, (departamento, tema) in enumerate(rows, start=1):
        add_resolucion(conn, n, departamento=departamento, tema=tema)
    assert conn.execute("select count(*) from resoluciones where departamento_norm is not null").fetchone()[0] == 0
    assert db.refresh_derived(conn, batch=2) == {"departamento_norm": 7, "tema_norm": 6, "nombre_norm": 0}
    assert db.refresh_derived(conn) == {"departamento_norm": 0, "tema_norm": 0, "nombre_norm": 0}
    stored = conn.execute("select departamento, tema, departamento_norm, tema_norm from resoluciones order by id").fetchall()
    assert [tuple(r)[2:] for r in stored] == [
        ("GESTION FICTICIA", "REITERACION DE GASTO"), ("GESTION FICTICIA", "REITERACION DE GASTO"),
        ("GESTION FICTICIA", "REITERACION DE GASTO"), ("CULTURA", "REITERACION DE GASTO"),
        ("CULTURA", "MULTAS"), ("CULTURA", "MULTAS CGM"), (None, None), ("CULTURA", None),
    ]
    assert stored[0]["departamento"] == "GESTIÓN FICTICIA"          # the source spelling is kept

    # topics and filters work on the canonical values, whatever spelling is typed
    topics = {(t["departamento"], t["tema"]): t for t in q.topics(conn)}
    assert topics[("GESTION FICTICIA", "REITERACION DE GASTO")]["resoluciones"] == 3
    assert topics[("GESTION FICTICIA", "REITERACION DE GASTO")]["variantes"] == 3
    assert topics[("CULTURA", "MULTAS")]["resoluciones"] == 1
    assert q._resolve_category(conn, "tema", "reiteraciones pago/gastos") == ["REITERACION DE GASTO"]
    assert q._resolve_category(conn, "tema", "reiteración de gastos") == ["REITERACION DE GASTO"]
    assert q._resolve_category(conn, "tema", "pago/gastos") == ["REITERACION DE GASTO"]   # part of a source spelling
    assert q._resolve_category(conn, "tema", "multas") == ["MULTAS"]                      # exact wins over substring
    assert q._resolve_category(conn, "tema", "mult") == ["MULTAS", "MULTAS CGM"]
    assert q._resolve_category(conn, "departamento", "gestión ficticia") == ["GESTION FICTICIA"]
    assert q._resolve_category(conn, "tema", "no existe") == []
    variants = q.category_variants(conn, "tema")
    assert [v["canonical"] for v in variants] == ["REITERACION DE GASTO"]
    assert {v["valor"] for v in variants[0]["variantes"]} == {
        "REITERACION DE GASTO", "REITERACION DE GASTOS", "REITERACIONES PAGO/GASTOS", "Reiteración  de gasto"}
    assert [v["canonical"] for v in q.category_variants(conn, "departamento")] == ["GESTION FICTICIA"]

    counted = call_tool("count_resoluciones", {"tema": "REITERACIÓN DE GASTOS"})
    assert counted["total"] == 4 and counted["filters"]["tema"] == ["REITERACION DE GASTO"]
    assert {(t["departamento"], t["tema"], t["count"]) for t in counted["by_tema"]} == {
        ("GESTION FICTICIA", "REITERACION DE GASTO", 3), ("CULTURA", "REITERACION DE GASTO", 1)}
    listed = call_tool("list_topics", {})
    assert {"departamento": "GESTION FICTICIA", "resoluciones": 3} in listed["departamentos"]
    schema = call_tool("describe_schema", {})
    assert {"value": "REITERACION DE GASTO", "count": 4} in schema["temas_top"]
    assert {"value": "GESTION FICTICIA", "count": 3} in schema["departamentos"]

    # editing the alias map is applied to the stored rows by the next refresh (no re-parse)
    monkeypatch.setitem(cats.TEMA_ALIASES, "MULTAS CGM", "MULTAS")
    assert db.refresh_derived(conn)["tema_norm"] == 1
    assert q._resolve_category(conn, "tema", "mult") == ["MULTAS"]
    monkeypatch.delitem(cats.TEMA_ALIASES, "MULTAS CGM")
    assert db.refresh_derived(conn)["tema_norm"] == 1
    assert q._resolve_category(conn, "tema", "mult") == ["MULTAS", "MULTAS CGM"]


PAGE = """<html><body><form><div id="cuerpores">
<table><tr><td>Resoluci&oacute;n N&deg; 7001/44</td><td>Nro. de Expediente: 2044-1111-98-000007</td></tr>
<tr><td>{departamento}</td><td>Fecha de Aprobaci&oacute;n: 3/5/2044</td></tr></table>
<p>Tema:</p><p>{tema}</p><p>Resumen:</p><p>Se reitera un gasto inventado.</p>
<p>Montevideo, 3 de Mayo de 2044.-</p>
<p><b>VISTO:</b> la <span>Direcci</span><span>&oacute;</span><span>n</span> de un gasto {body};</p>
<p>RESUELVE: 1.- Reiterar el gasto.-</p></div></form></body></html>"""


def _add_raw(conn, unid, html, **index):
    payload = html.encode("iso-8859-1")
    path = settings.RAW_DATA_DIR / f"{unid}.html"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    conn.execute(
        "insert into raw_documents (unid, source_url, fecha_aprobacion, tema, payload_path, payload_hash) "
        "values (?, 'u', '2044-05-03', ?, ?, ?) on conflict(unid) do update set payload_hash = excluded.payload_hash",
        (unid, index.get("tema"), f"{unid}.html", hashlib.sha256(payload).hexdigest()),
    )
    conn.commit()


def test_parse_job_writes_canonical_columns_and_invalidates_only_what_changed(conn):
    _add_raw(conn, "a", PAGE.format(departamento="GESTIÓN FICTICIA", tema="REITERACIONES PAGO/GASTOS", body="uno"))
    _add_raw(conn, "b", PAGE.format(departamento="GESTION FICTICIA", tema="", body="dos"), tema="REITERACION DE GASTOS")
    m = parse_job.parse_pending(conn)
    assert (m["parsed"], m["failed"]) == (2, 0)
    rows = conn.execute("select id, departamento, tema, departamento_norm, tema_norm from resoluciones order by unid").fetchall()
    assert [tuple(r)[1:] for r in rows] == [
        ("GESTIÓN FICTICIA", "REITERACIONES PAGO/GASTOS", "GESTION FICTICIA", "REITERACION DE GASTO"),
        # an empty Tema in the page is not 'Resumen:': the index value is the fallback
        ("GESTION FICTICIA", "REITERACION DE GASTOS", "GESTION FICTICIA", "REITERACION DE GASTO"),
    ]
    # derived rows exist for both documents
    entities_job.run_entities(conn)
    for r in rows:
        conn.execute("insert into chunks (resolucion_id, seq, texto) values (?, 0, 'c')", (r["id"],))
    conn.commit()

    # --reparse with identical documents: rows are updated, nothing derived is thrown away
    m = parse_job.parse_pending(conn, reparse=True)
    assert (m["updated"], m["text_changed"]) == (2, 0)
    assert conn.execute("select count(*) from chunks").fetchone()[0] == 2
    assert conn.execute("select count(*) from entity_extractions").fetchone()[0] == 2
    assert entities_job.pending_ids(conn) == []

    # a changed body invalidates the chunks and the entities of that document only
    _add_raw(conn, "a", PAGE.format(departamento="GESTIÓN FICTICIA", tema="REITERACIONES PAGO/GASTOS", body="tres"))
    m = parse_job.parse_pending(conn)
    assert (m["updated"], m["text_changed"]) == (1, 1)
    assert [r[0] for r in conn.execute("select resolucion_id from chunks")] == [rows[1]["id"]]
    assert entities_job.pending_ids(conn) == [rows[0]["id"]]


# ------------------------------------------------------------------ 2. split letters

def test_accented_letters_in_their_own_inline_element_stay_inside_the_word():
    """Pasted documents wrap every accented letter in its own run of nested inline elements
    ('Direcci</span></strong><strong><span>&oacute;</span></strong><strong><span>n'). Inline
    elements never introduce a space: only whitespace that is in the source does."""
    run = '</span></span></strong><strong><span lang="es-ES"><span style="color: #000000;">'
    body = (
        "<p><strong><span><span>la Direcci" + run + "&oacute;" + run + "n Nacional de Polic" + run
        + "&iacute;" + run + "a Inventada practic" + run + "\xf3" + run + " una espirometr" + run
        + "&iacute;a</span></span></strong> <em>positiva</em><b>,</b> seg&uacute;n<i> el</i>\n<u>acta</u>"
        "<font>&nbsp;n&uacute;mero</font> 7;</p>"
    )
    html = ('<html><body><div id="cuerpores"><p>Montevideo, 3 de Mayo de 2044.-</p>' + body
            + "<p>RESUELVE: 1.- Arch&iacute;vese.-</p></div></body></html>")
    texto = parse_document(html.encode("iso-8859-1")).texto
    assert texto.split("\n")[1] == (
        "la Dirección Nacional de Policía Inventada practicó una espirometría positiva, "
        "según el acta número 7;"
    )


def test_split_words_are_searchable_after_parsing(conn):
    html = PAGE.format(departamento="CULTURA", tema="VARIOS", body="inventado")
    _add_raw(conn, "c", html)
    parse_job.parse_pending(conn)
    hits = conn.execute(
        "select count(*) from resoluciones_fts where resoluciones_fts match '\"direccion\"'").fetchone()[0]
    assert hits == 1
    assert "Dirección de un gasto" in conn.execute("select texto from resoluciones").fetchone()[0]


# ------------------------------------------------------------------ 3. entity name index

OLD_SCHEMA = """
create table raw_documents (unid text primary key, source_url text not null, fecha_aprobacion text,
  numero text, departamento text, tema text, resumen text, payload_path text, payload_hash text,
  discovered_at text not null default (datetime('now')), fetched_at text);
create table resoluciones (id integer primary key, unid text not null unique references raw_documents(unid),
  numero text, expediente text, departamento text, tema text, fecha text, resumen text, texto text not null,
  firmante text, source_url text, payload_hash text, parsed_at text not null default (datetime('now')));
create table entities (id integer primary key, tipo text not null, valor_norm text not null,
  nombre text not null, unique (tipo, valor_norm));
create table resolucion_entities (resolucion_id integer not null references resoluciones(id) on delete cascade,
  entity_id integer not null references entities(id) on delete cascade, rol text not null default '',
  contexto text, extractor text not null, primary key (resolucion_id, entity_id, rol));
create virtual table resoluciones_fts using fts5(numero, resumen, tema, texto,
  content='resoluciones', content_rowid='id', tokenize='unicode61 remove_diacritics 2');
create trigger resoluciones_ai after insert on resoluciones begin
  insert into resoluciones_fts(rowid, numero, resumen, tema, texto)
  values (new.id, new.numero, new.resumen, new.tema, new.texto);
end;
"""


def test_old_database_is_upgraded_in_place(tmp_path):
    """A file written before the quality columns: connect() adds them without rebuilding
    anything, the jobs backfill, and the '_meta' marker becomes entity_extractions rows."""
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    old.execute("insert into raw_documents (unid, source_url) values ('u1', 'u'), ('u2', 'u'), ('u3', 'u')")
    old.executemany(
        "insert into resoluciones (id, unid, departamento, tema, texto, payload_hash) values (?, ?, ?, ?, 't', ?)",
        [(1, "u1", "ASESORÍA FICTICIA", "PAGO", "h1"), (2, "u2", "ASESORIA FICTICIA", "PAGOS", "h2"),
         (3, "u3", None, None, "h3")])
    old.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)", [
        (1, "organizacion", "UNIFICT", "Universidad Ficticia del Plata"),
        (2, "rut", "219999990013", "RUT 219999990013 (Cooperativa Inventada)"),
        (3, "_meta", "SIN-ENTIDADES:rules-v1", "sin entidades"),
    ])
    old.executemany(
        "insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, ?, '', 'rules-v1')",
        [(1, 1, ""), (1, 2, "proveedor"), (2, 3, "_sin_entidades")])
    old.commit()
    old.close()

    conn = db.connect(path)
    try:
        columns = {r[1] for r in conn.execute("pragma table_info(resoluciones)")}
        assert {"departamento_norm", "tema_norm"} <= columns
        assert "nombre_norm" in {r[1] for r in conn.execute("pragma table_info(entities)")}
        assert conn.execute("select count(*) from resoluciones").fetchone()[0] == 3      # nothing rebuilt
        # the trigram index was built from the existing rows; keys are searchable at once
        assert [e["id"] for e in q.find_entities(conn, "unifict")] == [1]
        assert q.find_entities(conn, "universidad ficticia") == []        # display name: not yet

        assert entities_job.migrate_extractions(conn) == {"tracked": 2, "marker_links_removed": 1}
        assert [tuple(r) for r in conn.execute(
            "select resolucion_id, extractor, mentions, payload_hash from entity_extractions order by 1")] == [
            (1, "rules-v1", 2, "h1"), (2, "rules-v1", 0, "h2")]
        assert conn.execute("select count(*) from entities where tipo = '_meta'").fetchone()[0] == 0
        assert entities_job.pending_ids(conn) == [3]           # only the one never processed
        assert entities_job.migrate_extractions(conn) == {"tracked": 0, "marker_links_removed": 0}

        assert db.refresh_derived(conn) == {"departamento_norm": 2, "tema_norm": 2, "nombre_norm": 2}
        assert [e["id"] for e in q.find_entities(conn, "universidad ficticia")] == [1]
        assert [e["id"] for e in q.find_entities(conn, "cooperativa inventada")] == [2]
        assert [t["resoluciones"] for t in q.topics(conn, departamento="asesoría ficticia")] == [2]
    finally:
        conn.close()
    again = db.connect(path)       # a second connect() changes nothing
    assert again.execute("select count(*) from entities_fts").fetchone()[0] == 2
    again.close()


def test_entity_lookup_uses_the_trigram_index_with_like_for_short_words(conn):
    add_resolucion(conn, 1)
    for tipo, valor, nombre in [
        ("organizacion", "UNIFICT", "Universidad Ficticia del Plata"),
        ("organizacion", "PANADERIA ÑANDU SA", "Panadería Ñandú S.A."),
        ("persona", "LI WU", "Li Wu"),
        ("persona", "ANA LI PERALTA", "Ana Li Peralta"),
        ("expediente", "2044-1111-98-000007", "2044-1111-98-000007"),
        ("_interno", "MARCA PERALTA", "marca peralta"),
    ]:
        eid = entities_job._entity_id(conn, tipo, valor, nombre)
        conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) values (1, ?, '', 't')", (eid,))
    conn.commit()
    assert conn.execute("select count(*) from entities where nombre_norm is null").fetchone()[0] == 0

    def names(text, **kw):
        return [e["nombre"] for e in q.find_entities(conn, text, **kw)]

    assert names("unifict") == ["Universidad Ficticia del Plata"]              # key
    assert names("ficticia PLATA") == ["Universidad Ficticia del Plata"]       # display name only
    assert names("ñandú") == names("NANDU pana") == ["Panadería Ñandú S.A."]   # accents, fragments
    assert names("li") == ["Li Wu", "Ana Li Peralta"]                          # < 3 chars: LIKE fallback
    assert names("li peralta") == ["Ana Li Peralta"]                           # short + indexed word
    assert names("wu li") == ["Li Wu"]
    assert names("2044-1111-98-000007") == ["2044-1111-98-000007"]             # '98' is a short token
    assert names("peralta") == ["Ana Li Peralta"]                              # '_' tipos never shown
    assert names("li", tipo="organizacion") == []
    assert names("%") == names("") == names("zzz") == []
    assert names('a" OR "b') == []                                             # nothing reaches MATCH raw

    condition, params = q._entity_condition("li peralta")
    assert "entities_fts match" in condition and "like" in condition and "reso_norm" not in condition
    assert params == ['"PERALTA"', "%LI%", "%LI%"]
    assert q._entity_condition(5) == ("e.id = ?", [5])

    # the index follows deletes and renames
    conn.execute("delete from entities where valor_norm = 'UNIFICT'")
    conn.execute("update entities set valor_norm = 'LI WUXIA', nombre_norm = 'LI WUXIA' where valor_norm = 'LI WU'")
    conn.commit()
    assert names("ficticia") == [] and names("wuxia") == ["Li Wu"]
    conn.execute("insert into entities_fts(entities_fts) values ('integrity-check')")    # raises if out of sync


# ------------------------------------------------------------------ 5. extraction tracking

def test_extractions_are_tracked_and_a_changed_document_is_reprocessed(conn):
    add_resolucion(conn, 1, "VISTO: la gestión de la funcionaria Sra. Brunilda Ayerza, CI 1.234.567;", payload_hash="h1")
    add_resolucion(conn, 2, "Texto sin nada reconocible.", numero=None, payload_hash="h2")
    first = entities_job.run_entities(conn)
    assert (first["resolutions"], first["without_mentions"], first["reprocessed"]) == (2, 1, 0)
    tracked = {r["resolucion_id"]: r for r in conn.execute("select * from entity_extractions")}
    assert tracked[1]["payload_hash"] == "h1" and tracked[1]["mentions"] >= 2 and tracked[1]["extracted_at"]
    assert tracked[2]["mentions"] == 0 and tracked[2]["extractor"] == "rules-v1"
    assert conn.execute("select count(*) from resolucion_entities where resolucion_id = 2").fetchone()[0] == 0
    assert entities_job.run_entities(conn)["resolutions"] == 0

    # the document changed (new payload_hash): its mentions are replaced, not added to
    conn.execute(
        "update resoluciones set payload_hash = 'h1b', "
        "texto = 'VISTO: la gestión del funcionario Sr. Celedonio Urrutia, CI 7.654.321;' where id = 1")
    conn.commit()
    assert entities_job.pending_ids(conn) == [1]
    again = entities_job.run_entities(conn)
    assert (again["resolutions"], again["reprocessed"]) == (1, 1)
    names = {r[0] for r in conn.execute(
        "select e.valor_norm from resolucion_entities re join entities e on e.id = re.entity_id "
        "where re.resolucion_id = 1 and e.tipo in ('persona', 'ci')")}
    assert names == {"CELEDONIO URRUTIA", "7654321"}
    assert entity_id(conn, "persona", "BRUNILDA AYERZA") is None       # orphan of the old version
    assert conn.execute("select payload_hash from entity_extractions where resolucion_id = 1").fetchone()[0] == "h1b"
    assert entities_job.pending_ids(conn) == []

    rebuilt = entities_job.run_entities(conn, rebuild=True)
    assert rebuilt["resolutions"] == 2
    assert conn.execute("select count(*) from entity_extractions").fetchone()[0] == 2
    stats = q.stats(conn)
    assert stats["tables"]["entity_extractions"] == 2 and "_meta" not in stats["entities_por_tipo"]


# ------------------------------------------------------------------ 4. aliases

def test_alias_helpers():
    assert aliases_job.is_short_form("BRUNILDA AYERZA", "BRUNILDA INES AYERZA SOSA")
    assert aliases_job.is_short_form("ANA DE LA PEÑA", "ANA MARIA DE LA PEÑA")
    assert not aliases_job.is_short_form("INES AYERZA", "BRUNILDA INES AYERZA")       # other first name
    assert not aliases_job.is_short_form("BRUNILDA SOSA AYERZA", "BRUNILDA INES AYERZA SOSA")   # order
    assert not aliases_job.is_short_form("BRUNILDA", "BRUNILDA AYERZA")               # one word is no name
    assert not aliases_job.is_short_form("BRUNILDA AYERZA", "BRUNILDA AYERZA")
    assert aliases_job.office_key("Directora General del Departamento de Cultura") == \
        aliases_job.office_key("DIRECTORA GENERAL DE CULTURA (I)") == "DIRECTORA GENERAL CULTURA"
    assert aliases_job.office_key("Secretaria General") != aliases_job.office_key("Prosecretaria General")
    assert aliases_job.office_key(None) == ""
    assert aliases_job.split_suffix("TRANSPORTES INVENTADOS SA") == ("TRANSPORTES INVENTADOS", "SA")
    assert aliases_job.split_suffix("TRANSPORTES INVENTADOS") == ("TRANSPORTES INVENTADOS", None)
    assert aliases_job.split_suffix("SA") == ("SA", None)


SIGN_LONG = "ULISES RAMIRO ZABALETA, INTENDENTE DE MONTEVIDEO; BRUNILDA INES AYERZA SOSA, SECRETARIA GENERAL"
SIGN_SHORT = "ULISES RAMIRO ZABALETA, INTENDENTE DE MONTEVIDEO; Dra. Brunilda Ayerza, Secretaria General"

ALIAS_DOCS = [
    # 1-2: one person, two spellings, same C.I.
    ("VISTO: la gestión de la funcionaria Sra. Casilda Noemí Etcheto Barrán, CI 1.111.111;", SIGN_LONG),
    ("VISTO: la licencia de la funcionaria Sra. Casilda Etcheto, CI 1.111.111;", SIGN_SHORT),
    # 3-4 (and 18): one name with two C.I.: a homonym, never merged, whoever shares those numbers
    ("VISTO: la gestión del funcionario Sr. Fermín Olazábal, CI 2.222.222;", SIGN_LONG),
    ("VISTO: la gestión del funcionario Sr. Fermín Olazábal, CI 3.333.333;", SIGN_SHORT),
    # 5-6: the same C.I. under names without a word in common: a wrong attribution, not merged
    ("VISTO: la gestión del funcionario Sr. Abundio Larrañaga, CI 4.444.444;", SIGN_LONG),
    ("VISTO: la gestión de la funcionaria Sra. Práxedes Irigoyen, CI 4.444.444;", SIGN_SHORT),
    # 7-8: a company and a trade name with one RUT
    ("VISTO: el pago a favor de la empresa Hormigones Quiméricos S.A., RUT 219999990013;", SIGN_LONG),
    ("VISTO: el pago a favor de la firma Quimera Hormigón Ltda., RUT 21 999999 0013;", SIGN_SHORT),
    # 9-10: with and without the legal suffix
    ("VISTO: la compra a la empresa Viveros Ilusorios S.R.L. de plantines;", SIGN_LONG),
    ("VISTO: la compra a la empresa Viveros Ilusorios de plantines;", SIGN_SHORT),
    # 11-13: 'Talleres Aparentes' could be the SA or the SRL: ambiguous, not merged
    ("VISTO: la compra a la empresa Talleres Aparentes S.A. de repuestos;", SIGN_LONG),
    ("VISTO: la compra a la empresa Talleres Aparentes S.R.L. de repuestos;", SIGN_LONG),
    ("VISTO: la compra a la empresa Talleres Aparentes de repuestos;", SIGN_LONG),
    # 14-15: same short/long name pattern as the secretary, but a different office: not merged
    ("VISTO: nada;", "Lic. Remigio Zubiría, Director General del Departamento de Cultura"),
    ("VISTO: nada;", "REMIGIO ANTONIO ZUBIRIA PAZ, DIRECTOR GENERAL DEL DEPARTAMENTO DE MOVILIDAD"),
    # 16: the short form of a signer mentioned in a body, not signing: no evidence, not merged
    ("VISTO: el informe del Sr. Ulises Zabaleta sobre la empresa Hormigones Quiméricos S.A.;",
     "Lic. Remigio Zubiría, Director General del Departamento de Cultura"),
    ("VISTO: la ampliación del contrato con la empresa Hormigones Quiméricos S.A.;", SIGN_SHORT),
    ("VISTO: la gestión del funcionario Sr. Fermín Teodoro Olazábal, CI 3.333.333;", SIGN_LONG),
]


@pytest.fixture
def alias_conn(conn):
    for n, (texto, firmante) in enumerate(ALIAS_DOCS, start=1):
        add_resolucion(conn, n, texto, firmante=firmante)
    for n in range(len(ALIAS_DOCS) + 1, len(ALIAS_DOCS) + 25):       # filler signed by the same two
        add_resolucion(conn, n, f"VISTO: el expediente de la jornada inventada {n};",
                       firmante=SIGN_LONG if n % 2 else SIGN_SHORT)
    entities_job.run_entities(conn)
    return conn


def test_aliases_job_links_only_on_evidence(alias_conn):
    conn = alias_conn
    m = aliases_job.run_aliases(conn)
    eid = lambda tipo, valor: entity_id(conn, tipo, valor)      # noqa: E731
    alias = {r["entity_id"]: r for r in conn.execute("select * from entity_aliases")}

    def linked(tipo, variant, canonical, method):
        row = alias.get(eid(tipo, variant))
        return row is not None and row["canonical_id"] == eid(tipo, canonical) and row["method"] == method

    assert linked("persona", "CASILDA ETCHETO", "CASILDA NOEMI ETCHETO BARRAN", "ci")
    assert linked("organizacion", "QUIMERA HORMIGON LTDA", "HORMIGONES QUIMERICOS SA", "rut")
    assert linked("persona", "BRUNILDA AYERZA", "BRUNILDA INES AYERZA SOSA", "firmante")
    assert linked("organizacion", "VIVEROS ILUSORIOS", "VIVEROS ILUSORIOS SRL", "sufijo")
    assert len(alias) == 4 and m["groups"] == 4 and m["aliases"] == 4
    assert m["groups_by_method"] == {"ci": 1, "rut": 1, "firmante": 1, "sufijo": 1}
    assert "1111111" in alias[eid("persona", "CASILDA ETCHETO")]["evidence"]
    assert "SECRETARIA GENERAL" in alias[eid("persona", "BRUNILDA AYERZA")]["evidence"]
    # the guards
    for tipo, valor in [("persona", "FERMIN OLAZABAL"), ("persona", "FERMIN TEODORO OLAZABAL"),
                        ("persona", "ABUNDIO LARRANAGA"), ("persona", "PRAXEDES IRIGOYEN"),
                        ("organizacion", "TALLERES APARENTES"), ("organizacion", "TALLERES APARENTES SA"),
                        ("persona", "REMIGIO ZUBIRIA"), ("persona", "REMIGIO ANTONIO ZUBIRIA PAZ"),
                        ("persona", "ULISES ZABALETA"), ("persona", "ULISES RAMIRO ZABALETA")]:
        assert eid(tipo, valor) is not None, valor
        assert eid(tipo, valor) not in alias, valor
        assert eid(tipo, valor) not in {r["canonical_id"] for r in alias.values()}, valor
    assert m["skipped"]["ci_homonimo"] == 1 and m["skipped"]["ci_sin_palabra_comun"] == 1
    assert m["skipped"]["sufijo_ambiguo"] == 1

    # idempotent; --rebuild gives the same table; a stale row is removed by a plain run
    before = sorted(tuple(r) for r in conn.execute("select * from entity_aliases"))
    again = aliases_job.run_aliases(conn)
    assert (again["written"], again["removed"]) == (0, 0)
    conn.execute("insert into entity_aliases (entity_id, canonical_id, method, evidence) values (?, ?, 'ci', 'viejo')",
                 (eid("persona", "ABUNDIO LARRANAGA"), eid("persona", "PRAXEDES IRIGOYEN")))
    conn.execute("update entity_aliases set evidence = 'otra' where method = 'sufijo'")
    conn.commit()
    fixed = aliases_job.run_aliases(conn)
    assert (fixed["written"], fixed["removed"]) == (1, 1)
    assert sorted(tuple(r) for r in conn.execute("select * from entity_aliases")) == before
    assert aliases_job.run_aliases(conn, rebuild=True)["written"] == 4
    assert sorted(tuple(r) for r in conn.execute("select * from entity_aliases")) == before
    assert cli.main(["aliases"]) == 0


def test_search_resolves_through_the_canonical_entity(alias_conn):
    conn = alias_conn
    aliases_job.run_aliases(conn)
    long_id = entity_id(conn, "persona", "BRUNILDA INES AYERZA SOSA")
    short_id = entity_id(conn, "persona", "BRUNILDA AYERZA")
    total = len(ALIAS_DOCS) - 3 + 24          # everything but the three signed by someone else

    # either form finds one entity, the canonical one, with the resolutions of both
    for text in ("brunilda ayerza", "ayerza sosa", "Brunilda Inés"):
        found = q.find_entities(conn, text)
        assert [(e["id"], e["resoluciones"]) for e in found] == [(long_id, total)], text
        assert [(v["id"], v["metodo"]) for v in found[0]["variantes"]] == [(short_id, "firmante")]
    for any_id in (long_id, short_id):
        assert q.get_entity(conn, any_id)["id"] == long_id
        assert q.get_entity(conn, any_id)["resoluciones"] == total
        assert len(q.entity_resolutions(conn, any_id, limit=500)) == total
        assert q.entity_group(conn, any_id) == [long_id, short_id]
    assert q.get_entity(conn, 10**9) is None

    # companies: the form without suffix and the trade name lead to the same resolutions
    viveros = q.find_entities(conn, "viveros ilusorios")
    assert len(viveros) == 1 and viveros[0]["valor_norm"] == "VIVEROS ILUSORIOS SRL" and viveros[0]["resoluciones"] == 2
    assert {r["id"] for r in q.entity_resolutions(conn, entity_id(conn, "organizacion", "QUIMERA HORMIGON LTDA"))} == {7, 8, 16, 17}
    assert len(q.find_entities(conn, "talleres aparentes")) == 3          # not merged: three rows

    # the entity filter of search / count follows the group too
    where, params = q._filters(conn, None, None, "quimera hormigón", None, None)
    assert {r[0] for r in conn.execute(f"select r.id from resoluciones r where {where}", params)} == {7, 8, 16, 17}
    assert call_tool("count_resoluciones", {"entity": "casilda etcheto"})["total"] == 2
    assert call_tool("count_resoluciones", {"entity": "casilda noemí"})["total"] == 2
    by_name = call_tool("entity_resolutions", {"name": "Brunilda Ayerza"})      # exact on a variant name
    assert by_name["entity"]["id"] == long_id and by_name["total"] == total
    assert call_tool("find_entities", {"text": "ayerza"})["count"] == 1


def test_related_entities_rank_by_lift_not_by_raw_counts(alias_conn):
    conn = alias_conn
    aliases_job.run_aliases(conn)
    company = entity_id(conn, "organizacion", "HORMIGONES QUIMERICOS SA")      # resolutions 7, 8, 16, 17
    eid = entities_job._entity_id(conn, "_interno", "MARCA", "marca")
    extra = entities_job._entity_id(conn, "norma", "DECRETO 77777", "Decreto 77.777")
    for rid in (7, 8, 16):
        conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) values (?, ?, '', 't')", (rid, eid))
    for rid in (7, 8):
        conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) values (?, ?, 'cita', 't')", (rid, extra))
    conn.commit()

    related = q.related_entities(conn, company)
    by_name = {e["valor_norm"]: e for e in related}
    # the decree comes first; the two signers, who share 3 of the 4 resolutions but sign nearly
    # everything, are not "related" to this company. Its own RUT is the company itself (one actor):
    # it is part of the group, not a related entity
    assert related[0]["valor_norm"] == "DECRETO 77777"
    assert by_name["DECRETO 77777"]["compartidas"] == 2 and by_name["DECRETO 77777"]["lift"] > 10
    assert "219999990013" not in by_name
    assert entity_id(conn, "rut", "219999990013") in q.entity_group(conn, company)
    assert q.get_entity(conn, company)["rut"] == "219999990013"
    assert "ULISES RAMIRO ZABALETA" not in by_name and "BRUNILDA INES AYERZA SOSA" not in by_name
    assert "BRUNILDA AYERZA" not in by_name
    assert all(e["lift"] > 1 and e["score"] > 0 for e in related)
    assert [e["score"] for e in related] == sorted((e["score"] for e in related), reverse=True)
    assert all(not e["tipo"].startswith("_") and e["tipo"] != "monto" for e in related)
    # minimum support: 'ULISES ZABALETA' shares a single resolution of the four
    assert "ULISES ZABALETA" not in by_name
    assert "ULISES ZABALETA" in {e["valor_norm"] for e in q.related_entities(conn, company, min_support=1)}
    # asking through the alias gives the same answer; the tool does no filtering of its own
    alias_id = entity_id(conn, "organizacion", "QUIMERA HORMIGON LTDA")
    assert q.related_entities(conn, alias_id) == related
    tool = call_tool("related_entities", {"entity_id": alias_id})
    assert [e["id"] for e in tool["related"]] == [e["id"] for e in related] and tool["entity"]["id"] == company
    # a signer is related to the other signer of the same pages... only when it beats chance
    signer = q.related_entities(conn, entity_id(conn, "persona", "BRUNILDA AYERZA"))
    assert all(e["lift"] > 1 for e in signer)
