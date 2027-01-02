"""Findings of the fifteenth graded replay: only suppliers have a place, who the acts are about, what the requests ask for, stages in the
citation, the decree that an act promulgates, whose the mask is, hints with the corrected query. Every name and number is invented."""
import json

import pytest

from pipeline import eval as ev
from pipeline.jobs import facts as job
from pipeline.tools import core, mcp_server
from pipeline.transforms import acto_classifier as ac
from test_run13 import _spending, ask, column
from test_run7 import _insert, conn  # noqa: F401  (conn is a fixture)
from test_security import full, http, remote, served, sql  # noqa: F401  (fixtures)

EXP = "2044-9999-98-00000"


def note(out):
    return out.get("note", "")


# ------------------------------------------------------------------ the ranking: only suppliers have a place

def test_suppliers_come_first_and_the_groups_last(conn):
    _spending(conn)
    for criterio in ("criterio = 'monto' and moneda = 'UYU'", "criterio = 'actos'"):
        rows = ask(f"select fila, puesto_proveedor, actor_nombre, orden from v_ranking_gasto_observado where {criterio} order by orden")["rows"]
        kinds = [row[0] for row in rows]
        assert kinds == sorted(kinds, key=["proveedor", "organismo_publico", "grupo"].index)
        assert [row[1] for row in rows if row[0] == "proveedor"] == list(range(1, kinds.count("proveedor") + 1))
        assert all(row[1] is None for row in rows if row[0] != "proveedor")
        assert [row[3] for row in rows] == list(range(1, len(rows) + 1))
        assert {row[2] for row in rows if row[0] == "grupo"} == {"(sin identificar)", "(unipersonales)", "(personas físicas)"}


def test_the_new_column_counts_suppliers_not_acts(conn):
    _spending(conn)
    out = ask("select actores, n_proveedores_en_fila, n_actos from v_ranking_gasto_observado where criterio = 'monto' and moneda = 'UYU' "
              "and actor_nombre = 'Hilados Inventados SA'")
    assert out["rows"] == [[1, 1, 3]]
    assert "not a supplier" in note(out) and "the acts are n_actos" in note(out)


# ------------------------------------------------------------------ who the acts are about

def _acts(c, acts):
    """(tipo_acto, resultado, efecto, party) of acts 1.."""
    _insert(c, [(f"{4200 + i}/44", f"2044-03-{i:02d}", f"e{i}", "x", "x") for i in range(1, len(acts) + 1)])
    for id_, name, tipo in ((1, "Hilados Inventados SA", "empresa"), (2, "Persona Inventada", "persona_fisica")):
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)", (id_, name.upper(), name))
        c.execute("insert into actores (actor_id, nombre, nombre_norm, nombre_ranking, tipo, posible_persona_fisica, entity_id) values (?,?,?,?,?,?,?)",
                  (id_, name, name.upper(), name, tipo, int(tipo == "persona_fisica"), id_))
        c.execute("insert into actor_entities values (?, ?, 'canonico')", (id_, id_))
    for i, (tipo, resultado, efecto, party) in enumerate(acts, 1):
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, efecto, beneficiario_entity_id, caso_clave, confianza, "
                  "reglas, extractor) values (?, 'INTENDENTE', ?, 'directa', ?, ?, ?, ?, 'alta', '', 't')", (i, tipo, resultado, efecto, party, f"c{i}"))
        if party:
            c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal) values (?, ?, 'beneficiario', 'resumen', 1)", (i, party))
    c.commit()


