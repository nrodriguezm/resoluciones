"""Findings of the ninth graded replay and of an outside review: who is fined, several fines in one act, the two parts of a
price, companies whose acts print no RUT, and what the sanitized copy still told about persons. Every name, number, plate,
RUT and address below is invented."""
import json
import sqlite3

import pytest

from pipeline import eval as ev
from pipeline.jobs import entities as entities_job
from pipeline.jobs import facts as job
from pipeline.jobs import publish
from pipeline.jobs.aliases import run_aliases
from pipeline.tools import call_tool, core, mcp_server, privacy, public
from pipeline.transforms import embedder as embedder_mod
from test_run7 import EXCEPCION, _insert, classify, conn, rut  # noqa: F401  (conn is a fixture)
from test_security import HashEmbedder, full, http, remote, served, sql  # noqa: F401

# ------------------------------------------------------------------ administrative fines


@pytest.mark.parametrize("resumen, resultado", [
    ("Se aplica una multa de UR 20 a la empresa Ficticia SA, por ruidos molestos no autorizados.", "sanciona"),
    ("Se aplica una multa de UR 20 a la empresa Ficticia SA, por transporte no autorizado de pasajeros.", "sanciona"),
    ("No se autoriza la instalación de un kiosco a la empresa Ficticia SA.", "deniega"),
    ("No autorizar la instalación de un kiosco a la empresa Ficticia SA.", "deniega"),
    ("Se aplica una multa de UR 20 a la empresa Ficticia SA, por uso de un permiso no otorgado.", "sanciona"),
    ("No se otorga el permiso solicitado por la empresa Ficticia SA para instalar un kiosco.", "deniega"),
])
def test_not_authorised_as_an_adjective_is_not_a_refusal(resumen, resultado):
    assert classify(resumen).resultado == resultado


def test_a_delegation_to_fine_fines_nobody():
    acto = classify("Delegar en los Directores de División la facultad de aplicar multas de hasta 10 UR.")
    assert (acto.tipo_acto, acto.monto) == ("otros", None)
    acto = classify("En ejercicio de la facultad delegada de aplicar multas, se aplica una multa de UR 10 a la empresa Ficticia SA.")
    assert (acto.tipo_acto, acto.monto) == ("multa", 10)


@pytest.mark.parametrize("resumen, n, monto", [
    ("Se aplica una multa de UR 20 a la empresa Ficticia SA, por falta de habilitación.", 1, 20),
    ("Se aplican tres multas de UR 20 cada una a la empresa Ficticia SA, por falta de habilitación.", 3, 60),
    ("Se aplican 2 (dos) multas de UR 20,5 a la empresa Ficticia SA, por falta de habilitación.", 2, 41),
    ("Se aplican multas de UR 20 a varias empresas, por falta de habilitación.", None, 20),
    ("Se aplican a la empresa Ficticia SA varias multas de UR 20, por falta de habilitación.", None, 20),
    ("Se aplican dos multas de UR 20 y UR 20 a la empresa Ficticia SA, por falta de habilitación.", 2, 40),
    ("Se aplican dos multas de UR 20 y de UR 30 a la empresa Ficticia SA, por falta de habilitación.", None, 20),
    ("Se aplican dos multas de UR 20, y UR 30 a la empresa Ficticia SA, por falta de habilitación.", None, 20),
    ("Solicitar a la Junta Departamental anuencia para aplicar dos multas de UR 200 a la empresa Ficticia SA, por falta de habilitación.", 2, 400),
    ("Se aplican tres multas de UR 20 en total a la empresa Ficticia SA, por falta de habilitación.", None, 20),
])
def test_an_act_with_several_fines_adds_them(resumen, n, monto):
    acto = classify(resumen)
    assert (acto.tipo_acto, acto.n_multas, acto.monto) == ("multa", n, monto)


@pytest.mark.parametrize("resumen, flag", [
    ("Se modifica la Resolución Nº 41/44 y se le aplica una multa de UR 20 a la empresa Ficticia SA.", True),
    ("Se deja sin efecto la multa de UR 20 aplicada a la empresa Ficticia SA y aplicarla a la empresa Otra Inventada SA.", True),
    ("Se deja sin efecto la multa de UR 20 aplicada a la empresa Ficticia SA y se aplica un apercibimiento.", False),
    ("Se deja sin efecto la multa de UR 20 aplicada a la empresa Ficticia SA.", False),
])
def test_what_counts_as_applying_a_fine_again(resumen, flag):
    acto = classify(resumen)
    assert acto.tipo_acto == "multa" and acto.reaplica is flag


