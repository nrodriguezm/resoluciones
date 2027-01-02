"""Findings of the twelfth graded replay: the breakdown of a part, sole proprietors inside 'empresa', short names of companies, office
names, numbers before the period covered, links of cited resolutions. Every name, number and amount below is invented."""
import json
import random
import re
import sqlite3
import time
from pathlib import Path

import pytest

from pipeline import eval as ev
from pipeline.jobs import facts as job
from pipeline.tools import call_tool, core, totals
from pipeline.transforms import actores as act
from test_run7 import _insert, conn  # noqa: F401  (conn is a fixture)

ETAPAS, RESULTADOS = ("promulgacion", "directa", "delegada", "proyecto_decreto"), ("autoriza", "modifica", "remite_junta")


def of(c, statement, seconds=0.01, params=None):
    cur = c.execute(statement, params or [])
    return totals.of_result(c, statement, params, [d[0] for d in cur.description], [list(r) for r in cur], seconds, 5)


@pytest.fixture
def casos():
    """One table with the columns of the run's queries. A case (caso) can be in several rows."""
    rnd = random.Random(12)
    c = sqlite3.connect(":memory:")
    c.execute("create table t (anio int, tipo_acto text, tipo text, etapa text, resultado text, accion text, motivo text, caso int, altura int)")
    c.executemany("insert into t values (?,?,?,?,?,?,?,?,?)", [
        (rnd.randint(2041, 2044), rnd.choice(("clausura", "otros")), rnd.choice(("a", "b", "c", None)), rnd.choice(ETAPAS), rnd.choice(RESULTADOS),
         rnd.choice(("clausura", "clausura", "levantamiento")), rnd.choice(("ruidos", "habilitacion", None)), rnd.randint(1, 150), rnd.randint(0, 1))
        for _ in range(400)])
    return c


# case 02, case 08 and case 14, as the bot asked them: the statement, the key of the breakdown it gave, and the part it gave it of
SHAPES = [
    ("select tipo, etapa, resultado, count(*) as n, sum(altura) as altura from t group by 1,2,3 order by n desc", "etapa", "resultado", "autoriza"),
    ("select coalesce(tipo,'(no indica)') as tributo, etapa, resultado, count(*) as casos from t group by 1,2,3 order by casos desc", "etapa", "resultado", "autoriza"),
    ("select anio, accion, tipo, motivo, count(*) as n from t where tipo_acto = 'clausura' group by 1,2,3,4 order by 1, n desc", "anio", "accion", "clausura"),
]


@pytest.mark.parametrize("statement, by, part, value", SHAPES)
def test_the_breakdown_of_one_value_is_returned(casos, statement, by, part, value):
    out = of(casos, statement)
    where = "tipo_acto = 'clausura' and " if "where" in statement else ""
    truth = {str(k): n for k, n in casos.execute(f"select {by}, count(*) from t where {where}{part} = '{value}' group by 1")}
    subtotals, crossed = out["subtotales_de_la_consulta"], out["subtotales_cruzados"]
    figure = crossed["figura"]
    whole = next(row for row in subtotals[part] if row[part] == value)
    found = crossed.get(f"{part} × {by}", {}).get(value) or {
        k: line[value] for k, line in crossed[f"{by} × {part}"].items() if value in line}
    assert found == truth and sum(found.values()) == whole[figure]
    # the subtotal of the other key is of every row of the query: what the bot gave as the breakdown of the part
    assert sum(row[figure] for row in subtotals[by]) == out["totales_de_la_consulta"][0][figure] > whole[figure]
    assert "covers the WHOLE query" in out["note"] and "subtotales_cruzados" in out["note"]


