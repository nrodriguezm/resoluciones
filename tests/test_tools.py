"""Query tools. All names, numbers and documents are invented; no model, no network."""
import argparse
import hashlib
import json
import sqlite3

import numpy as np
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import embed as embed_job
from pipeline.jobs import sql as sql_job
from pipeline.search import query as q
from pipeline.tools import TOOLS, call_tool, core, tool_specs
from pipeline.transforms import embedder as embedder_mod

SYNONYMS = {"EDIFICIO": "TORRE", "TORRES": "TORRE", "EDIFICIOS": "TORRE", "ALTURAS": "ALTURA"}


class FakeEmbedder:
    """Deterministic bag-of-words hashing into EMBEDDING_DIM dims."""

    def embed(self, texts, batch_size=64):
        out = np.zeros((len(texts), settings.EMBEDDING_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in q._WORD.findall(q.norm(text)):
                word = SYNONYMS.get(word, word)
                if len(word) < 4:
                    continue
                slot = int(hashlib.md5(word.encode()).hexdigest(), 16) % settings.EMBEDDING_DIM
                out[i, slot] += 1.0
        return embedder_mod.normalize(out)


LONG_BODY = "VISTO: el expediente ficticio de prueba; " + "considerando inventado número uno. " * 400

DOCS = [
    # numero, departamento, tema, fecha, resumen, texto
    ("201/41", "DESARROLLO URBANO", "EXCEPCIONES", "2041-03-02",
     "Se autoriza con carácter de excepción superar la altura máxima en el padrón 990001.",
     "VISTO: la gestión de Edificadora Imaginaria SA para construir una torre en el padrón 990001;\n"
     "RESUELVE:\n1º.- Autorizar con carácter de excepción superar la altura máxima vigente.-"),
    ("202/41", "DESARROLLO URBANO", "EXCEPCIONES", "2042-05-11",
     "Se autoriza la excepción de altura para el edificio del padrón 990002.",
     "VISTO: la solicitud de Edificadora Imaginaria SA respecto del edificio del padrón 990002;\n"
     "RESUELVE:\n1º.- Autorizar la excepción de altura solicitada, Decreto 88.888.-"),
    ("203/41", "DESARROLLO URBANO", "REGULARIZACIONES", "2042-06-01",
     "Se regulariza la construcción del padrón 990003.",
     "VISTO: la solicitud de regularización del padrón 990003;\n"
     "RESUELVE:\n1º.- Regularizar las obras sin permiso.-"),
    ("204/41", "RECURSOS FINANCIEROS", "LICITACIONES", "2042-07-15",
     "Se adjudica la licitación pública 77/2042 a Servicios Fingidos SRL.",
     "VISTO: la licitación pública 77/2042 para la limpieza de locales;\n"
     "RESUELVE:\n1º.- Adjudicar a la empresa Servicios Fingidos SRL por la suma de $ 1.000.-"),
    ("205/41", "GESTIÓN HUMANA", "LICENCIAS", "2043-01-20",
     "Se autoriza licencia a la funcionaria Perengana Inexistente.",
     "VISTO: la solicitud de la funcionaria Perengana Inexistente;\nRESUELVE:\n1º.- Autorizar.-"),
    ("206/41", "GESTION HUMANA", "LICENCIAS", "2043-02-01", "Expediente largo de prueba.", LONG_BODY),
]
N_FILLER = 30


@pytest.fixture
def fake():
    return FakeEmbedder()


@pytest.fixture
def dbfile(tmp_path, monkeypatch, fake):
    path = tmp_path / "t.db"
    monkeypatch.setattr(settings, "DB_PATH", path)
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: fake)
    core._schema_cache.clear()
    c = db.connect()
    rows = list(DOCS)
    for i in range(N_FILLER):
        rows.append((f"{900 + i}/41", "SECRETARIA GENERAL", "VARIOS", "2041-01-15",
                     f"Se declara de interés la jornada ficticia {i}.",
                     f"VISTO: la nota sobre la jornada ficticia número {i} de bordado;\nRESUELVE:\n1º.- Declarar.-"))
    for n, (numero, depto, tema, fecha, resumen, texto) in enumerate(rows, start=1):
        unid = f"{n:032x}"
        c.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"http://example.invalid/{n}"))
        c.execute(
            "insert into resoluciones (id, unid, numero, expediente, departamento, tema, fecha, resumen, texto, source_url) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (n, unid, numero, f"2041-0000-98-{n:06d}", depto, tema, fecha, resumen, texto, f"http://example.invalid/{n}"),
        )
    c.executemany(
        "insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)",
        [
            (1, "organizacion", "EDIFICADORA IMAGINARIA SA", "Edificadora Imaginaria SA"),
            (2, "organizacion", "SERVICIOS FINGIDOS SRL", "Servicios Fingidos SRL"),
            (3, "persona", "PERENGANA INEXISTENTE", "Perengana Inexistente"),
            (4, "padron", "990001", "990001"),
            (5, "norma", "DECRETO 88888", "Decreto 88.888"),
            (6, "resolucion", "201/41", "201/41"),
            (7, "_meta", "SIN ENTIDADES", "sin entidades"),
            (8, "organizacion", "EDIFICADORA IMAGINARIA DEL ESTE SA", "Edificadora Imaginaria del Este SA"),
        ],
    )
    c.executemany(
        "insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
        "values (?, ?, ?, 'contexto inventado', 'test')",
        [
            (1, 1, ""), (1, 4, "cita"), (1, 6, "propio"),
            (2, 1, ""), (2, 5, "cita"), (2, 6, "cita"),
            (4, 2, "proveedor"),
            (5, 3, "funcionario"),
            (3, 7, "_sin_entidades"),
            (3, 8, ""),
        ],
    )
    c.commit()
    db.refresh_derived(c)      # rows written by hand: fill the stored canonical columns
    embed_job.run(c, embedder=fake)
    c.close()
    return path


def ok(result):
    assert "error" not in result, result
    json.dumps(result)   # every result must be JSON-serializable
    return result


def err(result, type_):
    assert result.get("error", {}).get("type") == type_, result
    assert result["error"]["message"]
    json.dumps(result)
    return result["error"]