def test_a_fine_moved_to_somebody_else_is_marked_and_not_counted(conn):
    moved = "Se deja sin efecto la multa de UR 20 aplicada a la empresa Ficticia SA y se aplica una multa de UR 20 a la empresa Otra Inventada SA."
    _insert(conn, [("41/44/1000", "2044-02-01", "2044-9999-98-000001", moved, moved),
                   ("42/44/1000", "2044-02-02", "2044-9999-98-000002", "Se aplica una multa de UR 5 a la empresa Ficticia SA, por falta de habilitación.", "x")])
    job.run_facts(conn)
    rows = [tuple(r) for r in conn.execute("select numero, resultado, n_multas, reaplica from v_multas order by numero")]
    assert rows == [("41/44/1000", "deja_sin_efecto", None, 1), ("42/44/1000", "sanciona", 1, 0)]


# ------------------------------------------------------------------ the price of a building exception

def test_both_parts_of_a_price_and_a_number_before_its_unit(conn):
    resuelve = ("Mayor aprovechamiento por la suma de 2.000.000 UI, debiendo realizar el pago correspondiente del 10 % de la suma indicada, "
                "equivalente a U.I. 200.000. Retorno de valorización por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente "
                "del 15 % de la suma indicada, equivalente a 150.000 UI.")
    u = classify(EXCEPCION, resuelve).urbanismo
    assert (u.precio_compensatorio, u.a_pagar_pct) == (2000000, 10)
    assert (u.precio_compensatorio_2, u.a_pagar_pct_2, u.a_pagar_ui) == (1000000, 15, 350000)
    _insert(conn, [("4100/44", "2044-02-01", "2044-9999-98-000001", EXCEPCION, "RESUELVE: " + resuelve)])
    job.run_facts(conn)
    cursor = conn.execute("select * from v_excepciones_urbanisticas")
    assert [c[0] for c in cursor.description][-13:-11] == ["precio_compensatorio_2_ui", "a_pagar_pct_2"]
    assert tuple(cursor.fetchone())[-13:-11] == (1000000, 15)


# ------------------------------------------------------------------ a company whose awards do not print its RUT

def test_awards_without_a_rut_are_found_by_the_rut_of_the_actor(conn):
    number = rut(41)
    _insert(conn, [
        ("51/44", "2044-02-01", "2044-9999-98-000001", f"Se adjudica a la empresa Hilados Ficticios SA, RUT {number}, la Licitación Abreviada Nº 999901 por la suma de $ 1.000.-", "x"),
        ("52/44", "2044-03-01", "2044-9999-98-000002", "Se adjudica a la empresa Hilados Ficticios SA la Licitación Abreviada Nº 999902 por la suma de $ 2.000.-", "x")])
    entities_job.run_entities(conn)
    for _ in range(2):
        job.run_facts(conn)
        run_aliases(conn)
    job.run_facts(conn)
    assert conn.execute("select count(beneficiario_rut) from v_actos").fetchone()[0] == 1              # what the acts print
    for column in ("actor_rut", "rut"):
        assert conn.execute(f"select count(*), sum(monto) from v_adjudicaciones where {column} = ?", (number,)).fetchone()[:] == (2, 3000)
    assert [row[1] for row in conn.execute("pragma table_info(v_adjudicaciones)")][-6:-3] == ["actor_rut", "modifica_a", "n_adjudicatarios"]


# ------------------------------------------------------------------ what the sanitized copy tells about persons

@pytest.mark.parametrize("text", [
    "titular del vehículo matrícula SZZ 4111 y", "matrícula Nº SZZ4111", "al vehículo SZZ-4111, conducido", "matrícula 411 222 del",
    "camión matrícula B 411222", "motocicleta SZZ 411 del", "(matrícula actual: SZZ 4111)", "MATRICULA NRO. SZZ 4111-", "chapa SZZ 4111",
    "matrículas SZZ 411, SZZ 41, B411222 y SZZ 42", "matrícula SZZ 41, hasta el", "matrículas SZZ 4111, D41122 del",
    "matrículas SZZ 4111, 411222 (actual SZZ 4112), SAP 4113 y 41122.", "matrícula actual Nº 411222", "camión D41122",
])
def test_plates_are_masked(text):
    out = privacy.mask_plates(f"Sr. Fulano Inventado, {text} fin")
    assert privacy.MASK in out and not any(ch.isdigit() for ch in out) and out.endswith(" fin")