def test_every_subtotal_has_the_filters_of_the_query_and_adds_up(casos):
    """Property: for many shapes, each list and each pair is what the same WHERE gives with fewer keys."""
    rnd = random.Random(7)
    keys = ("anio", "tipo", "etapa", "resultado", "accion", "motivo")
    filters = ("", "where resultado = 'autoriza'", "where tipo is not null and anio >= 2042", "where etapa in ('directa', 'delegada') or altura = 1",
               "where caso in (select caso from t where accion = 'levantamiento')")
    crossed = overlapping = 0
    for _ in range(120):
        chosen, where = rnd.sample(keys, rnd.randint(2, 4)), rnd.choice(filters)
        numbers = ", ".join(str(i + 1) for i in range(len(chosen)))
        out = of(casos, f"select {', '.join(chosen)}, count(*) as n, count(distinct caso) as casos from t {where} group by {numbers}")
        total = out["totales_de_la_consulta"][0]
        assert (total["n"], total["casos"]) == casos.execute(f"select count(*), count(distinct caso) from t {where}").fetchone()
        for key, lines in out.get("subtotales_de_la_consulta", {}).items():
            truth = {k: (n, d) for k, n, d in casos.execute(f"select {key}, count(*), count(distinct caso) from t {where} group by 1")}
            assert {line[key]: (line["n"], line["casos"]) for line in lines} == truth
            assert sum(line["n"] for line in lines) == total["n"]
            if sum(line["casos"] for line in lines) != total["casos"]:
                overlapping += 1
                assert "casos: counted once" in out["note"]
        for pair, lines in out.get("subtotales_cruzados", {}).items():
            if pair == "figura":
                continue
            one, other = pair.split(totals.CROSS)
            truth = {(totals._label(a), totals._label(b)): n
                     for a, b, n in casos.execute(f"select {one}, {other}, count(*) from t {where} group by 1, 2")}
            assert {(a, b): n for a, line in lines.items() for b, n in line.items()} == truth
            crossed += 1
    assert crossed > 50 and overlapping > 50


def test_two_keys_point_to_the_rows_and_a_slow_query_has_no_distinct_subtotal(casos):
    statement = "select etapa, resultado, count(*) as n, count(distinct caso) as casos from t group by 1, 2"
    out = of(casos, statement)
    assert "subtotales_cruzados" not in out and "is in rows" in out["note"]
    slow = of(casos, statement, seconds=3)
    assert all("casos" not in line for line in slow["subtotales_de_la_consulta"]["etapa"])


def test_the_parameters_keep_their_place(casos):
    out = of(casos, "select anio, etapa, resultado, count(distinct caso) as casos from t where accion = ? group by 1, 2, 3", params=["clausura"])
    truth = dict(casos.execute("select etapa, count(distinct caso) from t where accion = 'clausura' group by 1").fetchall())
    assert {line["etapa"]: line["casos"] for line in out["subtotales_de_la_consulta"]["etapa"]} == truth


def test_pairs_that_do_not_fit_are_left_out_and_the_note_does_not_name_them(casos):
    statement = SHAPES[0][0]
    cur = casos.execute(statement)
    result = {"query_ms": 1.0, "columns": [d[0] for d in cur.description], "rows": [list(r) for r in cur]}
    core._add_totals(casos, result, statement, None, 5, 1250)
    assert "subtotales_de_la_consulta" in result and "subtotales_cruzados" not in result
    assert "WHOLE query" in result["note"] and "subtotales_cruzados" not in result["note"]


@pytest.fixture
def montos(casos):
    casos.execute("create table m (tipo text, otro text, moneda text, monto real, altura int)")
    casos.executemany("insert into m values (?,?,?,?,?)", [
        (t, o, mon, 0.4 + n, n % 2) for n, (t, o, mon) in enumerate((t, o, mon) for t in "abc" for o in "xyz" for mon in ("UYU", "USD"))])
    return casos


@pytest.mark.parametrize("statement", [
    "select tipo, sum(moneda = 'UYU') as pesos, sum(monto) as s from m group by 1",
    "select tipo, sum(monto) as s from m where (moneda = 'UYU') = 0 group by 1",
    "select tipo, sum(monto) as s from m where tipo in (select tipo from m where moneda = 'UYU') group by 1",
    "select a.tipo, sum(a.monto) as s from m a left join t b on b.tipo = a.tipo and a.moneda = 'UYU' group by 1",
    "with x as (select tipo, monto as importe from m) select tipo, sum(importe) as s from x group by 1",
    """select "tipo", "moneda", sum(monto) as s from m group by "tipo\"""",
])
def test_currencies_are_never_added(montos, statement):
    assert all("s" not in line for line in of(montos, statement).get("totales_de_la_consulta", []))


@pytest.mark.parametrize("statement", [
    "select tipo, sum(monto) as s from m where moneda = 'UYU' group by 1",
    "select tipo, sum(monto) as s from m where altura >= 0 and moneda = 'UYU' group by 1",
    "with x as (select tipo, monto from m where moneda = 'UYU') select tipo, sum(monto) as s from x group by 1",
    "select tipo, sum(monto) as s from (select tipo, monto from m where moneda = 'UYU') group by 1",
])
def test_one_currency_is_added(montos, statement):
    truth = montos.execute("select sum(monto) from m where moneda = 'UYU'").fetchone()[0]
    assert of(montos, statement)["totales_de_la_consulta"][0]["s"] == pytest.approx(truth)