def count_rows(path):
    c = sqlite3.connect(path)
    try:
        return c.execute("select count(*) from resoluciones").fetchone()[0]
    finally:
        c.close()


# ------------------------------------------------------------------ sql_query: read-only

def test_sql_select_and_params(dbfile):
    r = ok(call_tool("sql_query", {
        "sql": "select departamento, count(*) as n from resoluciones where fecha >= ? group by 1 order by n desc",
        "params": ["2042-01-01"],
    }))
    assert r["columns"] == ["departamento", "n"]
    assert ["DESARROLLO URBANO", 2] in r["rows"]
    assert r["truncated"] is False and r["cells_truncated"] is False
    r = ok(call_tool("sql_query", {"sql": "select count(*) from resoluciones where tema = :t", "params": {"t": "LICENCIAS"}}))
    assert r["rows"] == [[2]]


@pytest.mark.parametrize("statement", [
    "insert into resoluciones (unid, texto) values ('x', 'y')",
    "update resoluciones set texto = 'x'",
    "delete from resoluciones",
    "delete from resoluciones returning id",
    "replace into entities (tipo, valor_norm, nombre) values ('a', 'b', 'c')",
    "drop table resoluciones",
    "create table hack (x)",
    "create temp table hack as select * from resoluciones",
    "create index hack on resoluciones(texto)",
    "alter table resoluciones add column hack text",
    "attach database '/tmp/reso-hack.db' as other",
    "attach database ':memory:' as mem",
    "vacuum",
    "vacuum into '/tmp/reso-hack-copy.db'",
    "pragma journal_mode = delete",
    "pragma query_only = off",
    "pragma writable_schema = on",
    "pragma user_version = 7",
    "pragma page_size = 1024",
    "begin",
    "begin immediate",
    "commit",
    "savepoint hack",
    "reindex",
    "analyze",
    "insert into resoluciones_fts(resoluciones_fts) values ('delete-all')",
    "insert into resoluciones_fts(resoluciones_fts) values ('rebuild')",
    "delete from chunks_vec",
    "select load_extension('/tmp/hack.so')",
    "with x as (select 1) delete from resoluciones",
    "with x as (select 1) insert into entities (tipo, valor_norm, nombre) select 'a', 'b', 'c' from x",
    "/* select */ delete from resoluciones -- select",
])
def test_sql_rejects_writes(dbfile, statement, tmp_path):
    before = count_rows(dbfile)
    files_before = sorted(p.name for p in tmp_path.iterdir())
    result = call_tool("sql_query", {"sql": statement})
    assert result.get("error", {}).get("type") == "not_allowed", result
    assert count_rows(dbfile) == before
    assert sorted(p.name for p in tmp_path.iterdir()) == files_before
    # and the write guard did not leave the database changed for normal writers
    c = db.connect()
    assert c.execute("pragma journal_mode").fetchone()[0] == "wal"
    assert c.execute("pragma user_version").fetchone()[0] == 0
    assert c.execute("select count(*) from resoluciones_fts where resoluciones_fts match 'torre'").fetchone()[0] >= 1
    c.close()


@pytest.mark.parametrize("statement", [
    "select 1; select 2",
    "select 1; delete from resoluciones",
    "select 1; drop table resoluciones; --",
])
def test_sql_rejects_multiple_statements(dbfile, statement):
    before = count_rows(dbfile)
    err(call_tool("sql_query", {"sql": statement}), "multiple_statements")
    assert count_rows(dbfile) == before


def test_sql_database_file_is_opened_read_only(dbfile):
    """Even without the authorizer the connection cannot write: mode=ro on the file."""
    conn = core.connect_ro()
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("delete from resoluciones")
    conn.close()


def test_sql_query_only_survives_without_authorizer(dbfile):
    conn = core.connect_ro()
    core._harden(conn)
    conn.set_authorizer(None)
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("create temp table hack (x)")
    conn.close()


def test_sql_error_is_structured(dbfile):
    e = err(call_tool("sql_query", {"sql": "select nope from resoluciones"}), "sqlite_error")
    assert "no such column" in e["message"] and "resoluciones has no column nope" in e["hint"] and "resumen" in e["hint"]
    e = err(call_tool("sql_query", {"sql": "selec 1"}), "sqlite_error")
    assert "syntax error" in e["message"]
    e = err(call_tool("sql_query", {
        "sql": "select count(*) from resoluciones_fts where resoluciones_fts match ?", "params": ['"sin cerrar'],
    }), "sqlite_error")
    assert "FTS5" in e["hint"]
    err(call_tool("sql_query", {"sql": "select ?"}), "sqlite_error")       # missing binding
    e = err(call_tool("sql_query", {"sql": "select x from nope"}), "sqlite_error")
    assert "no such table" in e["message"] and "describe_schema" in e["hint"]


def hint(sql):
    return err(call_tool("sql_query", {"sql": sql}), "sqlite_error")


def test_sql_error_hints_for_full_text_mistakes(dbfile):
    """The three MATCH mistakes a small model makes: each hint carries the rule and a query that works."""
    fixes = []
    # an alias, or the content table, as the left operand
    for sql in ("select count(*) from resoluciones_fts f where f match 'altura'",
                "select count(*) from resoluciones r where r match 'altura'",
                "select count(*) from resoluciones where resoluciones match 'altura'"):
        e = hint(sql)
        assert "no such column" in e["message"] and "never an alias" in e["hint"], sql
        fixes.append(e["hint"].split(": ", 1)[1])
    # MATCH outside the WHERE of a query over the FTS table
    for sql in ("select sum(case when resoluciones_fts match 'altura' then 1 else 0 end) from resoluciones_fts",
                "select count(*) from resoluciones r where r.texto match 'altura'"):
        e = hint(sql)
        assert "unable to use function MATCH" in e["message"] and "one subquery per condition" in e["hint"], sql
        fixes.append(e["hint"].split("condition: ", 1)[1])
    # a column both tables have
    e = hint("select resumen from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid "
             "where resoluciones_fts match 'altura'")
    assert "ambiguous column name" in e["message"] and "r.resumen" in e["hint"]
    fixes.append(e["hint"].split("): ", 1)[1])
    for sql in fixes:                                   # the example in every hint runs
        ok(call_tool("sql_query", {"sql": sql}))
    # the same examples are in the notes of describe_schema
    notes = " ".join(ok(call_tool("describe_schema", {}))["notes"])
    for needle in ("MATCH rule 1", "MATCH rule 2", "MATCH rule 3", "r.id in (select rowid from resoluciones_fts",
                   "r.resumen", "never on numero"):
        assert needle in notes, needle