@pytest.mark.parametrize("text", [
    "Decreto N.º 21.626 y artículo D.710", "RUT 219999910011", "Resolución 4873/26", "padrón 411222", "por la suma de $ 411.222", "FIT 2026",
    "DEL 2026", "SAP 411.222", "Expediente 2041-4111-98-000411", "matrícula 2026", "Art. 15.4", "ABC 411/26", "Compra Directa D411222", "las e-facturas Nos. B411222 y B411223", "Orden D41122", "MODELO GLC 300 4 MATIC", "matrícula SCW, padrón N.º 411222333", "el Ministerio aprobó 5000 m2",
])
def test_other_numbers_are_not_plates(text):
    assert privacy.mask_plates(text) == text


@pytest.fixture
def with_persons(full):
    """`full` with a taxi permit (a plate and its holder), a staff act, a person's RUT and a fine list."""
    texto = "VISTO: la gestión del Sr. Fulano Inventado, titular del vehículo matrícula SZZ 4111; RESUELVE: transferir el permiso sap 4113 a la cooperativa Sueños del Sur 2024."
    with sqlite3.connect(full) as c:
        c.execute("update resoluciones set resumen = 'Se transfiere el permiso SZZ 4111 del Sr. Fulano Inventado.', texto = ? where id = 2", (texto,))
        c.execute("update resoluciones set texto = 'Planilla\n1. SZZ 4111-ART. 1: Exceso-5- No' where id = 4")
        c.execute("update actos set tipo_acto = 'multas_transito_lote' where resolucion_id = 4")
        c.execute("update actos set tipo_acto = 'sumario', beneficiario_entity_id = 60, beneficiario_nombre = 'Fulano Inventado' where resolucion_id = 3")
        c.execute("update actos set tipo_acto = 'permiso_transporte', beneficiario_rut = '219999910011', beneficiario_entity_id = 60 where resolucion_id = 2")
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (60, 'persona', 'FULANO INVENTADO', 'Fulano Inventado')")
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (61, 'matricula', 'SZZ4111', 'SZZ 4111')")
        c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'matricula', ?, ?)", [(66, "SAP4113", "SAP 4113"), (67, "SUR2024", "SUR 2024")])
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (62, 'matricula', 'SZZ4112', 'SZZ 4112')")
        c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, '', ?, 'test')",
                      [(2, 60, "Sr. Fulano Inventado, titular del vehículo matrícula SZZ 4111"), (2, 61, "matrícula SZZ 4111"), (2, 66, "permiso sap4113"), (2, 67, "Sur 2024"), (4, 62, "SZZ 4112")])
        for actor, tipo, nombre, number, flag in ((60, "persona_fisica", "Fulano Inventado", "219999910011", 1),
                                                  (70, "empresa", "Hilados Ficticios SA", "219999920018", 0)):
            c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, rut_fuente, posible_persona_fisica, nombre_ranking) "
                      "values (?, ?, ?, upper(?), ?, 'texto', ?, 'x')", (actor, tipo, nombre, nombre, number, flag))
        c.execute("insert into actor_entities values (60, 60, 'x')")
        c.execute("update chunks set texto = ? where resolucion_id = 2", (texto,))
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (63, 'rut', '219999910011', 'RUT 219999910011')")
        c.execute("insert into actor_entities values (63, 60, 'rut_entidad')")
        c.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (3, 60, 'funcionario', 'x', 'test')")
        c.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (3, 65, 'firmante', 'x', 'test')")
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (65, 'persona', 'MENGANA INVENTADA', 'Mengana Inventada')")
        c.execute("insert into entity_aliases (entity_id, canonical_id, method, evidence) values (64, 60, 'rut', 'RUT 219999910011')")
        c.execute("insert into rut_registro values ('219999910011', 'x', 'ACTIVO', 'x')")        # kept in the texts, not in the actor
        c.executemany("insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal) values (?, 60, 'titular', 'x', 1)", [(2,), (3,)])
    return full


@pytest.fixture
def copy(with_persons):
    target = public.serve_db_path()
    publish.build(with_persons, target, publish.load_key(), processes=1)
    return mcp_server.HttpConfig(str(target), 60_000)


