"""Findings of the thirteenth graded replay: ready citations, one ranking of observed spending, parts that add up to the total, kinds of
prescribed debt, purposes of the expropriated parcels, hints for guessed columns. Every name, number and amount below is invented."""
import fcntl
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import pytest

from pipeline import eval as ev
from pipeline.chat import prompt
from pipeline.jobs import facts as job
from pipeline.jobs import publish
from pipeline.search import query as q
from pipeline.tools import call_tool, core, public, totals
from test_run7 import _insert, conn  # noqa: F401  (conn is a fixture)
from test_security import full, served  # noqa: F401  (fixtures)

LINK = "https://example.invalid/{}"


def ask(sql):
    out = call_tool("sql_query", {"sql": sql})
    assert "error" not in out, out
    return out


def column(sql, name):
    out = ask(sql)
    return [row[out["columns"].index(name)] for row in out["rows"]]


def cita(n, numero, dia):
    return f"Res. {numero} del {dia} ({LINK.format(n)})"


PARTIES = [  # actor, name, tipo, natural person, sigla
    (1, "Hilados Inventados SA", "empresa", 0, "HISA"), (2, "Tejidos Inventados SRL", "empresa", 0, None),
    (3, "Asociación Imaginaria", "organizacion", 0, None), (4, "Fulana Ficticia", "empresa", 1, None),
    (5, "Mengano Ficticio", "persona_fisica", 1, None), (6, "Ente Imaginario", "organismo_publico", 0, "EI")]


def _spending(c):
    """Expenses 1..n: (party, amount, currency, joint). The seventh is of the parties 1 and 2, 30 and 70; the last has no party."""
    acts = [(1, 100, "UYU", 0), (1, 50, "UYU", 0), (2, 20, "UYU", 0), (3, 90, "UYU", 0), (4, 500, "UYU", 0), (5, 5, "UYU", 0),
            (1, 100, "UYU", 1), (6, 900, "UYU", 0), (2, 7, "USD", 0), (3, None, None, 0), (None, 40, "UYU", 0)]
    _insert(c, [(f"{4100 + i}/44", f"2044-02-{i:02d}", f"e{i}", "x", "x") for i in range(1, len(acts) + 1)])
    for id_, name, tipo, person, sigla in PARTIES:
        c.execute("insert into entities (id, tipo, valor_norm, nombre, posible_persona_fisica) values (?,?,?,?,?)",
                  (id_, "persona" if tipo == "persona_fisica" else "organizacion", name.upper(), name, person))
        c.execute("insert into actores (actor_id, nombre, nombre_norm, nombre_ranking, tipo, rut, posible_persona_fisica, sigla, entity_id) values (?,?,?,?,?,?,?,?,?)",
                  (id_, name, name.upper(), "(personas físicas)" if person else name, tipo, f"21{id_:010d}", person, sigla, id_))
        c.execute("insert into actor_entities values (?, ?, 'canonico')", (id_, id_))
    for i, (party, amount, moneda, joint) in enumerate(acts, 1):
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, monto, moneda, beneficiario_entity_id, caso_clave, "
                  "confianza, reglas, extractor, conjunta) values (?, 'INTENDENTE', 'reiteracion_gasto', 'directa', 'autoriza', ?, ?, ?, ?, 'alta', '', 't', ?)",
                  (i, amount, moneda, party, f"c{i}", joint))
        if party:
            c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal, monto, moneda) values (?,?,'beneficiario','resumen',1,?,?)",
                      (i, party, 30 if joint else None, "UYU" if joint else None))
    c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal, monto, moneda) values (7, 2, 'beneficiario', 'reparto', 0, 70, 'UYU')")
    c.commit()


# ------------------------------------------------------------------ item 1: citations

def test_every_view_with_a_number_and_a_link_has_a_ready_citation(conn):
    views = [row[0] for row in conn.execute("select name from sqlite_master where type = 'view'")]
    with_link = [v for v in views if {"numero", "source_url"} <= {r[1] for r in conn.execute(f"pragma table_info({v})")}]
    assert len(with_link) > 12
    for view in with_link:
        assert "cita" in {r[1] for r in conn.execute(f"pragma table_info({view})")}, view