def test_sql_error_hints_for_fts_operators_and_punctuation(dbfile):
    """Each hint is keyed on the message SQLite gives for that mistake and names the fix."""
    match = "select count(*) from resoluciones_fts where resoluciones_fts match "
    for expr in ("altura AND NOT torre", "altura OR NOT torre", "NOT torre"):
        e = hint(f"{match}'{expr}'")
        assert e["message"] == 'fts5: syntax error near "NOT"', expr
        assert "`a NOT b`" in e["hint"] and "never `a AND NOT b`" in e["hint"]
    ok(call_tool("sql_query", {"sql": f"{match}'altura NOT torre'"}))
    # an unquoted term with punctuation: the hint quotes the very term
    for expr, term in (("D.2808", "D.2808"), ("decreto 88.888", "88.888"), ("201/41", "201/41")):
        e = hint(f"{match}'{expr}'")
        assert "fts5: syntax error near" in e["message"] and f'Quote it: "{term}"' in e["hint"], expr
        assert ok(call_tool("sql_query", {"sql": f"""{match}'"{term}"'"""}))["row_count"] == 1
    e = err(call_tool("sql_query", {"sql": match + "?", "params": ["D.2808"]}), "sqlite_error")       # as a parameter
    assert 'Quote it: "D.2808"' in e["hint"]
    e = err(call_tool("sql_query", {"sql": match + ":q", "params": {"q": "padron 88.888"}}), "sqlite_error")
    assert 'Quote it: "88.888"' in e["hint"]
    # a dot elsewhere in the statement (r.id) is not taken for the term
    e = hint("select r.numero from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid "
             "where resoluciones_fts match 'D.2808'")
    assert 'Quote it: "D.2808"' in e["hint"]
    # a hyphenated number is read as column filters: SQLite says 'no such column'
    e = hint(f"{match}'2041-0000-98-000001'")
    assert "no such column" in e["message"] and 'Quote it: "2041-0000-98-000001"' in e["hint"]
    e = hint(f"{match}'altura AND'")
    assert "ends too early" in e["hint"]
    # count_resoluciones with a raw expression gets the same hints
    e = err(call_tool("count_resoluciones", {"query": "altura AND NOT torre", "match": "raw"}), "sqlite_error")
    assert "never `a AND NOT b`" in e["hint"]
    e = err(call_tool("count_resoluciones", {"query": "D.2808", "match": "raw"}), "sqlite_error")
    assert 'Quote it: "D.2808"' in e["hint"]


def test_ambiguous_column_hint_names_the_relations_of_the_query(dbfile):
    e = hint("select resolucion_id from v_actos a join v_multas m on m.resolucion_id = a.resolucion_id")
    assert e["message"] == "ambiguous column name: resolucion_id"
    assert "resolucion_id exists in v_actos, v_multas" in e["hint"] and "v_actos.resolucion_id" in e["hint"]
    assert "resoluciones_fts" not in e["hint"]
    e = hint("select fecha from v_actos a join resoluciones r on r.id = a.resolucion_id join entities e on e.id = 1")
    assert "fecha exists in v_actos, resoluciones," in e["hint"] and "entities" not in e["hint"]
    e = hint("select numero from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid "
             "where resoluciones_fts match 'altura'")
    assert "numero exists in resoluciones, resoluciones_fts" in e["hint"] and "r.numero" in e["hint"]
    # relations the hint cannot see (a CTE): still the rule
    e = hint("with x as (select 1 as k), y as (select 1 as k) select k from x join y")
    assert "table name or alias in front" in e["hint"]


def test_sql_argument_aliases_through_call_tool(dbfile):
    """Models send `sql_query` or `query` for `sql`; the published schema keeps documenting `sql` only."""
    for name in ("sql_query", "query"):
        r = ok(call_tool("sql_query", {name: "select count(*) from resoluciones where fecha >= ?", "params": ["2042-01-01"]}))
        assert r["rows"] == [[5]], name
    r = ok(call_tool("sql_query", {"sql": "select 1", "query": "select 2", "sql_query": "select 3"}))     # sql wins
    assert r["rows"] == [[1]]
    assert ok(call_tool("sql_query", {"sql": None, "query": "select 2"}))["rows"] == [[2]]
    e = err(call_tool("sql_query", {"q": "select 1"}), "invalid_arguments")
    assert "unknown argument" in e["message"] and e["hint"] == "allowed: sql, params, max_rows"
    err(call_tool("sql_query", {"query": ["select 1"]}), "invalid_arguments")                     # still type-checked
    err(call_tool("sql_query", {"params": []}), "invalid_arguments")                   # still required
    assert set(core.TOOLS_BY_NAME["sql_query"].parameters["properties"]) == {"sql", "params", "max_rows"}
    # the alias is only for sql_query: `query` keeps its own meaning elsewhere, `sql` is unknown there
    assert ok(call_tool("count_resoluciones", {"query": "altura"}))["total"] == 2
    err(call_tool("count_resoluciones", {"sql_query": "altura"}), "invalid_arguments")
    text, is_error = __import__("pipeline.tools.mcp_server", fromlist=["x"]).render_result(
        "sql_query", {"query": "select 7 as n"})
    assert not is_error and json.loads(text)["rows"] == [[7]]


def _add_actos(path):
    c = db.connect(path)
    c.executemany(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, subtipo, etapa, resultado, caso_clave, "
        "confianza, reglas, extractor) values (?, 'INTENDENTE', ?, ?, 'directa', ?, ?, 'alta', 't', 't')",
        [(1, "multa", "ruidos_molestos", "sanciona", "RES:1"), (2, "multa", "ruidos_molestos", "sanciona", "RES:2"),
         (3, "multa", "falta_permiso", "sanciona", "RES:3"), (4, "adjudicacion", "compra_directa", "autoriza", "RES:4"),
         (5, "recurso", None, "no_hace_lugar", "RES:5")])
    c.execute("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, categoria, banda_velocidad, "
              "raw_line, regimen) values (6, 1, 'ZZZ9999', 'zzz 9999', 'exceso_velocidad', 'hasta_20', 'x', 'transito')")
    c.commit()
    c.close()
    core._schema_cache.clear()


