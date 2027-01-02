"""Organizations that may be natural persons (entities.posible_persona_fisica).

Every name below is invented: placeholder given names (Fulano, Mengana, Zutano) and surnames
(Inexistente, Ficticio, Quimérico) that belong to nobody.
"""
import sqlite3

import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import facts as facts_job
from pipeline.tools import call_tool, core
from pipeline.transforms import persona_fisica as pf

PERSONAS = [
    "FULANO INEXISTENTE", "FULANO FICTICIO QUIMERICO", "FULANO DE LOS ILUSORIOS",
    "MENGANA FICTICIO", "MENGANA INEXISTENTE ILUSORIO", "MENGANA QUIMERICO",
    "ZUTANO INVENTADO", "PERENGANO IMAGINARIO APARENTE",
]
UNIDADES = ["SERVICIO DE BORDADO FICTICIO", "UNIDAD DE BORDADO"]
LEXICON_ORGS = ["BORDADOS APARENTES SA", "COOPERATIVA DE BORDADOS QUIMERA", "TALLERES QUIMERA SRL",
                "CLUB QUIMERA", "FUNDACION LUMINARIA", "LUMINARIA SRL"]


@pytest.fixture(scope="module")
def lexicon():
    return pf.build_lexicon(PERSONAS, LEXICON_ORGS, UNIDADES)


def test_lexicon_comes_from_the_entities(lexicon):
    assert lexicon.given == {"FULANO", "MENGANA"}                # first word of three or more persons
    assert {"INEXISTENTE", "ZUTANO", "ILUSORIOS"} <= lexicon.names and "DE" not in lexicon.names
    # words of two or more marked organizations / offices, unless a person carries them
    assert {"BORDADO", "QUIMERA", "LUMINARIA"} <= lexicon.org_vocab
    assert "FICTICIO" not in lexicon.org_vocab and "BORDADOS" in lexicon.org_vocab
    assert "TALLERES" not in lexicon.org_vocab                   # seen once


@pytest.mark.parametrize("valor", [
    "FULANO INEXISTENTE",                         # given name first
    "INEXISTENTE FICTICIO FULANO",                # surnames first, as tax records print it
    "ZUTANO INVENTADO",                           # no frequent given name: still nothing says 'organization'
    "DESCONOCIDO RARISIMO",                       # words never seen anywhere
    "FULANO INEXISTENTE Y MENGANA FICTICIO",      # two people
    "INEXISTENTE FICTICIO FULANO Y OTROS",
    "SOCIEDAD DE HECHO INEXISTENTE FULANO",
    "INEXISTENTE HNOS",
    "FULANO",                                     # one word, a known given name
    "INVENTADO",                                  # one word, a known surname
    "MENGANA QUIMERA INEXISTENTE",                # one company word among known name words, with a given name
])
def test_names_flagged(lexicon, valor):
    assert pf.classify(valor, lexicon)


@pytest.mark.parametrize("valor", [
    "FULANO INEXISTENTE SA", "FULANO INEXISTENTE SAS", "INEXISTENTE Y FICTICIO SRL", "FULANO INEXISTENTE LTDA",
    "FULANO INEXISTENTE S",                       # what is left of 'S.A.'
    "COOPERATIVA FULANO INEXISTENTE", "CLUB INEXISTENTE", "FUNDACION MENGANA FICTICIO",
    "MINISTERIO DE BORDADO", "BANCO INEXISTENTE", "INSTITUTO FULANO FICTICIO", "COMISION DE BORDADO",
    "CONSORCIO INEXISTENTE FICTICIO", "SOCIEDAD INEXISTENTE", "ASOCIACION DE BORDADORES",
    "BORDADOS INEXISTENTE",                       # organization vocabulary learned from the data
    "QUIMERA LUMINARIA",
    "ABCD", "ABCD 2000", "B4X SOLUCIONES", "RARISIMO",        # acronyms, digits, an unknown single word
])
def test_names_not_flagged(lexicon, valor):
    assert not pf.classify(valor, lexicon)


def test_context_can_flag_but_never_overrides_a_marker(lexicon):
    assert pf.classify("RARISIMO", lexicon, ["a la firma unipersonal Rarísimo, RUT 219999990013"])
    assert pf.classify("B4X", lexicon, ["responsabilidad de la empresa B4X, CI 9.999.999-9, RUT 219999990013"])
    assert pf.classify("B4X", lexicon, ["la empresa B4X, titular de la cédula de identidad 9.999.999-9"])
    assert not pf.classify("B4X", lexicon, ["la empresa B4X, RUT 219999990013, con domicilio"])
    assert not pf.classify("CLUB RARISIMO", lexicon, ["empresa unipersonal Club Rarísimo"])
    assert not pf.classify("RARISIMO SAS", lexicon, ["la unipersonal Rarísimo SAS, CI 9.999.999-9"])


# ------------------------------------------------------------------ the job, the views, the tools