def test_the_citation_is_of_the_row(conn):
    _spending(conn)
    assert column("select cita from v_actos where numero = '4101/44'", "cita") == [cita(1, "4101/44", "01/02/2044")]
    assert column("select cita from v_casos where caso_clave = 'c2'", "cita") == [cita(2, "4102/44", "02/02/2044")]
    # the largest act of a row that adds several; none for a natural person
    rows = ask("select actor_nombre, cita, mayor from v_actor_resumen where moneda = 'UYU' and grupo = 'gasto_observado'")["rows"]
    found = {row[0]: row[1:] for row in rows}
    assert found["Hilados Inventados SA"] == [cita(1, "4101/44", "01/02/2044"), 100]
    assert found["Mengano Ficticio"][0] is None and found["Fulana Ficticia"][0] is None


def test_numbers_selected_without_their_citation_get_it(conn):
    _spending(conn)
    assert ask("select numero, fecha from v_actos where numero in ('4101/44', '4102/44')")["citas"] == {
        "4101/44": cita(1, "4101/44", "01/02/2044"), "4102/44": cita(2, "4102/44", "02/02/2044")}
    assert "citas" not in ask("select numero, cita from v_actos") and "citas" not in ask("select count(*) from v_actos")
    conn.execute("insert into raw_documents (unid, source_url) values ('z', 'u')")
    conn.execute("insert into resoluciones (unid, numero, fecha, resumen, texto, payload_hash, source_url) values ('z', '4101/44', '2044-05-01', 'other', 'x', 'z', ?)",
                 (LINK.format(99),))
    conn.commit()
    assert "4101/44" not in ask("select numero from v_actos where numero = '4101/44'").get("citas", {})       # two resolutions have it: which one?
    out = ask(f"select numero, source_url from resoluciones where source_url = '{LINK.format(99)}' or numero = '4101/44' and fecha < '2044-03-01'")
    assert "4101/44" not in out.get("citas", {})                                    # both are in the rows
    out = ask("select numero, source_url from v_actos where numero = '4101/44' and fecha < '2044-03-01'")
    assert out["citas"]["4101/44"].endswith("/1)")


def test_citations_of_numbers_without_zeros_and_not_of_dates(conn):
    _insert(conn, [("0469/44", "2044-02-01", "e", "Se modifica la Res. 0470/44 del 02/02/2044", "x"), ("0470/44", "2044-02-02", "e", "x", "x")])
    out = ask("select '469/44' as resolucion_impugnada, '05/03/2044' as dia")
    assert out["citas"] == {"469/44": cita(1, "0469/44", "01/02/2044")}
    assert "0470/44" in ask("select numero, resumen from resoluciones order by id")["citas"]                 # named in a text is not cited


def test_the_rows_of_the_tools_carry_it(conn):
    _spending(conn)
    actor = call_tool("entity_resolutions", {"actor_id": 1})["actor"]
    assert actor["actos"][0]["cita"].startswith("Res. 41") and all("cita" in row for row in actor["mayores"])
    assert call_tool("get_resolucion", {"numero_or_id": "4103/44"})["cita"] == cita(3, "4103/44", "03/02/2044")


def test_the_largest_acts_of_an_actor_are_numbered(conn):
    _spending(conn)
    assert [(row["puesto"], row["monto"]) for row in q.actor_largest(conn, 1)] == [(1, 100), (2, 50), (3, 30)]
    assert len(q.actor_largest(conn, 1, 2)) == 2


# ------------------------------------------------------------------ item 2: the ranking

def test_one_ranking_with_classes_places_and_joint_expenses(conn):
    _spending(conn)
    rows = [dict(row) for row in conn.execute("select * from v_ranking_gasto_observado where criterio = 'monto' and moneda = 'UYU'")]
    by = {row["actor_nombre"]: row for row in rows}
    assert {name: row["total"] for name, row in by.items()} == {
        "Hilados Inventados SA": 180, "Tejidos Inventados SRL": 90, "Asociación Imaginaria": 90, "(unipersonales)": 500, "(personas físicas)": 5,
        "Ente Imaginario": 900, "(sin identificar)": 40}
    assert sum(row["total"] for row in rows) == conn.execute("select sum(monto) from v_actos where moneda = 'UYU'").fetchone()[0]
    assert [row["actor_nombre"] for row in sorted((r for r in rows if r["puesto_proveedor"]), key=lambda r: r["puesto_proveedor"])] == [
        "Hilados Inventados SA", "Asociación Imaginaria", "Tejidos Inventados SRL"]
    assert {row["n_proveedores"] for row in rows} == {3}
    first = by["Hilados Inventados SA"]
    assert (first["puesto"], first["n_en_clase"], first["n_actos"], first["n_conjuntas"], first["actor_sigla"], first["mayor"]) == (1, 2, 3, 1, "HISA", 100)
    assert first["cita"] == cita(1, "4101/44", "01/02/2044") and first["citas"].count("Res. ") == 3
    assert by["Ente Imaginario"]["puesto"] == 1 and by["Ente Imaginario"]["puesto_proveedor"] is None


