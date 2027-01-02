"""The actor layer: one row per real-world party and what was decided about it.

Every name, RUT, identity number and amount below is invented.
"""
import json
import re

import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import facts as facts_job
from pipeline.search import query as q
from pipeline.tools import call_tool, core, mcp_server
from pipeline.transforms import actores as act

RUT_QUIMERA, RUT_HILADOS, RUT_SUELTO, RUT_LUMINARIAS = "219999990013", "218888880016", "217777770012", "216666660019"
CI = "9.999.999-9"

ENTITIES = [
    (1, "organizacion", "BORDADOS QUIMERA SRL"),
    (2, "organizacion", "BORDADOS QUIMERA"),              # the same without its suffix
    (3, "organizacion", "TALLER QUIMERA"),                # trade name printed with the same RUT
    (4, "organizacion", "HILADOS FICTICIOS SA"),
    (5, "organizacion", "TEJIDOS INVENTADOS SA"),         # another company printed once with the RUT of 4
    (6, "organizacion", "FULANO INEXISTENTE"),            # a sole proprietor: also a persona entity
    (7, "persona", "FULANO INEXISTENTE"),
    (8, "organizacion", "COOPERATIVA DE BORDADORAS"),
    (9, "organizacion", "MINISTERIO DE BORDADO"),
    (10, "rut", RUT_QUIMERA),
    (11, "rut", RUT_HILADOS),
    (12, "rut", RUT_SUELTO),                              # never printed next to a name
    (13, "persona", "MENGANA FICTICIO"),                  # an employee
    (14, "organizacion", "DGI"),
    (15, "organizacion", "BANCO INVENTADO SA"),
    (16, "organizacion", "LUMINARIAS APARENTES"),         # its RUT is only the single RUT of its award
    (17, "rut", RUT_LUMINARIAS),
    (18, "ci", "99999999"),
    (19, "persona", "MENGANA FICTICIO PERENGANO"),        # the employee's full name, same identity number
]
# resolucion id -> (resumen, [(entity, rol, contexto)])
C_QUIMERA = f"a favor de la empresa Bordados Quimera SRL, RUT {RUT_QUIMERA}"
C_TALLER = f"la firma Taller Quimera, RUT {RUT_QUIMERA}"
C_HILADOS = f"la empresa Hilados Ficticios SA, RUT {RUT_HILADOS}"
C_TEJIDOS = f"la empresa Tejidos Inventados SA, RUT {RUT_HILADOS}"
RESOLUCIONES = {
    1: ("Se adjudica a Bordados Quimera SRL la compra de hilo.", [(1, "proveedor", C_QUIMERA), (10, "", C_QUIMERA)]),
    2: ("Se reitera el gasto a favor de Bordados Quimera.", [(2, "proveedor", "a favor de Bordados Quimera")]),
    3: ("Se reitera el gasto a favor de Taller Quimera.", [(3, "proveedor", C_TALLER), (10, "", C_TALLER)]),
    4: ("Se aplica una multa de UR 20 a Hilados Ficticios SA.", [(4, "", C_HILADOS), (11, "", C_HILADOS)]),
    5: ("Se aplica una multa de UR 30 a Hilados Ficticios SA.", [(4, "", C_HILADOS), (11, "", C_HILADOS)]),
    6: ("Se paga a Tejidos Inventados SA.", [(5, "proveedor", C_TEJIDOS), (11, "", C_TEJIDOS)]),
    7: ("Se paga al Sr. Fulano Inexistente.", [(6, "proveedor", "la empresa Fulano Inexistente"),
                                              (7, "", "el Sr. Fulano Inexistente")]),
    8: ("Se exonera a la Cooperativa de Bordadoras del pago de la tasa.",
        [(8, "", "la Cooperativa de Bordadoras"), (9, "", "el Ministerio de Bordado")]),
    9: ("Se aplica una multa de UR 50 al titular del local.", [(12, "", f"RUT {RUT_SUELTO}")]),
    10: ("Se autoriza licencia a la funcionaria Mengana Ficticio.",
         [(13, "funcionario", f"la funcionaria Mengana Ficticio, C.I. {CI}"), (18, "", f"la funcionaria Mengana Ficticio, C.I. {CI}")]),
    11: ("Se clausura el local de la calle Inventada.", [(14, "", "la DGI")]),
    12: ("Se aprueba la cesión de créditos de Bordados Quimera SRL.",
         [(1, "", "la empresa Bordados Quimera SRL"), (15, "proveedor", "a favor de Banco Inventado SA")]),
    13: ("Se adjudica a Luminarias Aparentes la compra de focos.",
         [(16, "proveedor", "a la firma Luminarias Aparentes"), (17, "", "inscripta con el RUT que luce en obrados")]),
    14: ("Se aplican multas de tránsito según listado.", []),
    15: ("Se instruye sumario a la funcionaria Mengana Ficticio Perengano.",
         [(19, "funcionario", f"la funcionaria Mengana Ficticio Perengano, C.I. {CI}"),
          (18, "", f"la funcionaria Mengana Ficticio Perengano, C.I. {CI}")]),
    16: ("Se paga a Bordados Quimera SRL en dólares.", [(1, "proveedor", C_QUIMERA), (10, "", C_QUIMERA)]),
}
# resolucion id, tipo_acto, subtipo, beneficiary entity, beneficiary RUT, monto, moneda
ACTOS = [
    (1, "adjudicacion", "compra_directa", 1, RUT_QUIMERA, 1000.0, "UYU"),
    (2, "reiteracion_gasto", None, 2, None, 200.0, "UYU"),
    (3, "reiteracion_gasto", None, 3, RUT_QUIMERA, 300.0, "UYU"),
    (4, "multa", "ruidos_molestos", 4, RUT_HILADOS, 20.0, "UR"),
    (5, "multa", "ruidos_molestos", 4, RUT_HILADOS, 30.0, "UR"),
    (6, "pago", None, 5, RUT_HILADOS, 70.0, "UYU"),
    (7, "pago", None, 6, None, 80.0, "UYU"),
    (8, "exoneracion", "tasas", None, None, None, None),
    (9, "multa", "ruidos_molestos", None, RUT_SUELTO, 50.0, "UR"),
    (10, "licencia", None, 13, None, None, None),
    (11, "clausura", None, 14, None, None, None),
    (12, "convenio", "cesion_creditos", 1, None, None, None),
    (13, "adjudicacion", "compra_directa", 16, None, 500.0, "UYU"),
    (14, "multas_transito_lote", None, None, None, None, None),
    (15, "sumario", None, 19, None, None, None),
    (16, "pago", None, 1, RUT_QUIMERA, 40.0, "USD"),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    core._schema_cache.clear()
    c = db.connect()
    facts_job.ensure_schema(c)
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)",
                  [(i, tipo, valor, valor.title() if tipo != "organizacion" or valor != "DGI" else valor)
                   for i, tipo, valor in ENTITIES])
    for rid, (resumen, mentions) in RESOLUCIONES.items():
        c.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (f"u{rid}",))
        c.execute("insert into resoluciones (id, unid, numero, fecha, resumen, texto, source_url) values (?, ?, ?, ?, ?, 't', ?)",
                  (rid, f"u{rid}", f"{rid}/44", f"20{44 + rid % 2}-05-{rid:02d}", resumen, f"https://example.invalid/{rid}"))
        c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
                      "values (?, ?, ?, ?, 't')", [(rid, *mention) for mention in mentions])
    names = {i: valor.title() for i, _tipo, valor in ENTITIES}
    c.executemany(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, subtipo, etapa, resultado, beneficiario_entity_id, "
        "beneficiario_nombre, beneficiario_rut, monto, moneda, caso_clave, confianza, reglas, extractor) "
        "values (?, 'INTENDENTE', ?, ?, 'directa', 'autoriza', ?, ?, ?, ?, ?, ?, 'alta', 't', 't')",
        [(rid, tipo, subtipo, entity, names.get(entity), rut, monto, moneda, f"RES:{rid}")
         for rid, tipo, subtipo, entity, rut, monto, moneda in ACTOS])
    c.commit()
    db.refresh_derived(c)
    aliases_job.run_aliases(c)
    facts_job.link_partes(c)
    yield c
    c.close()