def test_describe_schema_lists_the_code_values(dbfile, monkeypatch):
    _add_actos(dbfile)
    r = ok(call_tool("describe_schema", {}))
    codes = r["code_values"]
    assert "literal" in codes["about"] and "reso_norm" in codes["about"]
    assert codes["tipo_acto"]["values"] == ["multa", "adjudicacion", "recurso"]          # most frequent first
    assert codes["resultado"]["values"] == ["sanciona", "autoriza", "no_hace_lugar"]
    assert codes["etapa"]["values"] == ["directa"] and "etapa_alcanzada" in codes["etapa"]["in"]
    assert codes["subtipo"]["by_tipo_acto"] == {
        "adjudicacion": ["compra_directa"], "multa": ["ruidos_molestos", "falta_permiso"]}
    assert "v_multas.motivo" in codes["subtipo"]["in"] and "v_adjudicaciones.procedimiento" in codes["subtipo"]["in"]
    assert codes["categoria"]["values"] == ["exceso_velocidad"] and codes["banda_velocidad"]["values"] == ["hasta_20"]
    assert codes["regimen"]["values"] == ["transito"]
    assert codes["decision"]["values"] == ["rechazado", "acogido", "acogido_parcial", "otro"]
    assert "moneda" not in codes and "regimen_altura" not in codes                       # nothing stored: not listed
    # the list is capped per column
    monkeypatch.setattr(core, "CODE_VALUES_MAX", 2)
    core._schema_cache.clear()
    capped = ok(call_tool("describe_schema", {}))["code_values"]
    assert capped["tipo_acto"]["values"] == ["multa", "adjudicacion", "... and 1 more"]
    # as the MCP server sends it: under the 40,000 characters that leave room below the host's cut
    from pipeline.tools import mcp_server
    assert len(mcp_server.render_result("describe_schema", {})[0]) < 40_000


def test_empty_result_on_a_code_column_compared_as_text_says_so(dbfile):
    """`reso_norm(motivo) = 'RUIDOS MOLESTOS'` matches nothing: the stored value is 'ruidos_molestos'."""
    _add_actos(dbfile)
    for where in ("reso_norm(motivo) = 'RUIDOS MOLESTOS'", "upper(m.motivo) = 'RUIDOS MOLESTOS'",
                  "motivo = 'Ruidos molestos'", "motivo in ('ruidos molestos')", "m.motivo like '%Ruidos Molestos%'"):
        r = ok(call_tool("sql_query", {"sql": f"select numero from v_multas m where {where}"}))
        assert r["row_count"] == 0 and "motivo is a code column" in r["note"] and "code_values" in r["note"], where
    r = ok(call_tool("sql_query", {"sql": "select numero from v_multas where motivo = 'ruidos_molestos'"}))
    assert r["row_count"] == 2 and "note" not in r
    # an empty result for any other reason carries no note
    for sql in ("select numero from v_multas where motivo = 'publicidad'",
                "select numero from v_multas where motivo like 'ruidos%' and fecha > '2099-01-01'",
                "select numero from resoluciones where reso_norm(resumen) like '%NADA DE NADA%'",
                "select numero from v_actos where tipo_acto = 'multa' and reso_norm(resumen) like '%NADA DE NADA%'"):
        r = ok(call_tool("sql_query", {"sql": sql}))
        assert r["row_count"] == 0 and "note" not in r, sql


def test_sql_error_hint_lists_the_real_columns(dbfile):
    e = hint("select levels from v_excepciones_urbanisticas")
    assert "v_excepciones_urbanisticas has no column levels" in e["hint"] and "niveles" in e["hint"]
    e = hint("select fecha from v_excepciones_urbanisticas")
    assert "closest: fecha_inicio, fecha_fin" in e["hint"]
    e = hint("select a.fecha, a.numero from actos a where a.tipo_acto = 'multa'")       # alias-qualified
    assert "actos has no column fecha" in e["hint"] and "v_actos" in e["hint"] and "resolucion_id" in e["hint"]
    e = hint("select nope from resoluciones r join v_multas m on m.resolucion_id = r.id")
    assert "resoluciones has no column nope" in e["hint"] and "v_multas has no column nope" in e["hint"]
    assert "monto_ur" in e["hint"] and "departamento_norm" in e["hint"]
    assert len(e["hint"]) < 2500


@pytest.mark.parametrize("sql", [
    # the guesses that failed in the graded replay; they must run now
    "select tema_norm, count(*) from v_actos group by 1",
    "select resolucion_id, source_url from v_multas",
    "select resolucion_id, source_url from v_recursos",
    "select numero_ultimo, numeros, source_url from v_exoneraciones",
    "select fecha_inicio, fecha_fin, niveles, notes, source_url from v_excepciones_urbanisticas",
    "select expediente, caso_clave, source_url from v_acceso_informacion",
    "select a.tipo_acto, r.numero, r.fecha from actos a join resoluciones r on r.id = a.resolucion_id",
    "select m.numero, r.source_url from v_multas m join resoluciones r on r.id = m.resolucion_id",
])
def test_columns_a_model_guesses_exist(dbfile, sql):
    ok(call_tool("sql_query", {"sql": sql}))
    err(call_tool("sql_query", {"sql": "   "}), "invalid_arguments")
    err(call_tool("sql_query", {}), "invalid_arguments")
    err(call_tool("sql_query", {"sql": "select 1", "timeout_s": 999}), "invalid_arguments")
    err(call_tool("sql_query", {"sql": "select 1", "db_path": "/etc/passwd"}), "invalid_arguments")


def test_sql_timeout_on_runaway_query(dbfile):
    runaway = "with recursive c(x) as (select 1 union all select x + 1 from c) select count(*) from c"
    with pytest.raises(core.ToolError) as info:
        core.sql_query(runaway, timeout_s=0.3)
    assert info.value.type == "timeout"
    # the same query through the registry cannot raise the limit
    assert "timeout_s" not in core.TOOLS_BY_NAME["sql_query"].parameters["properties"]