def test_acts_by_class_of_party_with_those_of_nobody(conn):
    _acts(conn, [("prescripcion", "autoriza", None, 1), ("prescripcion", "no_hace_lugar", None, 1), ("prescripcion", "autoriza", None, 2),
                 ("prescripcion", "autoriza", None, None), ("multa", "sanciona", None, 1), ("licencia", "autoriza", None, 2)])
    rows = ask("select parte, n_actos, n_partes, n_efectivos, n_partes_efectivas, actos_en_total, efectivos_en_total from v_partes_por_tipo "
               "where tipo_acto = 'prescripcion' order by parte")["rows"]
    assert rows == [["empresa", 2, 1, 1, 1, 4, 3], ["persona_fisica", 1, 1, 1, 1, 4, 3], ["sin_parte", 1, 0, 1, 0, 4, 3]]
    assert column("select distinct tipo_acto from v_partes_por_tipo order by 1", "tipo_acto") == ["multa", "prescripcion"]      # no personnel
    out = ask("select resultado, count(*) as n from v_actos where tipo_acto = 'prescripcion' group by 1")
    assert "empresa 1 (1)" in note(out) and "sin_parte 1." in note(out)
    fines = ask("select tipo_acto, resultado, count(*) as n from v_actos group by 1, 2")
    assert "administrative fines applied" in note(fines) and "empresa 1 (1)" in note(fines)
    assert "by class of party" not in note(ask("select count(*) as n from v_multas where actor_id = 1"))


# ------------------------------------------------------------------ acts that annul and grant in the same one

def test_annulled_and_granted_again_is_told_from_only_annulled(conn):
    _acts(conn, [("viabilidad_uso", "deja_sin_efecto", "reemplaza", 1), ("viabilidad_uso", "deja_sin_efecto", "deja_sin_efecto", 1),
                 ("clausura", "deja_sin_efecto", None, 1)])
    assert column("select anula_y_otorga from v_actos order by id", "anula_y_otorga") == [1, 0, 0]
    out = ask("select numero, resumen from v_actos where resultado = 'deja_sin_efecto'")
    assert "(efecto = 'reemplaza'): 4201/44; only annul: 4203/44, 4202/44" in note(out)
    assert "annul" not in note(ask("select numero, efecto from v_actos where resultado = 'deja_sin_efecto'"))


# ------------------------------------------------------------------ the stage of a decree

def test_a_request_carries_its_stage_in_the_citation(conn):
    _insert(conn, [
        ("4101/44", "2044-02-01", EXP + "1", "PROYECTO DE DECRETO. SE REMITE A LA JUNTA DEPARTAMENTAL PARA DESIGNAR CON EL NOMBRE INVENTADO UNA CALLE.-", "RESUELVE: 1.- x"),
        ("4201/44", "2044-04-01", EXP + "1", "PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.001 QUE DESIGNA CON EL NOMBRE INVENTADO UNA CALLE.-", "RESUELVE: 1.- x"),
        ("4102/44", "2044-02-02", EXP + "2", "PROYECTO DE DECRETO. SE REMITE A LA JUNTA DEPARTAMENTAL PARA DESIGNAR CON EL NOMBRE SUPUESTO OTRA CALLE.-", "RESUELVE: 1.- x"),
    ])
    job.run_facts(conn)
    out = ask("select numero, situacion, cita, cita_con_situacion from v_decretos order by numero")
    (_, asked, cita, with_stage), (_, done, _, with_done) = out["rows"]
    assert asked.startswith("solicitud") and done == "promulgada"
    assert with_stage == f"{cita}, {asked}" and with_done.endswith(", promulgada")
    assert "cita_con_situacion" in note(ask("select numero, etapa_alcanzada, cita from v_decretos"))
    assert "cita_con_situacion" not in note(out)


@pytest.mark.parametrize("resumen, visto, resuelve, number, differs", [
    ("99.001", "99.001", "99.001", "99001", None),
    ("99.100", "99.001", "99.001", "99001", "resumen 99100; visto 99001; resuelve 99001"),
    ("99.100", "99.001", "99.200", "99001", "resumen 99100; visto 99001; resuelve 99200"),
    ("99.001", "99.001", "99.200", "99001", "resumen 99001; visto 99001; resuelve 99200"),
    ("99.002", "99.001", "99.001 y promulgar el Decreto N.º 99.002", "99002", None),       # an act about two decrees
])
def test_the_number_of_the_promulgated_decree(resumen, visto, resuelve, number, differs):
    texto = f"VISTO: el Decreto N.º {visto} sancionado por la Junta;\nRESULTANDO: 1º) que x;\nRESUELVE:\n1º.- Promúlgase el Decreto N.º {resuelve}.-"
    assert ac.decreto_promulgado(ac.norm_text(f"PROMULGACIÓN. SE PROMULGA EL DECRETO Nº {resumen}.-"), texto) == (number, differs)