def actor_of(c, entity_id):
    row = c.execute("select a.* from actor_entities ae join actores a on a.actor_id = ae.actor_id "
                    "where ae.entity_id = ?", (entity_id,)).fetchone()
    return dict(row) if row else None


# ------------------------------------------------------------------ the pure rules

def test_actor_tipo():
    assert act.actor_tipo({"persona"}, [], False, True) == "persona_fisica"
    assert act.actor_tipo({"organizacion"}, ["MINISTERIO DE BORDADO"], False, False) == "organismo_publico"
    assert act.actor_tipo({"organizacion"}, ["INTENDENCIA DE BORDADO"], True, False) == "organismo_publico"
    assert act.actor_tipo({"organizacion"}, ["HILADOS FICTICIOS SA"], False, False) == "empresa"
    assert act.actor_tipo({"organizacion"}, ["COOPERATIVA DE BORDADORAS"], True, False) == "organizacion"
    assert act.actor_tipo({"organizacion"}, ["QUIMERA LUMINARIA"], True, False) == "empresa"       # a RUT, no suffix
    assert act.actor_tipo({"organizacion"}, ["QUIMERA LUMINARIA"], False, False) == "organizacion"


def test_names_that_cannot_share_a_rut():
    assert act.names_conflict(["HILADOS FICTICIOS SA"], ["TEJIDOS INVENTADOS SA"])
    assert not act.names_conflict(["HORMIGONES QUIMERICOS SA"], ["QUIMERA HORMIGON LTDA"])      # one word, two forms
    assert not act.names_conflict(["HILADOS FICTICIOS SA"], ["TALLER INVENTADO"])               # a trade name
    assert not act.names_conflict(["HILADOS Y TEJIDOS FICTICIOS SA"], ["HTF SA"])               # its acronym
    assert not act.names_conflict(["HILADOS FICTICIOS SA", "FICTEX"], ["FICTEX SRL"])


