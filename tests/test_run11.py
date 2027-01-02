"""Findings of the eleventh graded replay: totals of a grouped query, columns under the names the models guess, joint expenses,
tacit promulgations, motives of closures, and the names and municipal accounts that leave the sanitized copy. Every name, number,
account and address below is invented."""
import json
import re
import sqlite3
from pathlib import Path

import pytest

from pipeline.jobs import facts as job
from pipeline.jobs import publish
from pipeline.tools import call_tool, core, mcp_server, privacy, public, totals
from test_run7 import _insert, classify, conn  # noqa: F401  (conn is a fixture)
from test_security import full, remote, sql  # noqa: F401

M = privacy.MASK

# ------------------------------------------------------------------ totals of a grouped query


@pytest.fixture
def ventas():
    c = sqlite3.connect(":memory:")
    c.executescript("create table t (anio int, tipo text, caso int, moneda text, monto real);"
                    "insert into t values (2041,'a',1,'UYU',10.5),(2041,'b',1,'UYU',5),(2042,'a',2,'USD',7),(2042,'a',3,'UYU',1),(2042,'b',null,null,null)")
    return c


def of(c, statement, seconds=0.01, remaining=5):
    cur = c.execute(statement)
    return totals.of_result(c, statement, None, [d[0] for d in cur.description], [list(r) for r in cur], seconds, remaining)


def test_counts_are_added_with_a_subtotal_per_key(ventas):
    out = of(ventas, "select anio, tipo, count(*) as n from t group by 1, 2")
    assert out["totales_de_la_consulta"] == [{"n": 5}]
    assert out["subtotales_de_la_consulta"]["anio"] == [{"anio": 2041, "n": 2}, {"anio": 2042, "n": 3}]


def test_a_distinct_count_is_asked_again_and_the_overlap_is_told(ventas):
    statement = "select tipo, count(distinct caso) as casos from t group by 1"
    out = of(ventas, statement)
    assert out["totales_de_la_consulta"] == [{"casos": 3}]
    assert sum(row[1] for row in ventas.execute(statement)) == 4 and "never add" in out["note"]
    assert of(ventas, statement, seconds=3) == {}                      # a slow query is not repeated


def test_currencies_are_never_added(ventas):
    assert of(ventas, "select tipo, sum(monto) as total from t group by 1") == {}
    out = of(ventas, "select tipo, moneda, sum(monto) as total from t group by 1, 2")
    assert {row["moneda"]: row["total"] for row in out["totales_de_la_consulta"]}["UYU"] == 16.5


def test_what_is_not_a_plain_aggregate_is_asked_and_two_currencies_have_no_total(ventas):
    assert of(ventas, "select tipo, max(0, count(*)) as n from t group by 1")["totales_de_la_consulta"] == [{"n": 5}]
    assert of(ventas, "select tipo, /* u */ count(distinct caso) as n from t group by 1")["totales_de_la_consulta"] == [{"n": 3}]
    assert of(ventas, "select tipo, sum(monto) as s from t where moneda = 'UYU' or moneda = 'USD' group by 1") == {}
    assert of(ventas, "select tipo, sum(monto) as s from t where moneda = 'UYU' group by 1")["totales_de_la_consulta"] == [{"s": 16.5}]


@pytest.mark.parametrize("statement", [
    "select tipo, count(*) as n from t group by 1 limit 2", "select tipo, count(*) as n from t group by 1 having n > 1",
    "select * from t", "select tipo, count(*) as n from t group by 1 union all select 'x', 1", "select count(*) from t",
])
def test_no_total_when_a_row_may_be_missing(ventas, statement):
    assert of(ventas, statement) == {}


def test_sql_query_gives_the_totals_and_an_order_before_a_union_gets_a_hint(full):
    out = call_tool("sql_query", {"sql": "select numero, count(*) as n from resoluciones group by 1"})
    assert out["totales_de_la_consulta"] == [{"n": 4}] and out["totales_ms"] >= 0
    bad = "select numero from resoluciones order by 1 limit 1 union all select numero from resoluciones"
    assert "after the last SELECT" in json.dumps(call_tool("sql_query", {"sql": bad})["error"])