def test_sql_row_cap_and_truncated_flag(dbfile):
    r = ok(call_tool("sql_query", {"sql": "select id from resoluciones order by id", "max_rows": 5}))
    assert r["row_count"] == 5 and r["truncated"] is True and "note" in r
    r = ok(call_tool("sql_query", {"sql": "select id from resoluciones order by id limit 5", "max_rows": 5}))
    assert r["row_count"] == 5 and r["truncated"] is False
    r = ok(call_tool("sql_query", {"sql": "select id from resoluciones"}))
    assert r["row_count"] == len(DOCS) + N_FILLER and r["truncated"] is False
    # an endless generator is cut by the row cap, not by the clock
    r = ok(call_tool("sql_query", {
        "sql": "with recursive c(x) as (select 1 union all select x + 1 from c) select x from c", "max_rows": 10,
    }))
    assert r["row_count"] == 10 and r["truncated"] is True


def test_sql_cell_cap(dbfile):
    r = ok(call_tool("sql_query", {"sql": "select texto, length(texto) from resoluciones where numero = '206/41'"}))
    cell, length = r["rows"][0]
    assert r["cells_truncated"] is True
    assert length > core.SQL_MAX_CELL_CHARS and len(cell) < core.SQL_MAX_CELL_CHARS + 40
    assert f"+{length - core.SQL_MAX_CELL_CHARS} chars" in cell
    r = ok(call_tool("sql_query", {"sql": "select embedding from chunks_vec limit 1"}))
    assert r["rows"][0][0].startswith("<blob ") and r["cells_truncated"] is True
    e = err(call_tool("sql_query", {
        "sql": "with recursive c(x) as (select 'x' union all select x || x from c) select max(length(x)) from c"}), "sqlite_error")
    assert "too big" in e["message"]


def test_sql_can_use_fts_vectors_pragmas_and_norm(dbfile, fake):
    r = ok(call_tool("sql_query", {
        "sql": "select r.numero, snippet(resoluciones_fts, 3, '[', ']', '…', 8) from resoluciones_fts "
               "join resoluciones r on r.id = resoluciones_fts.rowid "
               "where resoluciones_fts match ? order by bm25(resoluciones_fts)",
        "params": ["excepcion AND altura"],
    }))
    assert {row[0] for row in r["rows"]} == {"201/41", "202/41"}
    vec = json.dumps(fake.embed(["excepción de altura para una torre"])[0].tolist())
    r = ok(call_tool("sql_query", {
        "sql": "select c.resolucion_id, distance from chunks_vec v join chunks c on c.id = v.rowid "
               "where v.embedding match ? and k = 3 order by distance",
        "params": [vec],
    }))
    assert r["rows"][0][0] in (1, 2)
    r = ok(call_tool("sql_query", {"sql": "pragma table_info(resoluciones)"}))
    assert "texto" in [row[1] for row in r["rows"]]
    r = ok(call_tool("sql_query", {"sql": "explain query plan select * from resoluciones where fecha > '2042'"}))
    assert r["row_count"] >= 1
    r = ok(call_tool("sql_query", {
        "sql": "select count(*) from resoluciones where reso_norm(departamento) = 'GESTION HUMANA'"}))
    assert r["rows"] == [[2]]


def test_missing_database_is_a_structured_error(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "nope.db")
    err(call_tool("sql_query", {"sql": "select 1"}), "no_database")
    err(call_tool("list_topics", {}), "no_database")
    assert not (tmp_path / "nope.db").exists()


# ------------------------------------------------------------------ other tools

def test_describe_schema(dbfile):
    r = ok(call_tool("describe_schema", {}))
    assert r["resoluciones"] == {"count": len(DOCS) + N_FILLER, "fecha_min": "2041-01-15", "fecha_max": "2043-02-01"}
    assert {"resoluciones", "resoluciones_fts", "entities", "resolucion_entities", "chunks", "chunks_vec"} <= set(r["tables"])
    assert not any(name.startswith(("resoluciones_fts_", "chunks_vec_")) for name in r["tables"])
    assert r["tables"]["resoluciones"]["rows"] == len(DOCS) + N_FILLER
    assert any(col.startswith("texto") for col in r["tables"]["resoluciones"]["columns"])
    assert {"value": "DESARROLLO URBANO", "count": 3} in r["departamentos"]
    assert {"value": "2042", "count": 3} in r["by_year"]
    tipos = {row["value"] for row in r["entity_tipos"]}
    assert "organizacion" in tipos and "_meta" not in tipos
    roles = {row["value"] for row in r["entity_roles"]}
    assert "propio" in roles and "_sin_entidades" not in roles
    assert r["semantic_index"]["resoluciones_embedded"] == len(DOCS) + N_FILLER
    notes = " ".join(r["notes"])
    for needle in ("MATCH", "remove_diacritics", "propio", "'_'", "valor_norm"):
        assert needle in notes
    # every view is listed with its columns, and the whole result fits the host's 60,000-character cut
    in_db = {row[0] for row in core.connect_ro().execute("select name from sqlite_master where type = 'view'")}
    assert set(r["views"]) == in_db and {"v_actos", "v_multas", "v_casos", "v_multas_por_matricula"} <= in_db
    assert set(core._VIEW_NOTES) <= in_db
    for name in ("v_actos", "v_multas", "v_recursos", "v_adjudicaciones"):
        assert {"resolucion_id", "numero", "fecha", "source_url", "tema_norm"} <= set(r["views"][name]["columns"].split(", "))
    assert "resolucion_id_ultimo" in r["views"]["v_exoneraciones"]["columns"]
    assert "v_actos" in r["tables"]["actos"]["about"] and "NO numero" in r["tables"]["actos"]["about"]
    assert len(json.dumps(r, ensure_ascii=False)) < 40_000
    assert ok(call_tool("describe_schema", {"top_n": 1}))["departamentos"] == [{"value": "SECRETARIA GENERAL", "count": N_FILLER}]