ENTITIES = [
    # id, tipo, valor_norm
    *[(n, "persona", valor) for n, valor in enumerate(PERSONAS, start=1)],
    *[(20 + n, "unidad", valor) for n, valor in enumerate(UNIDADES)],
    *[(30 + n, "organizacion", valor) for n, valor in enumerate(LEXICON_ORGS)],
    (50, "organizacion", "INEXISTENTE FICTICIO FULANO"),
    (51, "organizacion", "FULANO INEXISTENTE"),                 # same RUT as 50: one alias group
    (52, "organizacion", "MENGANA FICTICIO"),                   # 'sufijo' alias of 53: a company
    (53, "organizacion", "MENGANA FICTICIO SRL"),
    (54, "organizacion", "RARISIMO"),                           # flagged by its context only
    (55, "organizacion", "BORDADOS APARENTES"),
    (60, "rut", "219999990013"),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    core._schema_cache.clear()
    c = db.connect()
    for n in range(1, 7):
        c.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (f"u{n}",))
        c.execute("insert into resoluciones (id, unid, numero, fecha, resumen, texto, source_url) "
                  "values (?, ?, ?, '2044-05-01', 'Resumen inventado.', 't', ?)",
                  (n, f"u{n}", f"{n}/44", f"https://example.invalid/{n}"))
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)",
                  [(i, tipo, valor, valor.title()) for i, tipo, valor in ENTITIES])
    c.executemany(
        "insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, ?, ?, 't')",
        [(1, 50, "proveedor", "a favor de la empresa Inexistente Ficticio Fulano, RUT 219999990013"),
         (1, 60, "", "a favor de la empresa Inexistente Ficticio Fulano, RUT 219999990013"),
         (2, 51, "proveedor", "a favor de la empresa Fulano Inexistente, RUT 219999990013"),
         (2, 60, "", "a favor de la empresa Fulano Inexistente, RUT 219999990013"),
         (3, 52, "", "la empresa Mengana Ficticio"), (3, 53, "", "la empresa Mengana Ficticio SRL"),
         (4, 54, "", "a la firma unipersonal Rarísimo"), (5, 55, "proveedor", "la empresa Bordados Aparentes"),
         (5, 30, "", "la empresa Bordados Aparentes SA"), (6, 1, "funcionario", "el funcionario")])
    c.commit()
    db.refresh_derived(c)
    yield c
    c.close()


def _flags(c):
    return dict(c.execute("select id, posible_persona_fisica from entities where tipo = 'organizacion'"))


def test_job_fills_the_flag_per_alias_group_and_is_idempotent(conn):
    assert set(_flags(conn).values()) == {None}
    m = aliases_job.run_aliases(conn)
    flags = _flags(conn)
    assert flags[50] == flags[51] == 1                      # the two spellings of one person
    assert flags[52] == flags[53] == 0                      # the group has a legal-suffix form
    assert flags[54] == 1 and flags[55] == 0
    assert all(flags[i] == 0 for i in range(30, 36))
    assert (m["organizaciones"], m["posible_persona_fisica"], m["persona_flags_written"]) == (12, 3, 12)
    assert conn.execute("select count(*) from entities where tipo <> 'organizacion' "
                        "and posible_persona_fisica is not null").fetchone()[0] == 0
    assert "3 of 12 organizations may be natural persons" in aliases_job.summary_line(m)
    assert aliases_job.run_aliases(conn)["persona_flags_written"] == 0
    # a new organization is picked up by the next run, nothing else is rewritten
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (70, 'organizacion', 'ZUTANO INVENTADO', 'Z')")
    conn.commit()
    again = aliases_job.run_aliases(conn)
    assert again["persona_flags_written"] == 1 and _flags(conn)[70] == 1


def _make_old(path):
    """The file as an older release left it: no flag column, views that do not read it."""
    raw = sqlite3.connect(path)
    for (name,) in raw.execute("select name from sqlite_master where type = 'view'").fetchall():
        raw.execute(f"drop view {name}")
    raw.execute("create view v_multas as select r.numero from actos a join resoluciones r on r.id = a.resolucion_id")
    raw.execute("alter table entities drop column posible_persona_fisica")
    raw.execute("delete from facts_meta")
    raw.commit()
    raw.close()


def test_existing_database_gets_the_column_and_the_views(conn):
    conn.close()
    _make_old(settings.DB_PATH)
    c = db.connect()                                         # connect() adds the column, empty
    assert "posible_persona_fisica" in [row[1] for row in c.execute("pragma table_info(entities)")]
    assert [row[1] for row in c.execute("pragma table_info(v_multas)")] == ["numero"]      # old view kept
    assert aliases_job.run_aliases(c)["posible_persona_fisica"] == 3        # `reso aliases` fills it
    facts_job.run_facts(c)                                   # `reso facts` recreates the views
    columns = [row[1] for row in c.execute("pragma table_info(v_multas)")]
    assert "posible_persona_fisica" in columns and columns[-10:] == [*ACTOR_COLUMNS, "actor_rut", "n_multas", "reaplica", "grupo", "actor_clase", "cita"]      # appended after it
    c.close()