# ------------------------------------------------------------------ columns and views

@pytest.mark.parametrize("view, columns", [
    ("v_actos", "id, cuenta_como_transferencia, conjunta"), ("v_casos", "numero, fecha, source_url"), ("v_decretos", "numero, fecha, source_url"),
    ("v_expropiaciones", "numero, fecha, fecha_inicio, source_url"), ("v_expropiaciones_padrones", "padron, numero, fecha, source_url"),
    ("v_excepciones_urbanisticas", "numero, fecha, beneficiario, beneficiario_tipo, source_url"), ("v_multas", "grupo, numero, fecha, source_url"),
    ("v_acceso_informacion", "numero, fecha, resumen, source_url"), ("v_actor_actos", "motivo, n_multas"), ("v_multas_por_tipo", "n_sin_monto"),
    ("v_exoneraciones", "numero, fecha, source_url"), ("v_gasto_observado_motivos", "conjunta, partes, numero, fecha, source_url"),
])
def test_the_views_have_the_columns_the_models_ask_for(conn, view, columns):
    assert conn.execute(f"select {columns} from {view}").fetchall() == []


def test_a_parcel_designated_twice_counts_once(conn):
    _insert(conn, [(f"{n}/41", f"2041-0{n}-01", f"2041-{n}-98-1", "x", "x") for n in (1, 2)])
    for rid, padrones in ((1, "999001, 999002"), (2, "999002")):
        conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, subtipo, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                     "values (?, 'INTENDENTE', 'expropiacion', 'designacion', 'directa', 'autoriza', ?, 'alta', '', 't')", (rid, f"c{rid}"))
        conn.execute("insert into acto_expropiacion (resolucion_id, tramite, padrones) values (?, 'designacion', ?)", (rid, padrones))
    assert tuple(conn.execute("select count(*), count(distinct padron) from v_expropiaciones_padrones").fetchone()) == (3, 2)


def test_the_instructions_do_not_name_a_section_like_a_resolution():
    text = (Path(__file__).parents[1] / "docs/catalog/bot-instructions.md").read_text(encoding="utf-8")
    assert not re.search(r"\b3[bc]\b", text)


# ------------------------------------------------------------------ facts

def test_one_expense_of_several_companies():
    resumen = ("SE REITERA EL GASTO DE $ 300,oo A FAVOR DE LAS EMPRESAS INVENTOS UNO S.A. Y FICTICIA DOS S.A., OBSERVADO POR EL TRIBUNAL DE CUENTAS")
    assert classify(resumen).conjunta is True
    assert classify("SE REITERA EL GASTO DE $ 300,oo A FAVOR DE INVENTOS UNO S.A., OBSERVADO POR EL TRIBUNAL DE CUENTAS").conjunta is False


def test_the_amounts_of_a_joint_expense_are_added():
    acto = classify("SE REITERA EL GASTO POR LAS SUMAS DE $ 100,oo Y $ 250,oo A FAVOR DE LAS EMPRESAS INVENTOS UNO S.A. Y FICTICIA DOS S.A.")
    assert acto.tipo_acto == "reiteracion_gasto" and acto.monto == 350 and "monto:varias_sumas" in acto.reglas


def test_the_motive_of_a_closure_comes_from_its_summary():
    texto = ("VISTO: las actuaciones; RESULTANDO: 1o.) que el local no cuenta con habilitación de la Dirección de Regulación Alimentaria y "
             "genera ruidos molestos; CONSIDERANDO: lo informado; RESUELVE: 1o. Clausurar")
    from pipeline.transforms import acto_classifier as ac
    acto = ac.classify(numero="1/41/1000", resumen="Se clausura el local por falta de habilitación comercial", texto=texto)
    assert (acto.tipo_acto, acto.motivo) == ("clausura", "falta_habilitacion")