def test_a_disagreement_is_shown_with_the_act(conn):
    _insert(conn, [("4201/44", "2044-04-01", EXP + "1", "PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.100 QUE DESIGNA UNA CALLE.-",
                    "VISTO: el Decreto N.º 99.001 sancionado por la Junta;\nRESUELVE:\n1º.- Promúlgase el Decreto N.º 99.001.-")])
    job.run_facts(conn)
    assert ask("select decreto_numero, decreto_discrepancia from v_actos")["rows"] == [["99001", "resumen 99100; visto 99001; resuelve 99001"]]
    assert ask("select decreto_numero, decreto_discrepancia from v_decretos")["rows"] == [["99001", "resumen 99100; visto 99001; resuelve 99001"]]


# ------------------------------------------------------------------ what the access requests ask for

def _pedido(words):
    return (f"VISTO: la solicitud de acceso a la información pública;\nRESULTANDO: 1º) que el/la peticionante solicita {words};\n"
            "2º) que el Servicio de Multas informa;\nCONSIDERANDO: la ley;\nRESUELVE:\n1º.- Acceder.-")


@pytest.mark.parametrize("words, topic", [
    ("información sobre la cantidad de multas de tránsito", "transito_y_transporte"),
    ("la cantidad de cargos provistos por concurso", "personal_y_cargos"),
    ("el costo de la obra del padrón 990.011", "construccion_y_predios"),        # the spending is of a subject
    ("los gastos del año 2043", "compras_y_presupuesto"),
    ("copia del expediente N.º 2044-9999-98-000001", "un_expediente_o_resolucion"),
    ("a la División Limpieza información sobre contenedores", "ambiente_y_limpieza"),
    ("a la Junta Departamental sobre habilitación de un local", "locales_y_actividades"),
    ("la tipografía que se usa", "otros"),                                       # the office that informs is not the subject
])
def test_the_topic_of_a_request(words, topic):
    assert ac.tema_pedido(_pedido(words)) == topic and topic in ac.TEMAS_PEDIDO


def test_requests_counted_by_topic(conn):
    resumen = "Se accede a la solicitud de acceso a la información pública tramitada por expediente Nº {}.-"
    _insert(conn, [(f"{n}/44/1000", f"2044-03-{n:02d}", EXP + str(n), resumen.format(EXP + str(n)), _pedido(words)) for n, words in
                   ((1, "las multas de tránsito"), (2, "los radares"), (3, "la tipografía"))])
    job.run_facts(conn)
    rows = ask("select puesto, tema_pedido, n_pedidos, n_concedidos, pedidos_en_total, cita from v_acceso_informacion_temas order by puesto")["rows"]
    assert [row[:5] for row in rows] == [[1, "transito_y_transporte", 2, 2, 3], [2, "otros", 1, 1, 3]] and "2/44/1000" in rows[0][5]
    assert "v_acceso_informacion_temas" in note(ask("select resultado, resumen from v_acceso_informacion"))


# ------------------------------------------------------------------ dates, the mask, hints

def test_dates_are_also_given_as_they_are_written(conn):
    _spending(conn)
    assert ask("select numero, fecha from v_actos")["fechas"] == {"fecha": {"desde": "01/02/2044", "hasta": "11/02/2044"}}
    assert ask("select max(fecha) as f from v_actos")["fechas"] == {"f": "11/02/2044"}
    assert "fechas" not in ask("select fecha, count(*) as n from v_actos group by 1")