def test_natural_persons_have_no_name_rut_place_or_citation(conn):
    _spending(conn)
    for row in conn.execute("select * from v_ranking_gasto_observado where actor_clase in ('persona_fisica', 'unipersonal', 'sin_identificar')"):
        assert row["actor_nombre"].startswith("(")
        assert [row[c] for c in ("actor_rut", "actor_id", "actor_sigla", "puesto", "puesto_proveedor", "cita", "citas")] == [None] * 7


def test_the_ranking_by_number_has_the_acts_without_amount(conn):
    _spending(conn)
    found = dict(conn.execute("select actor_nombre, n_actos from v_ranking_gasto_observado where criterio = 'actos'"))
    assert found["Asociación Imaginaria"] == 2 and found["Tejidos Inventados SRL"] == 3 and found["(sin identificar)"] == 1
    assert "criterio" in ask("select * from v_ranking_gasto_observado")["note"]


# ------------------------------------------------------------------ item 3: lists and sums

def test_what_is_left_after_the_first_rows():
    c = sqlite3.connect(":memory:")
    c.execute("create table t (a text, b text)")
    c.executemany("insert into t values (?, ?)", [(f"o{i}", "x") for i in range(8) for _ in range(20 - 2 * i)] + [("o0", "y")])
    statement = "select a, count(*) as n from t where b = 'x' group by 1 order by n desc"
    out = totals.of_result(c, statement, None, ["a", "n"], [list(r) for r in c.execute(statement)], 0.01, 5)
    assert out["resto_de_la_lista"]["3"] == 14 + 12 + 10 + 8 + 6 and out["resto_de_la_lista"]["7"] == 6 and "8" not in out["resto_de_la_lista"]
    statement = "select b, a, count(*) as n from t group by 1, 2 order by n desc"
    out = totals.of_result(c, statement, None, ["b", "a", "n"], [list(r) for r in c.execute(statement)], 0.01, 5)
    assert out["resto_de_la_lista"]["b = x"]["4"] == 12 + 10 + 8 + 6 and "b = y" not in out["resto_de_la_lista"]
    statement = "select a, count(*) as n from t group by 1 order by 1 desc"          # not in order of the figure
    assert "resto_de_la_lista" not in totals.of_result(c, statement, None, ["a", "n"], [list(r) for r in c.execute(statement)], 0.01, 5)


def test_transfers_without_the_filter_are_told():
    def notes(sql):
        return " ".join(core._reading_notes(sql, [["taxi", 1]]))

    base = "select subtipo, count(*) from v_actos where tipo_acto = 'permiso_transporte' and accion in ('transferencia', 'revocacion')"
    assert "cuenta_como_transferencia = 1" in notes(base) and "cuenta_como_transferencia" not in notes(base.replace("accion in", "cuenta_como_transferencia = 1 and accion in"))


def test_each_phrase_has_its_own_count(conn):
    _insert(conn, [("4101/44", "2044-02-01", "e", "a", "designar con el nombre"), ("4102/44", "2044-02-02", "e", "a", "nomenclatura de calles"),
                   ("4103/44", "2044-02-03", "e", "a", "designar con el nombre y nomenclatura")])
    out = call_tool("count_resoluciones", {"query": '"designar con el nombre" OR nomenclatura', "match": "raw"})
    assert len(call_tool("count_resoluciones", {"query": '"designar con el nombre" nomenclatura', "match": "any"})["por_frase"]) == 2
    assert out["total"] == 3 and [row["count"] for row in out["por_frase"]] == [2, 2] and "por_frase" in out["meaning"]
    assert "por_frase" not in call_tool("count_resoluciones", {"query": '"designar con el nombre"', "match": "raw"})


@pytest.mark.parametrize("expr, parts", [
    ('"a"OR"b"', ['"a"', '"b"']), ('"a OR b" OR c', ['"a OR b"', "c"]), ("(a OR b) AND c", []), ("resumen:(a OR (b AND c))", ["resumen:(a)", "resumen:((b AND c))"]),
    ("(a) OR (b)", ["(a)", "(b)"]), ("a or b", []), ("a OR", []), ("(a OR b)", ["a", "b"]), ("{resumen tema}: (a OR b)", ["{resumen tema}: (a)", "{resumen tema}: (b)"]),
])
def test_alternatives_of_a_search_expression(expr, parts):
    assert core._or_parts(expr) == parts