def test_a_column_that_is_not_grouped_is_no_key(montos):
    c = montos
    out = of(c, "select a.tipo as ta, b.tipo as tb, a.etapa, count(*) as n from t a join t b on a.caso = b.caso group by a.tipo, a.etapa")
    assert set(out["subtotales_de_la_consulta"]) == {"ta", "etapa"}
    out = of(c, "select etapa as tipo, resultado, count(*) as n from t group by tipo, resultado")            # it groups by t.tipo
    assert set(out.get("subtotales_de_la_consulta", {})) <= {"resultado"}
    out = of(c, "select coalesce(tipo, '(sin)') as tipo, resultado, count(*) as n from t group by tipo, resultado")
    assert {line["tipo"]: line["n"] for line in out["subtotales_de_la_consulta"]["tipo"]} == dict(
        c.execute("select coalesce(tipo, '(sin)'), count(*) from t group by 1").fetchall())
    out = of(c, "select upper(etapa) as paso, resultado, count(*) as n from t group by paso, resultado")       # an alias
    assert set(out["subtotales_de_la_consulta"]) == {"paso", "resultado"}


def test_expressions_that_are_easy_to_misread(montos):
    c = montos
    for key in ("'1' - altura", "(altura) isnull", "(altura) notnull"):
        out = of(c, f"select {key}, etapa, count(distinct caso) as casos from t group by 1, 2")
        name = next(iter(out["subtotales_de_la_consulta"]), None) if "subtotales_de_la_consulta" in out else None
        truth = dict(c.execute(f"select {key}, count(distinct caso) from t group by 1").fetchall())
        if name and name != "etapa":
            assert {line[name]: line["casos"] for line in out["subtotales_de_la_consulta"][name]} == truth
    assert of(c, "select tipo collate nocase as k, etapa, count(*) as n from t group by 1, 2") == {}
    assert of(c, "select tipo, min(altura, 1) as m from t group by 1") == {}                                  # not an aggregate
    assert of(c, "select tipo, case when count(*) > 200 then x'01' else 0 end as v from t group by 1") == {}
    out = of(c, "select tipo, round(sum(monto), 0) as s from m where moneda = 'UYU' group by 1")
    assert out["totales_de_la_consulta"] == [{"s": c.execute("select round(sum(monto), 0) from m where moneda = 'UYU'").fetchone()[0]}]
    named = "select coalesce(tipo, :a) as k, etapa, count(distinct case when accion = :b then caso end) as c from t group by 1, 2"
    truth = dict(c.execute("select coalesce(tipo, '(sin)'), count(distinct case when accion = 'clausura' then caso end) from t group by 1").fetchall())
    out = of(c, named, params={"a": "(sin)", "b": "clausura"})
    assert {line["k"]: line["c"] for line in out["subtotales_de_la_consulta"]["k"]} == truth


def test_an_unclosed_comment_does_not_take_long():
    started = time.perf_counter()
    for text in ("/* " * 16000, "[" * 50000, "'" * 49999, '"' * 49999):
        assert totals._unquoted(text).strip() == ""
    assert time.perf_counter() - started < 1


# ------------------------------------------------------------------ actors

def _acts(c):
    """Three observed expenses, of a company, a sole proprietor and an association, and a resolution of an office."""
    _insert(c, [(f"410{n}/44", f"2044-02-0{n}", f"2044-9999-98-00000{n}", "x", "x") for n in (1, 2, 3)]
            + [("77/44/4000", "2044-03-01", "2044-9999-98-000009", "x", "x")])
    job.ensure_schema(c)
    for i, (nombre, tipo, flag, sigla) in enumerate((("Hilados Inventados Ficticios SA", "empresa", 0, "HIFSA"), ("Fulano Ficticio", "empresa", 1, None),
                                                     ("Asociación Imaginaria", "organizacion", 0, None)), 1):
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)", (i, nombre.upper(), nombre))
        c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, posible_persona_fisica, nombre_ranking, entity_id, sigla) values (?,?,?,?,?,?,?,?)",
                  (i, tipo, nombre, nombre.upper(), flag, "(personas físicas)" if flag else nombre, i, sigla))
        c.execute("insert into actor_entities values (?, ?, 'canonico')", (i, i))
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, monto, moneda, caso_clave, confianza, reglas, extractor, conjunta) "
                  "values (?, 'INTENDENTE', 'reiteracion_gasto', 'directa', 'autoriza', ?, 'UYU', ?, 'alta', '', 't', 0)", (i, 100 * i, f"c{i}"))
        c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal) values (?, ?, 'beneficiario', 'beneficiario', 1)", (i, i))
    c.commit()


def ask(statement):
    out = call_tool("sql_query", {"sql": statement})
    assert "error" not in out, out
    return out