def test_a_plate_cannot_be_joined_to_a_person(copy):
    assert sql(copy, "select count(*) from entities where tipo = 'matricula'")["rows"] == [[0]]
    assert sql(copy, "select count(*) from resolucion_entities where entity_id in (61, 62)")["rows"] == [[0]]
    for statement in ("select resumen || texto from resoluciones where id = 2", "select texto from chunks where resolucion_id = 2 limit 1",
                      "select group_concat(contexto) from resolucion_entities where resolucion_id = 2"):
        text = sql(copy, statement)["rows"][0][0]
        assert "4111" not in text and "4113" not in text and "Fulano Inventado" in text, statement
    assert "Sur 2024" in sql(copy, "select texto from resoluciones where id = 2")["rows"][0][0]
    assert sql(copy, "select count(*) from resoluciones_fts where resoluciones_fts match '\"SZZ 4111\"'")["rows"] == [[1]]      # the list
    for arguments in ({"text": "SZZ 4111"}, {"text": "4111", "tipo": "matricula"}):
        assert "v_multas_por_matricula" in remote(copy, "find_entities", arguments)["note"]
    # the plate itself is still looked up in the lists, which name nobody
    assert sql(copy, "select numero from v_multas_por_matricula where matricula = 'SZZ4111'")["rows"] == [["4/41"]]
    assert "SZZ 4111" in sql(copy, "select texto from resoluciones where id = 4")["rows"][0][0]


def test_the_rut_of_a_possible_person_is_nowhere(copy):
    assert sql(copy, "select rut, rut_fuente from actores where actor_id = 60")["rows"] == [[None, None]]
    assert sql(copy, "select rut from actores where actor_id = 70")["rows"] == [["219999920018"]]
    assert sql(copy, "select count(beneficiario_rut) from actos")["rows"] == [[0]]
    joined = "select count(*) from actor_entities ae join entities e on e.id = ae.entity_id where ae.actor_id = 60 and e.tipo = 'rut'"
    assert sql(copy, joined)["rows"] == [[0]]


def test_a_personnel_act_is_not_found_by_its_person(copy):
    assert sql(copy, "select beneficiario_entity_id, beneficiario_nombre from actos where resolucion_id = 3")["rows"] == [[None, None]]
    assert sql(copy, "select rol from resolucion_entities where resolucion_id = 3 and entity_id in (60, 65)")["rows"] == [["firmante"]]
    assert sql(copy, "select evidence from entity_aliases where entity_id = 64")["rows"] == [[None]]
    assert sql(copy, "select beneficiario_entity_id from actos where resolucion_id = 2")["rows"] == [[60]]


@pytest.mark.parametrize("where", ["partes", "beneficiario_entity_id", "beneficiario_nombre"])
def test_publish_refuses_a_copy_that_still_tells(with_persons, monkeypatch, where):
    if where == "partes":
        monkeypatch.setitem(publish._LEFT_OUT, "acto_partes", "1")
    else:
        monkeypatch.delitem(publish._FLAGGED_COLUMNS, ("actos", where))
    with pytest.raises(publish.PublishError, match="personnel act"):
        publish.build(with_persons, public.serve_db_path(), publish.load_key(), processes=1)


def test_personnel_acts_are_not_listed_by_person(copy, with_persons):
    error = sql(copy, "select * from v_actor_actos_personal")["error"]
    assert error["type"] == "not_allowed" or "no such table" in error["message"]
    assert "v_actor_actos_personal" not in remote(copy, "describe_schema", {})["views"]
    assert [row[0] for row in sql(copy, "select resolucion_id from acto_partes")["rows"]] == [2]
    answer = remote(copy, "entity_resolutions", {"name": "Fulano Inventado", "incluir_personal": True})
    assert [row["numero"] for row in answer["resoluciones"]] == ["2/41"]
    assert "incluir_personal" in answer["note"] and "sumario" not in json.dumps(answer["actor"]) and "personal" not in answer["actor"]
    # the same call on the local database, by the owner, still answers
    assert call_tool("entity_resolutions", {"name": "Fulano Inventado", "incluir_personal": True})["actor"]["personal"]["por_tipo"]


def test_a_private_view_in_the_file_is_still_refused(copy):
    with sqlite3.connect(copy.db_path) as c:
        c.execute("create view v_actor_actos_personal as select 1 as x")
    assert sql(copy, "select * from v_actor_actos_personal")["error"]["type"] == "not_allowed"