def test_staff_tipos_are_the_ones_the_views_keep_apart():
    """The personal / non-personal split is written twice (Python and SQL): it must be one list."""
    sql = facts_job.FACTS_SQL.read_text()
    lists = [set(re.findall(r"'(\w+)'", body)) for body in re.findall(r"tipo_acto (?:not )?in \(([^)]*'sumario'[^)]*)\)", sql)]
    assert len(lists) >= 2 and all(found == set(act.STAFF_TIPOS) for found in lists)


# ------------------------------------------------------------------ the actors

def test_variants_and_rut_make_one_actor(conn):
    quimera = actor_of(conn, 1)
    assert [actor_of(conn, e)["actor_id"] for e in (2, 3, 10)] == [quimera["actor_id"]] * 3
    assert (quimera["tipo"], quimera["nombre_norm"], quimera["rut"], quimera["n_variantes"]) == (
        "empresa", "BORDADOS QUIMERA SRL", RUT_QUIMERA, 3)
    assert quimera["posible_persona_fisica"] == 0 and quimera["nombre_ranking"] == quimera["nombre"]
    via = dict(conn.execute("select entity_id, via from actor_entities where actor_id = ?", (quimera["actor_id"],)))
    assert via == {1: "canonico", 2: "sufijo", 3: "rut", 10: "rut_entidad"}


def test_two_companies_are_not_merged_by_a_copied_rut(conn):
    hilados, tejidos = actor_of(conn, 4), actor_of(conn, 5)
    assert hilados["actor_id"] != tejidos["actor_id"]
    assert hilados["rut"] == RUT_HILADOS and tejidos["rut"] is None        # the RUT stays with the name seen most
    assert actor_of(conn, 11)["actor_id"] == hilados["actor_id"]
    assert conn.execute("select count(*) from entity_aliases where entity_id in (4, 5)").fetchone()[0] == 0