def test_the_mask_is_said_to_be_of_this_service_once(http):
    out = sql(http, "select texto from resoluciones where numero in ('1/41', '2/41')")
    assert "•••" in json.dumps(out["rows"], ensure_ascii=False) and "THIS service hides" in out["datos_ocultos"]
    assert "datos_ocultos" not in sql(http, "select numero from resoluciones")


def test_the_mask_note_never_pushes_a_result_over_the_limit(served):
    arguments = {"sql": "select texto from resoluciones where numero = '1/41'"}
    size = len(mcp_server.render_result("sql_query", arguments, mcp_server.HttpConfig(str(served), 60_000))[0]) - 60
    text, is_error = mcp_server.render_result("sql_query", arguments, mcp_server.HttpConfig(str(served), size))
    assert not is_error and len(text) <= size and "datos_ocultos" not in text and json.loads(text)["rows"]


def _hint(statement):
    return core.call_tool("sql_query", {"sql": statement})["error"]["hint"]


def test_a_missing_column_names_the_view_that_has_it(conn):
    hint = _hint("select organo_nombre, count(*) from v_multas group by 1")
    assert hint.startswith("organo_nombre is a column of v_actos") and "x.resolucion_id = v_multas.resolucion_id" in hint
    assert "is a column of" not in _hint("select columna_inventada from v_multas")


def test_and_not_comes_back_corrected(conn):
    hint = _hint("select count(*) from resoluciones_fts where resoluciones_fts match 'multa AND NOT \"a AND NOT b\"'")
    assert "Yours, corrected: resoluciones_fts match 'multa NOT \"a AND NOT b\"'" in hint


# ------------------------------------------------------------------ the replay

def test_every_citable_act_counts_past_the_row_limit(conn, monkeypatch):
    _spending(conn)
    monkeypatch.setattr(core, "SQL_MAX_ROWS_HARD", 3)
    case = {"id": "x", "question": "q", "recipe": {"tool": "sql_query", "arguments": {"sql": "select 1 as n"}}, "citable_sql": "select numero from v_actos"}
    truth = ev.run_recipe(case, {})
    assert truth.ok and len(truth.citable) == 11
    assert "citable_sql" in ev.run_recipe({**case, "citable_sql": "select nada from v_actos"}, {}).error


@pytest.mark.parametrize("value, answer, ok", [
    (3060408116.48, "$ 3.060.408.116", True), (3060408116.48, "unos 3.060 millones", True), (3060408116.48, "3.060,4 millones de pesos", True),
    (3060408116.48, "3.061 millones", False), (1573031296.85, "1.573.031.297", True), (871, "871 millones", False), (871, "871 actos", True), (900000000.0, "90 millones", False)])
def test_amounts_rounded_to_millions(value, answer, ok):
    assert ev.amount_present(value, answer) is ok


def test_a_count_given_in_parts_is_accepted(conn):
    case = {"id": "x", "question": "q", "counts": [{"name": "t", "spec": {"column": "n"}, "accept_parts": [
        {"column": "n", "where": {"k": "a"}}, {"column": "n", "where": {"k": "b"}}]}],
        "recipe": {"tool": "sql_query", "arguments": {"sql": "select 'a' as k, 700 as n union all select 'b', 228"}}}
    truth = ev.run_recipe(case, {})
    grades = {text: ev.grade(case, truth, text, {}, {"desde": "2044-01-01", "hasta": "2044-12-31"})["count:t"]["ok"]
              for text in ("928 en total", "700 y 228 formalizadas", "700 transferencias")}
    assert list(grades.values()) == [True, True, False]


def test_a_numbered_group_fails_the_ranking_cases():
    import re
    for case in ev.load_cases():
        if case["id"].startswith(("11-", "11b")):
            lacks = [p for p in case["must_not_contain"] if "sin identificar" in p]
            assert lacks and re.search(lacks[0], "1. Hilados\n2. **(sin identificar)**: 108", re.I)
            assert not re.search(lacks[0], "1. Hilados\n- (sin identificar): 108 actos", re.I)