def test_search_modes_and_filters(dbfile):
    r = ok(call_tool("search_resoluciones", {"query": "excepción de altura", "mode": "keyword", "limit": 5}))
    assert {x["numero"] for x in r["results"][:2]} == {"201/41", "202/41"}
    assert r["results"][0]["source_url"].startswith("http://example.invalid/")
    # the fake model maps edificio/torre to one concept: semantic finds what keywords miss
    r = ok(call_tool("search_resoluciones", {"query": "torres", "mode": "semantic", "limit": 2}))
    assert {x["numero"] for x in r["results"]} == {"201/41", "202/41"}
    r = ok(call_tool("search_resoluciones", {"query": "excepción altura", "departamento": "desarrollo urbano",
                                             "date_from": "2042-01-01"}))
    assert r["mode"] == "hybrid" and r["results"][0]["numero"] == "202/41"
    assert r["filters"]["departamento"] == ["DESARROLLO URBANO"]
    r = ok(call_tool("search_resoluciones", {"query": "licitación", "entity": "servicios fingidos"}))
    assert [x["numero"] for x in r["results"]] == ["204/41"]
    r = ok(call_tool("search_resoluciones", {"tema": "licencias"}))
    assert r["mode"] == "filter" and [x["numero"] for x in r["results"]] == ["206/41", "205/41"]
    r = ok(call_tool("search_resoluciones", {"query": "jornada", "limit": 3}))
    assert r["count"] == 3 and any("count_resoluciones" in note for note in r["notes"])
    err(call_tool("search_resoluciones", {"query": "x", "mode": "fuzzy"}), "invalid_arguments")
    err(call_tool("search_resoluciones", {"query": "x", "date_from": "ayer"}), "invalid_arguments")


def test_count_by_filters_is_exact(dbfile):
    r = ok(call_tool("count_resoluciones", {}))
    assert r["total"] == len(DOCS) + N_FILLER and r["count_kind"] == "exact" and r["mode"] == "filter"
    assert {"year": "2041", "count": N_FILLER + 1} in r["by_year"]
    r = ok(call_tool("count_resoluciones", {"departamento": "gestion humana"}))
    assert r["total"] == 2   # with and without accent are the same department
    assert r["filters"]["departamento"] == ["GESTION HUMANA"]      # the canonical value
    r = ok(call_tool("count_resoluciones", {"date_from": "2042-01-01", "date_to": "2042-12-31"}))
    assert r["total"] == 3 and r["by_year"] == [{"year": "2042", "count": 3}]
    assert {"departamento": "DESARROLLO URBANO", "count": 2} in r["by_departamento"]
    assert {"departamento": "RECURSOS FINANCIEROS", "tema": "LICITACIONES", "count": 1} in r["by_tema"]
    r = ok(call_tool("count_resoluciones", {"entity": "edificadora imaginaria sa"}))
    assert r["total"] == 3
    r = ok(call_tool("count_resoluciones", {"departamento": "no existe"}))
    assert r["total"] == 0 and "matches nothing" in r["meaning"]


def test_count_keyword_is_exact_and_says_so(dbfile):
    r = ok(call_tool("count_resoluciones", {"query": "excepción altura"}))
    assert r["total"] == 2 and r["count_kind"] == "exact" and r["mode"] == "keyword"
    assert r["fts_match"] == q.fts_query("excepción altura", strict=True)
    assert "EXACT" in r["meaning"] and "2041-01-15 to 2043-02-01" in r["meaning"]
    assert r["by_year"] == [{"year": "2041", "count": 1}, {"year": "2042", "count": 1}]
    assert {s["numero"] for s in r["sample"]} == {"201/41", "202/41"}
    assert ok(call_tool("count_resoluciones", {"query": "excepción regularización", "match": "any"}))["total"] == 3
    r = ok(call_tool("count_resoluciones", {"query": 'altura AND (excepcion* OR regulariz*) NOT "Decreto 88 888"', "match": "raw"}))
    assert r["total"] == 1
    r = ok(call_tool("count_resoluciones", {"query": "excepción altura", "date_from": "2042-01-01"}))
    assert r["total"] == 1
    e = err(call_tool("count_resoluciones", {"query": '"sin cerrar', "match": "raw"}), "sqlite_error")
    assert "FTS5" in e["hint"]
    err(call_tool("count_resoluciones", {"query": "x", "mode": "hybrid"}), "invalid_arguments")


def test_count_semantic_is_labelled_as_estimate(dbfile):
    r = ok(call_tool("count_resoluciones", {"query": "torres", "mode": "semantic", "min_similarity": 0.1}))
    assert r["count_kind"] == "approximate" and r["min_similarity"] == 0.1
    assert r["total"] == 2 and "ESTIMATE" in r["meaning"]
    assert {s["numero"] for s in r["sample"]} == {"201/41", "202/41"}
    steps = {row["min_similarity"]: row["count"] for row in r["by_min_similarity"]}
    assert steps[0.1] == 2 and steps[0.7] <= steps[0.4] <= steps[0.1]
    assert sum(row["count"] for row in r["by_year"]) == 2
    strict = ok(call_tool("count_resoluciones", {"query": "torres", "mode": "semantic", "min_similarity": 0.99}))
    assert strict["total"] == 0
    filtered = ok(call_tool("count_resoluciones", {"query": "torres", "mode": "semantic", "min_similarity": 0.1,
                                                   "date_from": "2042-01-01"}))
    assert filtered["total"] == 1


def test_count_semantic_without_vectors(dbfile):
    c = db.connect()
    c.execute("delete from chunks_vec")
    c.execute("delete from chunks")
    c.commit()
    c.close()
    err(call_tool("count_resoluciones", {"query": "torres", "mode": "semantic"}), "unavailable")
    r = ok(call_tool("search_resoluciones", {"query": "excepción altura"}))
    assert r["count"] >= 2 and any("keyword-only" in note for note in r["notes"])