def test_persons_bodies_and_organizations(conn):
    fulano = actor_of(conn, 6)
    assert fulano["actor_id"] == actor_of(conn, 7)["actor_id"] and fulano["tipo"] == "persona_fisica"
    assert fulano["posible_persona_fisica"] == 1 and fulano["nombre_ranking"] == act.RANKING_PERSONAS
    assert actor_of(conn, 8)["tipo"] == "organizacion" and actor_of(conn, 9)["tipo"] == "organismo_publico"
    employee = actor_of(conn, 13)                                           # two forms joined by an identity number
    assert employee["actor_id"] == actor_of(conn, 19)["actor_id"] and employee["n_variantes"] == 2


def test_rut_without_a_name_and_rut_of_a_single_rut_award(conn):
    suelto = actor_of(conn, 12)
    assert (suelto["tipo"], suelto["rut"], suelto["nombre"]) == ("empresa", RUT_SUELTO, f"RUT {RUT_SUELTO}")
    luminarias = actor_of(conn, 16)
    assert luminarias["rut"] == RUT_LUMINARIAS and actor_of(conn, 17)["actor_id"] == luminarias["actor_id"]
    assert conn.execute("select via from actor_entities where entity_id = 16").fetchone()[0] in ("canonico", "rut_unico")


def test_no_identity_number_reaches_the_actor_layer(conn):
    assert actor_of(conn, 18) is None                                       # the 'ci' entity is a join key only
    for table in ("actores", "actor_entities", "acto_partes", "v_actor_actos", "v_actor_actos_personal",
                  "v_actor_resumen", "v_actor_resumen_anual"):
        dump = json.dumps([tuple(row) for row in conn.execute(f"select * from {table}")], default=str)
        assert "99999999" not in dump and "9.999.999" not in dump, table
        assert not any("ci" == row[1].lower() or "cedula" in row[1].lower()
                       for row in conn.execute(f"pragma table_info({table})")), table


def test_job_is_idempotent_and_follows_the_data(conn):
    before = [tuple(row) for row in conn.execute("select * from actores order by actor_id")]
    m = aliases_job.run_aliases(conn)
    assert m["actores"] == len(before) and m["actores_written"] == 0 and m["actor_entities_written"] == 0
    assert facts_job.link_partes(conn)["partes_escritas"] == 0
    assert "actors" in aliases_job.summary_line(m)
    conn.execute("delete from resolucion_entities where resolucion_id = 3")     # the trade name loses its evidence
    conn.commit()
    aliases_job.run_aliases(conn)
    assert actor_of(conn, 3)["actor_id"] != actor_of(conn, 1)["actor_id"]


# ------------------------------------------------------------------ the parties of the acts

def test_parties_of_the_acts(conn):
    partes = {(row[0], row[1]): tuple(row)[2:] for row in conn.execute(
        "select resolucion_id, entity_id, rol, fuente, principal from acto_partes")}
    assert partes[(1, 1)] == ("adjudicatario", "beneficiario", 1)
    assert partes[(4, 4)] == ("sancionado", "beneficiario", 1)
    assert partes[(8, 8)] == ("exonerado", "resumen", 1)        # the only organization the summary names
    assert partes[(9, 12)] == ("sancionado", "rut", 1)          # no name: the RUT the act states
    assert partes[(12, 1)] == ("contraparte", "beneficiario", 1)
    assert partes[(12, 15)] == ("cesionario", "proveedor", 0)   # the bank that receives the credits
    assert partes[(10, 13)] == ("funcionario", "beneficiario", 1)
    assert not any(rid == 11 for rid, _ in partes)              # the tax office is not the party of a closure
    assert not any(rid == 14 for rid, _ in partes)              # a list of traffic fines has no actor
    assert conn.execute("select count(*) from acto_partes where principal = 1 group by resolucion_id "
                        "having count(*) > 1").fetchone() is None