def _nomenclatura(objeto_pedido, objeto_promulgado):
    return [
        ("10/41", "2041-01-10", "2041-1-98-1", "Se remite a la Junta Departamental un proyecto de decreto para designar un espacio libre",
         f"VISTO: la propuesta de {objeto_pedido}; RESUELVE: 1o. Remitir a la Junta Departamental el siguiente PROYECTO DE DECRETO: Desígnase {objeto_pedido}"),
        ("20/41", "2041-06-10", "2041-2-98-2", "Se promulga el decreto sancionado para designar un espacio libre",
         f"VISTO: que transcurrió el término por el cual {objeto_promulgado}; RESUELVE: 1o. Promúlgase")]


def test_a_tacit_promulgation_closes_its_request(conn):
    objeto = "se designa con el nombre Fulana Inventada Ficticia el espacio libre delimitado por las calles Imaginaria, Supuesta, Hipotética y Quimérica"
    _insert(conn, _nomenclatura(objeto, objeto))
    for rid, etapa, clave in ((1, "proyecto_decreto", "A"), (2, "promulgacion", "B")):
        conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
                     "values (?, 'INTENDENTE', 'nomenclatura', ?, 'autoriza', ?, 'alta', '', 't')", (rid, etapa, clave))
    assert job.link_promulgaciones_sin_origen(conn) == 1
    assert conn.execute("select count(distinct caso_clave) from actos").fetchone()[0] == 1
    conn.execute("update actos set caso_clave = 'B' where resolucion_id = 2")
    conn.execute("update resoluciones set texto = replace(texto, 'Fulana Inventada Ficticia el espacio libre delimitado', 'otra cosa') where id = 1")
    assert job.link_promulgaciones_sin_origen(conn) == 0


# ------------------------------------------------------------------ the names of a personnel act

NAMES = frozenset({"FULANA INVENTADA"})


@pytest.mark.parametrize("text, left", [
    ("Se autoriza licencia a la funcionaria Fulana Inventada.", f"Se autoriza licencia a la funcionaria {M}."),
    ("A LA SRA. FULANA  INVENTADA, DEL SERVICIO DE OBRAS", f"A LA SRA. {M}, DEL SERVICIO DE OBRAS"),
    ("Exceptúa al funcionario Sr. Zutano Supuesto y otros/as", f"Exceptúa al funcionario Sr. {M} y otros/as"),
    ("al funcionario Ing. Agr. Zutano De los Supuestos, Jefe", f"al funcionario Ing. Agr. {M}, Jefe"),
    ("la funcionaria Lic. Nut. Zutana Supuesta.-", f"la funcionaria Lic. Nut. {M}.-"),
    ("FULANA | INVENTADA | Auxiliar", f"{M} | Auxiliar"), ("Fulana\nInventada", M), ("INVENTADA, FULANA", M),
    ("la Sra. Zutana A. Supuesta informa", f"la Sra. {M} informa"), ("al Sr. De León, del Municipio", f"al Sr. {M}, del Municipio"),
    ("a los funcionarios Zutano Supuesto y Mengana Irreal, del Municipio", f"a los funcionarios {M}, del Municipio"), ("informa el Dr. Zutano Supuesto", f"informa el Dr. {M}"),
])
def test_the_person_of_a_personnel_act_is_masked_and_the_charge_stays(text, left):
    assert privacy.mask_names(text, NAMES) == left
    assert privacy.mask_names(left, NAMES) == left


@pytest.mark.parametrize("text", [
    "a un funcionario del Servicio de Obras", "a la funcionaria que se desempeña en la Unidad Sumarios", "al Sr. Intendente", "AL FUNCIONARIO DE LA DIVISIÓN TRÁNSITO",
    "la funcionaria de la Escuela de Arte Dramático, quien realizó la dirección", "los funcionarios del Municipio A",
])
def test_a_text_without_a_name_stays(text):
    assert privacy.mask_names(text, NAMES) == text


def test_a_shortened_name_is_masked_too():
    names = frozenset({"FULANA MARIA INVENTADA IRREAL"})
    for text in ("Fulana Inventada", "Inventada Irreal, Fulana María", "Fulana María Inventada"):
        assert privacy.mask_names(text, names) == M