def test_a_rut_is_recognised_in_every_spelling_and_only_the_name_before_it_counts(full):
    dotted, far = "219999910011", "219999930014"
    with sqlite3.connect(full) as c:
        for actor, number in ((91, dotted), (92, far)):
            c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, posible_persona_fisica, nombre_ranking) "
                      "values (?, 'empresa', 'x', 'SOLARES DEL CAMPO', ?, 1, 'x')", (actor, number))
        c.execute("update resoluciones set texto = texto || ? where id = 1",
                  (f" al Sr. Solares del Campo, RUT 21 999991 0011; cuenta en el Banco Inventado, a la Sra. Mengana Ficticia, RUT {far}.",))
        assert publish.ruts_de_personas(c, "main") == {dotted, far}
        # a number that no party has, after a person; the same after a company; and the digits of an expediente
        c.execute("update resoluciones set texto = texto || ? where id = 2",
                  (" al Zutano Inventado, C.I. 41112220, RUT 219999940017; a la Sociedad Inventada SA, RUT 219999950010; del Sr. Zutano, 2199-9996-00-13000041",))
        assert publish.ruts_de_personas(c, "main") == {dotted, far, "219999940017"}


@pytest.mark.parametrize("cue", ["RUT", "RUT N.º", "RUT Nº", "RUT No.", "con RUT Número", "R.U.T.:", "titular del RUT", "RUT con el N.º", "con el número de RUT", "con Nº de RUT"])
def test_the_name_before_a_rut(cue):
    text = f"Se aplica una multa al Sr. Fulano Inventado, {cue} 219999910011"
    assert publish._name_before(text, text.index("2199")).split()[-4:] == ["AL", "SR", "FULANO", "INVENTADO"]


def test_a_plate_called_so_in_one_text_is_masked_in_the_others():
    cued = {2: frozenset(privacy.cued_plates("vehículo matrícula 411 222"))}
    rows = publish._mask_rows([(2, "el vehículo 411222 del Sr. Fulano"), (4, "el padrón 411222")], [False, True], 0, {}, False,
                              plates=frozenset({1}), cued=cued)
    assert rows == [(2, f"el vehículo {privacy.MASK} del Sr. Fulano"), (4, "el padrón 411222")]


@pytest.mark.parametrize("row", ["411222 | Inventada, Fulana | D9130", "411222 9 | FULANA INVENTADA | x", "4111222 9 | x", "| 411222 | Fulana Inventada |"])
def test_identity_numbers_at_the_start_of_a_row(row):
    for text in (row, f"C.I. | NOMBRE\n{row}\nfin"):
        assert "1222" not in privacy.sanitize(text, frozenset()) and "nventada" in privacy.sanitize(row + " Inventada", frozenset())


@pytest.mark.parametrize("row", ["411222 | 2026 | 15", "padrón 411222 | Calle", "$ 411222 | Inventada"])
def test_other_first_cells_are_left(row):
    assert privacy.sanitize(row, frozenset()) == row


# ------------------------------------------------------------------ tools and replay

def test_hint_for_a_date_in_the_raw_fines_table(conn):
    error = call_tool("sql_query", {"sql": "select min(fecha_resolucion) from multas_transito"})["error"]
    assert "v_multas_totales" in error["hint"] and "v_multas_por_matricula" in error["hint"]


def test_a_semantic_count_ignores_case(full, monkeypatch):
    seen = []

    class Spy(HashEmbedder):
        def embed(self, texts, batch_size=64):
            seen.extend(texts)
            return super().embed(texts, batch_size)

    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: Spy())
    call_tool("count_resoluciones", {"query": "BANCOS de Plaza", "mode": "semantic"})
    call_tool("search_resoluciones", {"query": "BANCOS de Plaza", "mode": "semantic"})
    assert set(seen) == {"bancos de plaza"}


def test_a_replay_counts_all_the_rows_of_its_recipe(conn):
    sql_ = "with recursive c(n) as (select 1 union all select n + 1 from c where n < 231) select n from c"
    case = {"id": "x", "question": "q", "recipe": {"tool": "sql_query", "arguments": {"sql": sql_}}, "counts": [{"name": "n", "spec": "rows"}]}
    truth = ev.run_recipe(case, {})
    assert truth.counts["n"]["value"] == 231