def test_traffic_fines_are_never_joined_to_actors():
    sql = facts_job.FACTS_SQL.read_text()
    for name in ("v_actor_actos", "v_actor_actos_personal", "v_actor_resumen", "v_actor_resumen_anual"):
        body = sql[sql.index(f"create view if not exists {name} "):]
        body = body[:body.index(";")]
        assert "multas_transito" not in body and "matricula" not in body, name


# ------------------------------------------------------------------ the views

ACTOR_COLUMNS = ["actor_id", "actor_nombre", "actor_tipo", "actor_ranking"]


def test_views_group_one_company_under_all_its_names(conn):
    for view in ("v_actos", "v_adjudicaciones", "v_multas"):
        columns = [row[1] for row in conn.execute(f"pragma table_info({view})")]
        at = columns.index("actor_id")
        assert columns[at:at + 4] == ACTOR_COLUMNS, view
        later = {"v_actos": ["accion", "motivo", "actor_rut", "efecto", "modifica_a", "id", "cuenta_como_transferencia", "conjunta", "actor_clase", "actor_sigla", "monto_ur", "cita",
                             "anula_y_otorga", "decreto_discrepancia"], "v_adjudicaciones": ["actor_rut", "modifica_a", "n_adjudicatarios", "actor_clase", "actor_sigla", "cita"],
                 "v_multas": ["actor_rut", "n_multas", "reaplica", "grupo", "actor_clase", "cita"]}
        assert columns[at + 4:] == later[view], view                                  # appended later, last
    by_name = dict(conn.execute("select beneficiario_nombre, count(*) from v_actos where tipo_acto = 'reiteracion_gasto' group by 1"))
    assert by_name == {"Bordados Quimera": 1, "Taller Quimera": 1}                  # the split the raw name gives
    by_actor = conn.execute("select actor_ranking, count(distinct actor_id), count(*) from v_actos "
                            "where tipo_acto = 'reiteracion_gasto' and actor_id is not null group by 1").fetchall()
    assert [tuple(row) for row in by_actor] == [(actor_of(conn, 1)["nombre"], 1, 2)]
    pagos = conn.execute("select actor_ranking, count(*) from v_actos where tipo_acto = 'pago' group by 1 order by 1").fetchall()
    assert (act.RANKING_PERSONAS, 1) in [tuple(row) for row in pagos]               # the sole proprietor is not named
    assert conn.execute("select actor_ranking from v_multas where numero = '9/44'").fetchone()[0] == f"RUT {RUT_SUELTO}"


def test_actor_summary_per_group_and_currency(conn):
    quimera = actor_of(conn, 1)["actor_id"]
    rows = {(row["grupo"], row["rol"], row["moneda"]): (row["n_actos"], row["n_con_monto"], row["total"])
            for row in conn.execute("select * from v_actor_resumen where actor_id = ?", (quimera,))}
    assert rows == {("compras", "adjudicatario", "UYU"): (1, 1, 1000.0),
                    ("gasto_observado", "beneficiario", "UYU"): (2, 2, 500.0),
                    ("pagos", "beneficiario", "USD"): (1, 1, 40.0),          # a currency is never added to another
                    ("convenios", "contraparte", None): (1, 0, None)}
    assert conn.execute("select sum(n_actos), sum(total) from v_actor_resumen where actor_rut = ? and moneda = 'UR'",
                        (RUT_HILADOS,)).fetchone()[:] == (2, 50.0)
    years = conn.execute("select anio, sum(n_actos) from v_actor_resumen_anual where actor_id = ? group by 1 order by 1",
                         (quimera,)).fetchall()
    assert [tuple(row) for row in years] == [(2044, 3), (2045, 2)]              # anio is an integer in every view
    for literal in ("2044", "'2044'"):                                           # ... and matches both spellings
        assert conn.execute(f"select sum(n_actos) from v_actor_resumen_anual where actor_id = ? and anio = {literal}",
                            (quimera,)).fetchone()[0] == 3
    banco = conn.execute("select grupo, rol, principal from v_actor_actos where actor_id = ?",
                         (actor_of(conn, 15)["actor_id"],)).fetchall()
    assert [tuple(row) for row in banco] == [("convenios", "cesionario", 0)]