@pytest.mark.parametrize("text, left", [
    ("Inventada Irreal, del Servicio de Obras", f"{M}, del Servicio de Obras"), ("ventada Irreal | Auxiliar", f"{M} | Auxiliar"),
    ("se designa a Fulana María Inv", f"se designa a {M}"), ("se designa a Fulana", f"se designa a {M}"),
    ("se designa a Inventada Irreal, Ful", f"se designa a {M}"), ("se designa a Fulana Invent", f"se designa a {M}"),
    ("a | 15/03/2041 | $ 120.000 | 999888 | Otra", "a | 15/03/2041 | $ 120.000 | 999888 | Otra"), ("tada la solicitud", "tada la solicitud"),
    ("Obras y Servicios", "Obras y Servicios"), ("para el Municipio A", "para el Municipio A"),
])
def test_a_passage_cut_inside_a_name(text, left):
    assert privacy.mask_names(text, frozenset({"FULANA MARIA INVENTADA IRREAL"})) == left


def test_masking_is_linear():
    import time
    started = time.monotonic()
    privacy.account_numbers("cuenta corriente " + "n." * 5000 + "X")
    privacy.listed_names("n°" * 5000 + "Z 9111222", frozenset(), frozenset())
    privacy.mask_names("Sr. " + "Dr. " * 5000, NAMES)
    assert time.monotonic() - started < 2


def test_who_signs_stays():
    assert privacy.mask_names("el Dr. Mengano Firmante", NAMES, frozenset({"MENGANO FIRMANTE"})) == "el Dr. Mengano Firmante"
    assert privacy.mask_names("el Sr. Mengano Firmante", NAMES, frozenset({"MENGANO FIRMANTE"})) == "el Sr. Mengano Firmante"


@pytest.mark.parametrize("line, name", [
    ("12 | ZUTANA SUPUESTA IRREAL | 9111222", "ZUTANA SUPUESTA IRREAL"), ("9111222 | ZUTANA | SUPUESTA | AUXILIAR", "ZUTANA SUPUESTA"),
    ("9111222 | Supuesta, Zutana | J4711 | Jefatura", "SUPUESTA ZUTANA"), ("vence 31/12/2041 9111222 1 ZUTANA SUPUESTA 31/12/2041 9111333 2", "ZUTANA SUPUESTA"),
    ("Zutana Supuesta, C.I. Nº 9.111.222, a partir de", "ZUTANA SUPUESTA"), ("Zutana de los Supuesta | 9.111.222-3 | 60 horas", "ZUTANA DE LOS SUPUESTA"),
])
def test_the_names_of_a_list_of_employees(line, name):
    common = frozenset({"AUXILIAR", "JEFATURA", "PARTIR", "HORAS", "VENCE"})
    assert privacy.listed_names(line, frozenset(), common) == {name}


def test_an_office_next_to_a_number_is_not_a_name():
    assert privacy.listed_names("Pedido FI 183618 | Servicio de Obras | Políticas Sociales", frozenset(), frozenset({"PEDIDO", "OBRAS", "POLITICAS", "SOCIALES"})) == set()


@pytest.fixture
def personnel(full):
    with sqlite3.connect(full) as c:
        c.execute("update actos set tipo_acto = 'licencia' where resolucion_id in (1, 3)")
        c.execute("update resoluciones set texto = texto || ' | 9111222 | ZUTANA IRREAL |' where id = 3")
    return full


@pytest.fixture
def copy(personnel):
    target = public.serve_db_path()
    publish.build(personnel, target, publish.load_key(), processes=1)
    core._schema_cache.clear()
    return mcp_server.HttpConfig(str(target), 60_000)