def test_sole_proprietors_are_told_from_companies(conn):
    _acts(conn)
    out = ask("select actor_tipo, count(*) as n from v_actos where tipo_acto = 'reiteracion_gasto' group by 1")
    assert dict(out["rows"]) == {"empresa": 2, "organizacion": 1}
    assert dict(out["por_actor_clase"]["rows"]) == {"empresa": 1, "unipersonal": 1, "organizacion": 1}
    assert out["por_actor_clase"]["columns"] == ["actor_clase", "n"] and "unipersonal" in out["note"]
    for other in ("select actor_clase, count(*) as n from v_actos group by 1",
                  "select actor_tipo, count(*) as n from v_actos where 'empresa' = actor_tipo or numero > '' group by 1",
                  "select actor_tipo, count(*) as n from v_actos where lower(actor_tipo) <> 'x' group by 1",
                  "select actor_tipo, count(*) as n from v_actos group by 1 limit 2",
                  "select actor_tipo, case when substr(actor_tipo, 1, 1) = 'u' then x'01' else 'ok' end as v, count(*) as n from v_actos group by 1"):
        assert "por_actor_clase" not in ask(other), other
    out = ask("select actor_ranking, count(*) as n from v_actos where actor_tipo = 'empresa' group by 1")
    assert "INSIDE actor_tipo = 'empresa'" in out["note"] and "leaves out organizations" in out["note"]


def test_a_ranking_has_the_organizations_and_the_short_name(conn):
    _acts(conn)
    for view in ("v_actor_actos", "v_actor_resumen", "v_actor_resumen_anual"):
        rows = ask(f"select actor_nombre, actor_sigla, actor_clase from {view} where actor_clase in ('empresa', 'organizacion') order by 1")["rows"]
        assert rows == [["Asociación Imaginaria", None, "organizacion"], ["Hilados Inventados Ficticios SA", "HIFSA", "empresa"]]
    assert call_tool("entity_resolutions", {"name": "Hilados Inventados Ficticios SA"})["actor"]["sigla"] == "HIFSA"


@pytest.mark.parametrize("nombre, formas, sigla", [
    ("COMPANIA INVENTADA DE TRANSPORTES SA", [("CITSA", 3), ("CIT SA", 9), ("COMPANIA INVENTADA", 20)], "CIT"),   # the most used
    ("HILADOS INVENTADOS SA", [("TEJIDOS", 5), ("HILADOS", 5), ("HILADOSINVENTADOS", 1), ("HX", 4)], None),     # a word, another name, a run-on
    ("ADMINISTRACION NACIONAL DE USINAS", [("UTE", 2)], "UTE"),                                                   # a known public acronym
    ("FICTICIA SA", [("FSA", 2)], None),
])
def test_a_short_name_is_one_the_resolutions_use(nombre, formas, sigla):
    assert act.sigla(nombre, formas) == sigla


def test_a_joint_expense_is_said_to_be_included(conn):
    _acts(conn)
    assert "INCLUDED in every count" in ask("select moneda, sum(conjunta = 1) as conjuntas, count(*) as n from v_actos group by 1")["note"]
    assert "INCLUDED" in core._VIEW_NOTES["v_actos"]


def test_the_ranking_of_observed_spending_splits_a_joint_award(conn):
    """The query of the instructions, on an act of two companies."""
    _acts(conn)
    conn.execute("update actores set tipo = 'empresa', posible_persona_fisica = 0")
    conn.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal, monto, moneda) values (1, 2, 'beneficiario', 'reparto', 0, 40, 'UYU')")
    conn.execute("update acto_partes set monto = 60, moneda = 'UYU' where resolucion_id = 1 and entity_id = 1")
    conn.commit()
    text = (Path(__file__).parents[1] / "docs/catalog/bot-instructions.md").read_text(encoding="utf-8")
    query = re.search(r"Observed spending, companies or suppliers.*?`(select .*?)`", text, re.S)[1]
    out = ask(query)
    found = {row[out["columns"].index("actor_nombre")]: row[out["columns"].index("total")] for row in out["rows"]}
    assert found == {"Hilados Inventados Ficticios SA": 60, "Fulano Ficticio": 240, "Asociación Imaginaria": 300}


# ------------------------------------------------------------------ hints and links

def test_the_office_of_a_number_comes_with_its_name(conn):
    _acts(conn)
    conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                 "values (4, '4000', 'clausura', 'delegada', 'autoriza', 'c4', 'alta', '', 't')")
    conn.commit()
    assert ask("select numero, fecha from v_actos order by fecha")["oficinas"] == {"4000": "Desarrollo Urbano"}
    assert "oficinas" not in ask("select numero, organo_nombre from v_actos") and "oficinas" not in ask("select fecha from v_actos")