def test_get_resolucion(dbfile):
    r = ok(call_tool("get_resolucion", {"numero_or_id": "201/41"}))
    assert r["id"] == 1 and r["fecha"] == "2041-03-02" and r["texto_truncated"] is False
    assert r["source_url"] == "http://example.invalid/1" and "torre" in r["texto"]
    assert [e["nombre"] for e in r["entities"]["organizacion"]] == ["Edificadora Imaginaria SA"]
    assert r["entities"]["resolucion"] == [{"id": 6, "nombre": "201/41", "roles": ["propio"]}]
    assert ok(call_tool("get_resolucion", {"numero_or_id": 2}))["numero"] == "202/41"        # id, sent as a number
    assert ok(call_tool("get_resolucion", {"numero_or_id": "2041-0000-98-000004"}))["numero"] == "204/41"
    r = ok(call_tool("get_resolucion", {"numero_or_id": "206/41", "max_chars": 300}))
    assert r["texto_truncated"] is True and r["texto_chars"] == len(LONG_BODY) and len(r["texto"]) < 400
    assert "_meta" not in ok(call_tool("get_resolucion", {"numero_or_id": "203/41"}))["entities"]
    err(call_tool("get_resolucion", {"numero_or_id": "9999/99"}), "not_found")
    c = sqlite3.connect(dbfile)
    c.execute("update resoluciones set numero = '0201/41' where numero = '201/41'")
    c.commit()
    c.close()
    assert ok(call_tool("get_resolucion", {"numero_or_id": "201/41"}))["numero"] == "0201/41"


def test_entity_tools(dbfile):
    r = ok(call_tool("find_entities", {"text": "edificadora imaginaria"}))
    assert [e["id"] for e in r["entities"]] == [1, 8] and r["entities"][0]["resoluciones"] == 2
    assert ok(call_tool("find_entities", {"text": "imaginaria", "tipo": "persona"}))["count"] == 0
    assert ok(call_tool("find_entities", {"text": "sin entidades"}))["count"] == 0       # internal marker

    r = ok(call_tool("entity_resolutions", {"entity_id": 1}))
    assert r["total"] == 2 and [x["numero"] for x in r["resoluciones"]] == ["202/41", "201/41"]
    r = ok(call_tool("entity_resolutions", {"name": "Servicios Fingidos"}))
    assert r["entity"]["id"] == 2 and r["resoluciones"][0]["roles"] == ["proveedor"]
    r = ok(call_tool("entity_resolutions", {"name": "edificadora imaginaria sa"}))        # exact name wins
    assert r["entity"]["id"] == 1
    e = err(call_tool("entity_resolutions", {"name": "edificadora"}), "ambiguous")
    assert {c["id"] for c in e["candidates"]} == {1, 8}
    err(call_tool("entity_resolutions", {"entity_id": 999}), "not_found")
    err(call_tool("entity_resolutions", {}), "invalid_arguments")

    r = ok(call_tool("related_entities", {"entity_id": 1}))
    names = {e["nombre"] for e in r["related"]}
    assert "Decreto 88.888" in names and "990001" in names
    assert all(not e["tipo"].startswith("_") for e in r["related"])


def test_related_resolutions_and_topics(dbfile):
    r = ok(call_tool("related_resolutions", {"numero_or_id": "201/41", "limit": 3}))
    assert r["resolucion"]["id"] == 1 and r["related"][0]["numero"] == "202/41"
    assert r["related"][0]["why"]["shared_entities"]
    err(call_tool("related_resolutions", {"numero_or_id": "nada"}), "not_found")

    r = ok(call_tool("list_topics", {}))
    assert r["departamentos"][0] == {"departamento": "SECRETARIA GENERAL", "resoluciones": N_FILLER}
    assert r["temas_total"] == 5      # (GESTION HUMANA, LICENCIAS) is one row, not one per spelling
    # 'GESTIÓN HUMANA' and 'GESTION HUMANA' are one department in every breakdown
    assert sum(1 for d in r["departamentos"] if q.norm(d["departamento"]) == "GESTION HUMANA") == 1
    merged = [d for d in ok(call_tool("describe_schema", {}))["departamentos"] if q.norm(d["value"]) == "GESTION HUMANA"]
    assert len(merged) == 1 and merged[0]["count"] == 2
    by = ok(call_tool("count_resoluciones", {"tema": "licencias"}))
    assert [(q.norm(d["departamento"]), d["count"]) for d in by["by_departamento"]] == [("GESTION HUMANA", 2)]
    assert [(q.norm(t["departamento"]), t["tema"], t["count"]) for t in by["by_tema"]] == [("GESTION HUMANA", "LICENCIAS", 2)]


def test_tools_never_write(dbfile):
    before = dbfile.read_bytes()
    for name, arguments in [
        ("describe_schema", {}), ("list_topics", {}), ("count_resoluciones", {"query": "altura"}),
        ("count_resoluciones", {"query": "torres", "mode": "semantic"}),
        ("search_resoluciones", {"query": "altura"}), ("get_resolucion", {"numero_or_id": "201/41"}),
        ("find_entities", {"text": "imaginaria"}), ("entity_resolutions", {"entity_id": 1}),
        ("related_entities", {"entity_id": 1}), ("related_resolutions", {"numero_or_id": "201/41"}),
        ("sql_query", {"sql": "select count(*) from resoluciones"}),
    ]:
        ok(call_tool(name, arguments))
    assert dbfile.read_bytes() == before


# ------------------------------------------------------------------ registry

def test_registry_schemas_are_valid():
    import inspect

    jsonschema = pytest.importorskip("jsonschema")
    names = [tool.name for tool in TOOLS]
    assert names == sorted(set(names), key=names.index) and len(names) == 10
    assert set(names) == {
        "sql_query", "describe_schema", "search_resoluciones", "count_resoluciones", "get_resolucion",
        "find_entities", "entity_resolutions", "related_entities", "related_resolutions", "list_topics",
    }
    for tool in TOOLS:
        jsonschema.Draft202012Validator.check_schema(tool.parameters)
        assert tool.parameters["type"] == "object" and tool.parameters["additionalProperties"] is False
        assert len(tool.description) > 80
        signature = inspect.signature(tool.fn)
        positional = [p.name for p in signature.parameters.values() if p.kind is p.POSITIONAL_OR_KEYWORD]
        assert set(tool.parameters["properties"]) == set(positional), tool.name
        required = [p.name for p in signature.parameters.values()
                    if p.kind is p.POSITIONAL_OR_KEYWORD and p.default is p.empty]
        assert tool.parameters["required"] == required, tool.name
        for prop in tool.parameters["properties"].values():
            assert prop.get("description"), tool.name
    assert [spec["name"] for spec in tool_specs("anthropic")] == names
    assert tool_specs("anthropic")[0].keys() == {"name", "description", "input_schema"}
    assert tool_specs("openai")[0]["function"]["parameters"] == TOOLS[0].parameters
    assert tool_specs("mcp")[0]["inputSchema"] == TOOLS[0].parameters