def _acto(c, resolucion_id, tipo_acto, entity_id, nombre, subtipo=None):
    c.execute(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, subtipo, etapa, resultado, beneficiario_entity_id, "
        "beneficiario_nombre, caso_clave, confianza, reglas, extractor) values (?, 'INTENDENTE', ?, ?, 'directa', "
        "'autoriza', ?, ?, ?, 'alta', 't', 't')",
        (resolucion_id, tipo_acto, subtipo, entity_id, nombre, f"RES:{resolucion_id}"))


ACTOR_COLUMNS = ["actor_id", "actor_nombre", "actor_tipo", "actor_ranking"]
VIEWS_WITH_ACTOR = ("v_actos", "v_adjudicaciones", "v_multas")
VIEWS_WITH_FLAG = ("v_actos", "v_adjudicaciones", "v_multas", "v_recursos", "v_peticiones", "v_exoneraciones",
                   "v_exoneraciones_no_tributarias")


def test_views_and_tools_expose_the_flag(conn):
    facts_job.ensure_schema(conn)
    aliases_job.run_aliases(conn)
    _acto(conn, 1, "reiteracion_gasto", 50, "Inexistente Ficticio Fulano")
    _acto(conn, 2, "adjudicacion", 51, "Fulano Inexistente", "compra_directa")
    _acto(conn, 3, "adjudicacion", 53, "Mengana Ficticio SRL", "compra_directa")
    _acto(conn, 4, "multa", 54, "Rarísimo", "ruidos_molestos")
    _acto(conn, 5, "exoneracion", 55, "Bordados Aparentes", "tasas")
    _acto(conn, 6, "licencia", 1, "Fulano Inexistente")              # a persona entity
    conn.commit()
    for view in VIEWS_WITH_FLAG:        # appended: the last column, until the actor columns came after it
        columns = [row[1] for row in conn.execute(f"pragma table_info({view})")]
        if view in VIEWS_WITH_ACTOR:
            at = columns.index("posible_persona_fisica")
            assert columns[at:at + 5] == ["posible_persona_fisica", *ACTOR_COLUMNS], view
        else:
            last = {"v_exoneraciones": -4, "v_exoneraciones_no_tributarias": -5}.get(view, -2)        # cita, and there actor_rut, numero (and tributo) came after it there
            assert columns[last] == "posible_persona_fisica", view
    rows = dict(conn.execute("select resolucion_id, posible_persona_fisica from v_actos"))
    assert rows == {1: 1, 2: 1, 3: 0, 4: 1, 5: 0, 6: 1}
    assert dict(conn.execute("select empresa, posible_persona_fisica from v_adjudicaciones")) == {
        "Fulano Inexistente": 1, "Mengana Ficticio SRL": 0}
    assert conn.execute("select posible_persona_fisica from v_multas").fetchone()[0] == 1
    assert conn.execute("select posible_persona_fisica from v_exoneraciones").fetchone()[0] == 0
    conn.execute("update actos set beneficiario_entity_id = null where resolucion_id = 5")       # no linked entity
    assert conn.execute("select posible_persona_fisica from v_exoneraciones").fetchone()[0] == 0
    conn.commit()

    # the ranking of the instructions: people are one counted row, companies are named
    r = call_tool("sql_query", {"sql":
        "select case when posible_persona_fisica = 1 then '(personas físicas)' else empresa end as quien, "
        "count(distinct empresa) as proveedores, count(*) as n from v_adjudicaciones group by 1 order by 1"})
    assert r["rows"] == [["(personas físicas)", 1, 1], ["Mengana Ficticio SRL", 1, 1]]

    found = {e["id"]: e for e in call_tool("find_entities", {"text": "inexistente"})["entities"]}
    assert len({50, 51} & set(found)) == 1                          # one row for the alias group
    assert found[min({50, 51} & set(found))]["posible_persona_fisica"] is True
    assert "posible_persona_fisica" not in found[1]                 # a persona row has no such key
    found = call_tool("find_entities", {"text": "mengana ficticio", "tipo": "organizacion"})["entities"]
    assert [e["posible_persona_fisica"] for e in found] == [False]
    assert call_tool("entity_resolutions", {"entity_id": 54})["entity"]["posible_persona_fisica"] is True
    by_rut = call_tool("related_entities", {"entity_id": 60})        # the RUT: it is the supplier itself (one actor)
    assert by_rut["entity"]["tipo"] == "organizacion" and by_rut["entity"]["posible_persona_fisica"] is True
    assert by_rut["entity"]["rut"] == "219999990013" and by_rut["actor"]["posible_persona_fisica"] is True
    assert [e for e in by_rut["related"] if e["tipo"] in ("organizacion", "rut")] == []
    schema = call_tool("describe_schema", {})
    assert any(col.startswith("posible_persona_fisica") for col in schema["tables"]["entities"]["columns"])
    assert "posible_persona_fisica" in " ".join(schema["notes"])


def test_tools_work_on_a_database_without_the_column(conn):
    """The server can be deployed before any job has migrated the file."""
    conn.close()
    _make_old(settings.DB_PATH)
    found = call_tool("find_entities", {"text": "inexistente", "tipo": "organizacion"})
    assert found["count"] == 2 and not any("posible_persona_fisica" in e for e in found["entities"])
    assert "error" not in call_tool("entity_resolutions", {"entity_id": 54})