def test_no_field_of_a_tool_tells_the_person_of_a_personnel_act(copy):
    for statement in ("select resumen, texto from resoluciones where id in (1, 3)", "select texto from chunks where resolucion_id in (1, 3)",
                      "select contexto from resolucion_entities where resolucion_id in (1, 3)"):
        assert not re.search(r"(?i)fulana|zutan", json.dumps(sql(copy, statement), ensure_ascii=False)), statement
    for name, arguments in (("search_resoluciones", {"query": "contrata"}), ("get_resolucion", {"numero_or_id": "1/41"}), ("count_resoluciones", {"query": "licencia"})):
        answer = json.dumps(remote(copy, name, arguments), ensure_ascii=False)
        assert "error" not in answer[:12] and not re.search(r"(?i)fulana|zutan", answer), answer[:400]
    assert sql(copy, "select count(*) from resoluciones_fts where resoluciones_fts match 'zutana'")["rows"] == [[0]]


def test_publish_refuses_a_copy_with_the_name(personnel, monkeypatch):
    original = privacy.mask_names
    monkeypatch.setattr(publish, "_mask_rows", lambda rows, *a, **k: [tuple(r) for r in rows])
    with pytest.raises(publish.PublishError):
        publish.build(personnel, public.serve_db_path(), publish.load_key(), processes=1)
    assert privacy.mask_names is original


# ------------------------------------------------------------------ municipal accounts

@pytest.mark.parametrize("text, numbers", [
    ("adeudos de la cuenta corriente Nº 9999991 de Saneamiento", {"9999991"}), ("Cta. Corriente: 999991", {"999991"}),
    ("cuentas corrientes Nos. 9999991, 9999992 y 9999993", {"9999991", "9999992", "9999993"}), ("cuenta corriente 9.999.991", {"9999991"}),
    ("cuenta corriente BROU Nº 9999991", set()), ("del Banco Inventado, cuenta corriente Nº 9999991", set()), ("cuenta corriente de 2041", set()),
    ("padrón Nº 999991", set()), ("cuenta corriente de tributos 9999991", {"9999991"}), ("cuentas corrientes 9999991/9999992", {"9999991", "9999992"}),
    ("cuenta corriente 9999991 a jubilado del Banco de Previsión Social", {"9999991"}),
])
def test_municipal_account_numbers(text, numbers):
    assert privacy.account_numbers(text) == numbers
    assert privacy.account_numbers(privacy.mask_accounts(text, frozenset(numbers))) == set()


def test_in_a_payment_only_the_account_of_a_tax_is_municipal():
    assert privacy.account_numbers("páguese en la cuenta corriente Nº 9999991", taxes_only=True) == set()
    assert privacy.account_numbers("cuenta corriente Nº 9999991 de Tasa General", taxes_only=True) == {"9999991"}


def test_an_account_is_masked_in_every_spelling():
    assert privacy.mask_accounts("No.9999991, Nº 9.999.991; padrón 999991", frozenset({"9999991"})) == f"No.{M}, Nº {M}; padrón 999991"


def test_the_account_of_a_natural_person_leaves_the_copy(full):
    texto = "VISTO: la gestión; cuenta corriente Nº 9999991 de Saneamiento; RESUELVE: 1º. Declarar la prescripción de la 9999991, padrón 611999"
    with sqlite3.connect(full) as c:
        c.execute("update resoluciones set texto = ?, resumen = 'Prescripción, cuenta corriente 9999991' where id in (2, 4)", (texto,))
        c.execute("update actos set tipo_acto = 'prescripcion' where resolucion_id in (2, 4)")
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (80, 'organizacion', 'INVENTOS UNO SA', 'Inventos Uno S.A.')")
        c.execute("insert into actores (actor_id, nombre, nombre_norm, nombre_ranking, tipo, posible_persona_fisica) values (80, 'Inventos Uno S.A.', 'INVENTOS UNO SA', 'Inventos Uno S.A.', 'empresa', 0)")
        c.execute("insert into actor_entities (entity_id, actor_id, via) values (80, 80, 'nombre')")
        c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal) values (4, 80, 'beneficiario', 'resumen', 1)")
    target = public.serve_db_path()
    publish.build(full, target, publish.load_key(), processes=1)
    with sqlite3.connect(target) as c:
        persona, empresa = (" ".join(c.execute("select resumen, texto from resoluciones where id = ?", (i,)).fetchone()) for i in (2, 4))
    assert "9999991" not in persona and "611999" in persona and empresa.count("9999991") == 3