def test_call_tool_validates_arguments(dbfile):
    err(call_tool("no_such_tool", {}), "unknown_tool")
    err(call_tool("find_entities", {"text": "x", "limit": "muchos"}), "invalid_arguments")
    err(call_tool("find_entities", {"text": ["x"]}), "invalid_arguments")
    err(call_tool("search_resoluciones", {"query": "x", "embedder": "y"}), "invalid_arguments")
    assert ok(call_tool("find_entities", {"text": "imaginaria", "limit": "1"}))["count"] == 1
    assert "elapsed_ms" in call_tool("list_topics", None)


def test_mcp_server_serves_the_registry(dbfile):
    """In-process MCP round trip (the SDK client talks to the server object directly)."""
    anyio = pytest.importorskip("anyio")
    mcp = pytest.importorskip("mcp")
    from pipeline.tools import mcp_server

    async def scenario():
        async with mcp.Client(mcp_server.build_server()) as client:
            listed = await client.list_tools()
            good = await client.call_tool("count_resoluciones", {"query": "excepción altura"})
            bad = await client.call_tool("sql_query", {"sql": "delete from resoluciones"})
            return listed, good, bad

    listed, good, bad = anyio.run(scenario)
    assert [t.name for t in listed.tools] == [t.name for t in TOOLS]
    assert listed.tools[1].input_schema == TOOLS[1].parameters
    assert good.is_error is False and json.loads(good.content[0].text)["total"] == 2
    assert bad.is_error is True and json.loads(bad.content[0].text)["error"]["type"] == "not_allowed"


# ------------------------------------------------------------------ CLI

def run_cli(capsys, argv):
    parser = argparse.ArgumentParser()
    sql_job.register(parser.add_subparsers(dest="command", required=True))
    args = parser.parse_args(argv)
    code = args.func(args)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_cli_sql_table_json_and_errors(dbfile, capsys):
    code, out, errout = run_cli(capsys, ["sql", "select departamento, count(*) as n from resoluciones group by 1 order by n desc limit 2"])
    assert code == 0
    lines = out.splitlines()
    assert lines[0].split() == ["departamento", "n"] and lines[2].startswith("SECRETARIA GENERAL") and lines[2].endswith(str(N_FILLER))
    assert "2 row(s)" in errout
    code, out, _ = run_cli(capsys, ["sql", "--json", "-p", "2042-01-01", "select count(*) from resoluciones where fecha >= ?"])
    assert code == 0 and json.loads(out)["rows"] == [[5]]
    code, out, errout = run_cli(capsys, ["sql", "delete from resoluciones"])
    assert code == 1 and out == "" and "not_allowed" in errout
    code, out, errout = run_cli(capsys, ["sql", "--max-rows", "3", "select id from resoluciones"])
    assert code == 0 and "TRUNCATED" in errout
    code, out, _ = run_cli(capsys, ["tool", "count_resoluciones", '{"tema": "licencias"}'])
    assert code == 0 and json.loads(out)["total"] == 2
    code, out, _ = run_cli(capsys, ["tool"])
    assert code == 0 and "sql_query(sql, [params], [max_rows])" in out


# ---------------------------------------------------------------- HTTP hardening (auth, masking, cap)

def test_bearer_auth_rejects_missing_and_wrong_tokens():
    import anyio
    from pipeline.tools import mcp_server

    seen = []

    async def inner(scope, receive, send):
        seen.append(scope)

    app = mcp_server.Gate(inner, "t" * 32)

    async def call(headers):
        sent = []

        async def send(message):
            sent.append(message)

        await app({"type": "http", "headers": headers}, None, send)
        return sent

    assert anyio.run(call, [])[0]["status"] == 401
    assert anyio.run(call, [(b"authorization", b"Bearer nope")])[0]["status"] == 401
    assert anyio.run(call, [(b"authorization", ("Bearer " + "t" * 32).encode())]) == [] and len(seen) == 1


def test_non_loopback_bind_needs_a_token(monkeypatch):
    from pipeline.tools import mcp_server

    monkeypatch.delenv("RESO_MCP_TOKEN", raising=False)
    assert mcp_server.run(warm=False, http="0.0.0.0:1") == 2
    monkeypatch.setenv("RESO_MCP_TOKEN", "short")
    assert mcp_server.run(warm=False, http="10.0.0.5:1") == 2


def test_mask_result_hides_ci_everywhere():
    from pipeline.tools import privacy

    known = frozenset({"45678901", "4567890"})
    out = privacy.mask_result(
        {"rows": [{"texto": "titular de la C.I. 1.234.567-8 y 45678901", "monto": 1234567, "padron": "118170"},
                  {"tipo": "ci", "nombre": "C.I. 7.654.321-0", "valor_norm": "76543210"}],
         "note": ["cédula de identidad N° 2.345.678-9"]}, known)
    text = str(out)
    for leaked in ("1.234.567", "45678901", "7.654.321", "76543210", "2.345.678"):
        assert leaked not in text
    assert out["rows"][0]["monto"] == 1234567 and out["rows"][0]["padron"] == "118170"
    assert out["rows"][1]["tipo"] == "ci"


def test_render_result_masks_and_caps(dbfile, monkeypatch):
    import json
    from pipeline.tools import mcp_server

    monkeypatch.setitem(mcp_server.OPTIONS, "mask_ci", True)
    monkeypatch.setitem(mcp_server.OPTIONS, "max_chars", 0)
    text, is_error = mcp_server.render_result("sql_query", {"sql": "select 'C.I. 1.234.567-8' as x"})
    assert not is_error and "1.234.567" not in text
    monkeypatch.setitem(mcp_server.OPTIONS, "max_chars", 50)
    text, is_error = mcp_server.render_result("describe_schema", {})
    assert is_error and json.loads(text)["error"]["type"] == "result_too_large"