def test_a_number_outside_the_period_covered(conn):
    _acts(conn)

    def message(numero):
        return call_tool("get_resolucion", {"numero_or_id": numero})["error"]["message"]

    assert "before the period covered (starts 2044-02-01)" in message("0648/44") and "before" in message("12/43/1000")
    assert "after the period covered (ends 2044-03-01)" in message("0001/45") and "before" in message("1234/98")
    for numero in ("9999/44", "99/44/4000", "5/44/1000", "2044-1111-98-000001"):       # missing, but not known to be older
        assert "period covered" not in message(numero)


def test_a_parenthesis_closed_too_soon_is_named(conn):
    bad = "with x as (select id, row_number() over (partition by case when id = 1 then 1 end) order by fecha) as rn from resoluciones) select * from x"
    assert "one ')' more than '('" in call_tool("sql_query", {"sql": bad})["error"]["hint"]
    assert "never closed" in call_tool("sql_query", {"sql": "select (1 + (2)"})["error"]["hint"]
    assert "more than" not in json.dumps(call_tool("sql_query", {"sql": "select ')' as a from from t"})["error"])       # in a text it does not count


def test_cited_resolutions_come_with_their_link(conn):
    _acts(conn)
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (50, 'resolucion', '4101/44', 'Resolución Nº 4101/44')")
    conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) values (2, 50, 'cita', 't')")
    conn.execute("update actos set resolucion_origen = '4101/44', modifica_id = 1 where resolucion_id = 2")
    conn.commit()
    out = call_tool("get_resolucion", {"numero_or_id": "4102/44"})
    assert out["entities"]["resolucion"][0]["source_url"] == "https://example.invalid/1"
    assert out["hechos"]["resolucion_origen_url"] == out["hechos"]["modifica_a_url"] == "https://example.invalid/1"
    assert "cita_proyecto" in core._reading_notes("select numero_proyecto, source_url from v_decretos limit 3", [["1/44", "u"]])[0]
    assert core._reading_notes("select numero_proyecto, source_url, source_url_proyecto from v_decretos", [["1/44", "u", "p"]]) == []


def test_a_number_cited_without_its_zeros_has_its_link(conn):
    _insert(conn, [("0045/44", "2044-02-01", "e", "x", "x"), ("45/44/1000", "2044-02-02", "e", "x", "x")])
    assert core._link(conn, "45/44")["source_url"].endswith("/1") and core._link(conn, "45/44/1000")["source_url"].endswith("/2")
    assert core._link(conn, "46/44") is None


def test_the_other_columns(conn):
    _acts(conn)
    assert conn.execute("select concepto, tributo from v_exoneraciones_no_tributarias").fetchall() == []
    for n, texto in enumerate(("CONDUCTOR SIN CASCO", "No usa elementos reflectivos", "Sin cinturón de seguridad", "Menor en asiento delantero")):
        conn.execute("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, articulo, descripcion, categoria, regimen, raw_line) "
                     "values (4, ?, 'ZZZ0000', 'ZZZ0000', ?, ?, 'cinturon_casco', 'transito', '')", (n, str(n), texto))
    conn.commit()
    wanted = ["casco", "reflectivos", "cinturon", "menores"]
    assert [r[0] for r in ask("select subcategoria from v_multas_por_matricula order by articulo")["rows"]] == wanted
    assert [r[0] for r in ask("select subcategoria from v_multas_por_tipo order by articulo")["rows"]] == wanted
    assert "split it by subcategoria" in ask("select categoria, count(*) from v_multas_por_matricula group by 1")["note"]


@pytest.mark.parametrize("case, wrong, right", [
    ("11b-ranking-gasto-observado", "Se excluyen los 9 actos en pesos que son una reiteración conjunta de varias empresas",
     "Incluye 9 gastos conjuntos, repartidos por empresa"),
    ("14-clausuras", "algunas de Desarrollo Económico (4000)", "algunas de Desarrollo Urbano (4000)"),
    ("25-decretos", "Entre los pedidos a la Junta mandan las nomenclaturas", "Entre los pedidos todavía pendientes predominan las nomenclaturas"),
])
def test_the_false_statements_of_the_run_are_caught(case, wrong, right):
    patterns = next(c for c in ev.load_cases() if c["id"] == case)["must_not_contain"]
    assert any(re.search(p, wrong, re.I) for p in patterns) and not any(re.search(p, right, re.I) for p in patterns)