def test_the_latest_decrees_are_numbered(conn):
    _insert(conn, [(f"{n}/44", fecha, f"e{n}", "x", "x") for n, fecha in ((4101, "2044-02-01"), (4109, "2044-02-03"), (4110, "2044-02-03"))])
    for i in (1, 2, 3):
        conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                     "values (?, 'INTENDENTE', 'multa', 'proyecto_decreto', 'remite_junta', ?, 'alta', '', 't')", (i, f"c{i}"))
    conn.commit()
    assert column("select numero from v_decretos order by orden_reciente", "numero") == ["4110/44", "4109/44", "4101/44"]


# ------------------------------------------------------------------ item 4: the breakdown of what was asked

def _typed(c, tipo, rows):
    _insert(c, [(f"{4100 + i}/44", f"2044-02-{i:02d}", f"e{i}", resumen, "x") for i, (resumen, _) in enumerate(rows, 1)])
    for i, (_, resultado) in enumerate(rows, 1):
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                  "values (?, 'INTENDENTE', ?, 'directa', ?, ?, 'alta', '', 't')", (i, tipo, resultado, f"c{i}"))
    c.commit()


def test_prescribed_debts_by_kind(conn):
    _typed(conn, "prescripcion", [("Prescripción de patente de rodados y multas", "autoriza"), ("Prescripción de patente", "no_hace_lugar"),
                                  ("Prescripción de tarifa de saneamiento", "autoriza"), ("Prescripción", "autoriza")])
    rows = [tuple(row) for row in conn.execute("select puesto, deuda, n_actos, n_declaradas, n_rechazadas, actos_en_total from v_prescripciones_deuda")]
    assert rows[0] == (1, "patente_rodados", 2, 1, 1, 4) and {row[1]: row[2] for row in rows[1:]} == {"multas": 1, "tarifa_saneamiento": 1, "otra_o_no_indicada": 1}
    assert "never add" in ask("select * from v_prescripciones_deuda")["note"]


def test_parcels_by_purpose(conn):
    _typed(conn, "expropiacion", [("x", "autoriza")] * 3)
    for i, destino, padrones in ((1, "cartera de tierras", (101, 102)), (2, "cartera de tierras", (102,)), (3, "espacio libre", (103,))):
        conn.execute("update actos set subtipo = 'designacion' where resolucion_id = ?", (i,))
        for padron in padrones:
            conn.execute("insert or ignore into entities (id, tipo, valor_norm, nombre) values (?, 'padron', ?, ?)", (padron, str(padron), str(padron)))
    columns = [row[1] for row in conn.execute("pragma table_info(v_expropiaciones_destinos)")]
    assert columns == ["puesto", "destino", "n_padrones", "padrones", "n_casos", "n_casos_en_junta", "numeros", "cita"]
    conn.execute("drop view v_expropiaciones_destinos")
    conn.execute("drop view v_expropiaciones_padrones")
    conn.execute("create table v_expropiaciones_padrones (tramite, destino, padron, caso_clave, numero, etapa_alcanzada, fecha, cita)")
    conn.executemany("insert into v_expropiaciones_padrones values ('designacion', ?, ?, ?, ?, 'directa', ?, ?)", [
        ("cartera de tierras", "101", "a", "1/44", "2044-01-01", "A"), ("cartera de tierras", "102", "a", "1/44", "2044-01-01", "A"),
        ("cartera de tierras", "102", "b", "2/44", "2044-02-01", "B"), ("obras: saneamiento x", "103", "c", "3/44", "2044-01-01", "C"),
        ("obras: otro saneamiento", "104", "d", "4/44", "2044-01-01", "D"), (None, "105", "e", "5/44", "2044-01-01", "E")])
    sql = job.FACTS_SQL.read_text()
    body = sql[sql.index("create view if not exists v_expropiaciones_destinos"):]
    conn.execute(body[:body.index(";")])
    rows = [tuple(row) for row in conn.execute("select puesto, destino, n_padrones, n_casos, cita from v_expropiaciones_destinos")]
    assert rows[:2] == [(1, "cartera de tierras", 2, 2, "B"), (2, "obras de saneamiento y drenaje pluvial", 2, 2, "D")] and rows[2][1] == "(no indica)"


# ------------------------------------------------------------------ items 5 and 6: columns and hints

def test_guessed_columns_exist_or_are_named(conn):
    _spending(conn)
    for view in ("v_actos", "v_actor_actos", "v_multas"):
        ask(f"select monto_ur from {view} limit 1")
    for view in ("v_multas_ranking_anual", "v_multas_ranking_mensual"):
        ask(f"select regimen from {view} limit 1")
    for sql in ("select r.id, numero from v_actos", "select r.id from v_actos a"):
        assert "resolucion_id" in call_tool("sql_query", {"sql": sql})["error"]["hint"], sql