def test_personnel_acts_are_kept_apart(conn):
    employee = actor_of(conn, 13)["actor_id"]
    assert conn.execute("select count(*) from v_actor_actos where actor_id = ?", (employee,)).fetchone()[0] == 0
    assert conn.execute("select count(*) from v_actor_resumen where actor_id = ?", (employee,)).fetchone()[0] == 0
    personal = conn.execute("select tipo_acto, grupo from v_actor_actos_personal where actor_id = ? order by 1", (employee,))
    assert [tuple(row) for row in personal] == [("licencia", "personal"), ("sumario", "personal")]
    assert conn.execute("select count(*) from v_actor_actos where tipo_acto in ('licencia', 'sumario')").fetchone()[0] == 0


# ------------------------------------------------------------------ the tools

def test_everything_about_a_rut_in_one_call(conn):
    r = call_tool("entity_resolutions", {"rut": "21 999999 0013"})
    assert "error" not in r and r["entity"]["valor_norm"] == "BORDADOS QUIMERA SRL" and r["total"] == 5
    actor = r["actor"]
    assert (actor["rut"], actor["tipo"], actor["n_variantes"], actor["actos_total"]) == (RUT_QUIMERA, "empresa", 3, 5)
    assert {(g["grupo"], g["moneda"]): g["total"] for g in actor["resumen"]} == {
        ("compras", "UYU"): 1000.0, ("gasto_observado", "UYU"): 500.0, ("pagos", "USD"): 40.0, ("convenios", None): None}
    assert len(actor["actos"]) == 5 and all(a["source_url"] and a["numero"] for a in actor["actos"])
    assert "personal_omitidos" not in actor
    same = [call_tool("entity_resolutions", args)["actor"]["actor_id"]
            for args in ({"name": "Taller Quimera"}, {"name": RUT_QUIMERA}, {"entity_id": 10}, {"actor_id": actor["actor_id"]})]
    assert same == [actor["actor_id"]] * 4
    related = call_tool("related_entities", {"rut": RUT_QUIMERA})
    assert related["actor"]["actor_id"] == actor["actor_id"] and "actos" not in related["actor"]
    assert not {e["valor_norm"] for e in related["related"]} & {RUT_QUIMERA, "TALLER QUIMERA", "BORDADOS QUIMERA"}


def test_rut_lookup_errors_are_structured(conn):
    assert call_tool("entity_resolutions", {"rut": "123"})["error"]["type"] == "invalid_arguments"
    assert call_tool("entity_resolutions", {"rut": "210000000000"})["error"]["type"] == "not_found"
    assert call_tool("entity_resolutions", {"actor_id": 987654})["error"]["type"] == "not_found"


def test_find_entities_returns_one_row_per_actor(conn):
    found = call_tool("find_entities", {"text": "quimera"})["entities"]
    assert len(found) == 1 and found[0]["resoluciones"] == 5
    assert (found[0]["actor_nombre"], found[0]["actor_tipo"], found[0]["rut"]) == (found[0]["nombre"], "empresa", RUT_QUIMERA)
    by_rut = call_tool("find_entities", {"text": RUT_QUIMERA})["entities"]
    assert by_rut[0]["tipo"] == "rut" and by_rut[0]["actor_id"] == found[0]["actor_id"]
    person = call_tool("find_entities", {"text": "fulano inexistente"})["entities"]
    assert len(person) == 1 and person[0]["actor_tipo"] == "persona_fisica"


def test_personnel_acts_of_a_person_only_when_asked(conn):
    r = call_tool("entity_resolutions", {"name": "Mengana Ficticio"})
    actor = r["actor"]
    assert actor["tipo"] == "persona_fisica" and actor["resumen"] == [] and actor["actos"] == []
    assert actor["personal_omitidos"] == 2 and "personal" not in actor
    assert "sumario" not in json.dumps(actor) and "licencia" not in json.dumps(actor)
    asked = call_tool("entity_resolutions", {"name": "Mengana Ficticio", "incluir_personal": True})["actor"]
    assert {row["tipo_acto"] for row in asked["personal"]["por_tipo"]} == {"licencia", "sumario"}
    assert len(asked["personal"]["actos"]) == 2 and "personal_omitidos" not in asked


def test_no_identity_number_in_tool_results(conn, monkeypatch):
    actor = call_tool("entity_resolutions", {"name": "Mengana Ficticio", "incluir_personal": True})["actor"]
    assert "9.999.999" not in json.dumps(actor) and "99999999" not in json.dumps(actor)      # nothing to mask in it
    monkeypatch.setitem(mcp_server.OPTIONS, "mask_ci", True)                                  # as the HTTP server runs
    for name, args in (("entity_resolutions", {"name": "Mengana Ficticio", "incluir_personal": True}),
                       ("find_entities", {"text": "mengana"}),
                       ("sql_query", {"sql": "select * from actores"}),
                       ("sql_query", {"sql": "select * from v_actor_actos_personal"})):
        text = mcp_server.render_result(name, args)[0]
        assert "9.999.999" not in text and "99999999" not in text, name


def test_schema_describes_the_actor_layer_within_the_size_limit(conn):
    schema = call_tool("describe_schema", {})
    assert {"actores", "actor_entities", "acto_partes"} <= set(schema["tables"])
    assert {"v_actor_actos", "v_actor_actos_personal", "v_actor_resumen", "v_actor_resumen_anual"} <= set(schema["views"])
    assert "actor_ranking" in " ".join(schema["notes"])
    assert "compras" in json.dumps(schema["code_values"]["grupo"]) and "empresa" in json.dumps(schema["code_values"]["actor_tipo"])
    assert len(mcp_server.render_result("describe_schema", {})[0]) < 40_000


def test_tools_work_before_the_jobs_have_built_the_actors(conn):
    """The server can be deployed before `reso aliases` and `reso facts` have run on the file."""
    conn.execute("delete from acto_partes")
    conn.execute("delete from actor_entities")
    conn.execute("delete from actores")
    conn.commit()
    r = call_tool("entity_resolutions", {"name": "Bordados Quimera SRL"})
    assert "error" not in r and r["total"] >= 1 and "actor" not in r
    assert call_tool("find_entities", {"text": "quimera"})["count"] >= 1
    assert call_tool("entity_resolutions", {"rut": RUT_QUIMERA})["entity"]["tipo"] == "rut"
    assert conn.execute("select count(*), count(actor_id) from v_actos").fetchone()[:] == (len(ACTOS), 0)


def test_entity_group_is_the_actor(conn):
    assert set(q.entity_group(conn, 3)) == {1, 2, 3, 10}
    assert q.entity_group(conn, 3)[0] == 1                                  # the display entity first


# ------------------------------------------------------------------ the web explorer

def test_entity_page_shows_the_actor_summary(conn):
    from fastapi.testclient import TestClient

    from pipeline.web import app as webapp

    client = TestClient(webapp.create_app())
    page = client.get("/entidad/3")                              # a variant: the page of the whole actor
    assert page.status_code == 200 and "Actos sobre este actor" in page.text
    assert f"RUT {RUT_QUIMERA}" in page.text and "gasto observado" in page.text and "USD" in page.text
    person = client.get("/entidad/13").text                      # an employee: no table, and no personnel acts
    assert "Actos sobre este actor" not in person and "v_actor_actos_personal" not in person
    assert "9.999.999" not in person and "99999999" not in person