def test_amounts_in_ur_have_their_column(conn):
    _spending(conn)
    conn.execute("update actos set moneda = 'UR', monto = 12 where resolucion_id = 1")
    conn.commit()
    assert column("select monto_ur from v_actos where resolucion_id in (1, 2) order by 1 desc", "monto_ur") == [12, None]
    assert column("select monto_ur from v_actor_actos where resolucion_id = 1", "monto_ur") == [12]


def test_where_an_act_is_filed_is_not_who_signs_it():
    assert "organo_nombre" in core._filed_note(["numero", "departamento"], [["4101/44", "OFICINA INVENTADA"]])
    assert core._filed_note(["departamento", "cita"], [["x", cita(1, "4101/44", "01/02/2044")]]) and core._filed_note(["departamento", "cita"], [["x", cita(1, "41/44/1000", "01/02/2044")]]) is None
    assert core._filed_note(["numero", "departamento", "organo_nombre"], [["4101/44", "x", "y"]]) is None
    assert core._filed_note(["departamento", "n"], [["x", 3]]) is None and core._filed_note(["numero", "departamento"], [["41/44/1000", "x"]]) is None


def test_grounds_and_departures_can_be_counted(conn):
    _insert(conn, [("4101/44", "2044-02-01", "e1", "x", "destinado a viviendas de interés social, Ley 18.795"), ("4102/44", "2044-02-02", "e2", "x", "Montevideo Más Cerca"),
                   ("4103/44", "2044-02-03", "e3", "x", "interés social")])
    for i, (pct, notes) in enumerate([(100, "retiro, FOS"), (50, None), (None, "estacionamiento")], 1):
        conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                     "values (?, 'INTENDENTE', 'excepcion_urbanistica', 'directa', 'autoriza', ?, 'alta', '', 't')", (i, f"c{i}"))
        conn.execute("insert into acto_urbanismo (resolucion_id, exoneracion_pct, notes) values (?, ?, ?)", (i, pct, notes))
    conn.commit()
    rows = [tuple(row) for row in conn.execute("select exoneracion_motivo, notes, aparta_retiro, aparta_fos, aparta_estacionamiento, sin_detalle "
                                               "from v_excepciones_urbanisticas order by numero")]
    assert rows == [("vivienda_interes_social", "retiro, FOS", 1, 1, 0, 0), ("montevideo_mas_cerca", None, 0, 0, 0, 1), (None, "estacionamiento", 0, 0, 1, 0)]


# ------------------------------------------------------------------ publishing while another publish runs

def test_publish_waits_for_the_other_one(full, monkeypatch):
    monkeypatch.setattr(publish, "LOCK_POLL_SECONDS", 0.05)
    target = public.serve_db_path()
    cache = full.parent / ".serve-vectors.db"
    with open(cache.with_name(".publish.lock"), "w") as other:
        fcntl.flock(other, fcntl.LOCK_EX)
        with pytest.raises(publish.PublishError, match="another"):
            publish.build(full, target, publish.load_key(), processes=1)
        started = time.monotonic()
        with pytest.raises(publish.PublishError, match="another"):
            publish.build(full, target, publish.load_key(), processes=1, wait=0.2)
        assert time.monotonic() - started >= 0.2
        timer = threading.Timer(0.3, lambda: fcntl.flock(other, fcntl.LOCK_UN))
        timer.start()
        publish.build(full, target, publish.load_key(), processes=1, wait=30)
        timer.join()
    assert target.exists()


def test_the_loop_waits_too():
    script = (Path(__file__).parents[1] / "scripts/backfill.sh").read_text()
    assert "stage publish --wait" in script


# ------------------------------------------------------------------ what the bot reads

def test_the_instructions_fit_and_copy_the_citation():
    text, _ = prompt.load_instructions()
    assert len(text) <= 41_550 and "copying its `cita`" in text
    assert not re.search(r"Format: `Res\.", text)


def test_the_cases_ask_for_the_list_and_the_counts():
    cases = {case["id"][:3].rstrip("-"): case for case in ev.load_cases()}
    assert "v_expropiaciones_padrones" in json.dumps(cases["05"]["amounts_sql"]) and "v_prescripciones_deuda" in json.dumps(cases["09"]["amounts_sql"])
    assert "v_ranking_gasto_observado" in json.dumps(cases["11b"]["recipe"])
