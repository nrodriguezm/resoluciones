"""Findings of the tenth graded replay: supplier and vehicle numbers in the sanitized copy, awards counted twice, awards to
several companies, what an act does with the right it is about, and the facts of get_resolucion. Every name, number, plate,
RUT and address below is invented."""
import sqlite3

import pytest

from pipeline.jobs import entities as entities_job
from pipeline.jobs import facts as job
from pipeline.jobs import publish
from pipeline.jobs.aliases import run_aliases
from pipeline.tools import call_tool, core, mcp_server, privacy, public
from pipeline.transforms import acto_classifier as ac
from test_run7 import _insert, classify, conn, rut  # noqa: F401  (conn is a fixture)
from test_security import full, sql  # noqa: F401

M = privacy.MASK

# ------------------------------------------------------------------ supplier numbers


@pytest.mark.parametrize("text", [
    "PROVEEDOR Nº 2199999100", "proveedor N.º 299941", "Proveedor 299941", "proveedora SAP N.º 299941,", "número de acreedor SAP: 299941;",
    "ACREEDOR SAP (Nº 299941)", "Proveedor en SAP con el IC 2199999100", "proveedor número de RUT: 219999910011", "Proveedor- IC 2199999100",
    "Nº de IC: 299941", "proveedor Nº 299.941", "proveedores Nos. 299941, 299942 y 299943", "proveedor Nº 21 999991 0011",
    "Proveedora de esta Intendencia Nº 299941,", "proveedor Fulano Inventado, RUT: 2199999100, pagado", "RUT 2199999100", "proveedora, número de RUT: 00219999910011",
    "detalle:\nJurado | Nombre | Proveedor\nFulano Inventado | 299941\nMengano Supuesto | 299942\n-", "Expediente | Nº | Proveedor\nx | 2199999100 | Fulano\n",
    "proveedor Fulano Inventado, RUT: 0299999100", "proveedor Nº 21999991-0011", "proveedor Nº 21.999.991.00", "proveedores Nº 299941/299942",
    "IC Nº 00219999910011", "Nombre|Proveedores\nFulano|299.941\n", "Nº de IC | Nro. de Acreedor | Nombre\n299941 | 299942 | Fulano\n",
])
def test_a_supplier_number_without_a_sign_of_a_company_is_masked(text):
    out = privacy.sanitize(f"a favor de Fulano Inventado, {text} por servicios", frozenset(), companies=frozenset())
    assert M in out and not any(ch.isdigit() for ch in out) and out.endswith("por servicios"), out


@pytest.mark.parametrize("text", [
    "proveedor por U$S 299.941", "proveedor: $ 299941", "Licitación 299941", "proveedor de la Licitación Pública Nº 299941/1", "al proveedor en 2026",
    "Expediente | Proveedor | Importe\nx | Fulano Inventado | $ 299941", "Empresa | Proveedor | Factura\nx | y | 5199999100\nfin\nx | 299941", "RUT 219999910011",
])
def test_other_numbers_near_a_supplier_stay(text):
    assert privacy.sanitize(text, frozenset(), companies=frozenset()) == text


def test_the_number_of_a_company_stays_and_a_known_one_goes_without_its_cue():
    text = "Ficticia SA, proveedor Nº 2199999200, RUT 219999920018"
    assert privacy.sanitize(text, frozenset(), companies=frozenset({"2199999200"})) == text
    assert privacy.sanitize("el pago a 299941; son $ 299941", frozenset(), companies=frozenset(), suppliers=frozenset({"299941"})) == f"el pago a {M}; son $ 299941"
    assert privacy.sanitize("el 2199999100 citado", frozenset(), ruts=frozenset({"219999910011"}), companies=frozenset()) == f"el {M} citado"


@pytest.mark.parametrize("text", ["Proveedor Nº C041112220", "c041112220", "con número C 041112220.-"])
def test_an_identity_number_disguised_as_a_supplier_number(text):
    assert "1112" not in privacy.mask_ci(text)


@pytest.mark.parametrize("text", [
    "pasaporte Nº XZ999901 (Brasil)", "Ppte. 999901111", "Pasaporte italiano X999901", "pasaporte número 99 9999011 (Rusia)", "pasaportes 999901111 y X999902",
    "pasaporte de Brasil Nº XX999901", "pasaporte núm. XZ999901", "pasaporte Nº XZ999901/BR", "pasaporte Nº 99-999011", "pasaportes Nº XZ999901, XZ999902 y XZ999903",
])
def test_passports_are_masked(text):
    assert "9999" not in privacy.sanitize(text, frozenset())


def test_a_passport_word_does_not_take_a_year():
    for text in ("Pasaporte Dorado Lunes 14 de abril de 2025", "pasaporte 2026"):
        assert privacy.sanitize(text, frozenset()) == text


def test_a_supplier_known_only_by_its_rut(full):
    with sqlite3.connect(full) as c:
        c.executemany("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, posible_persona_fisica, nombre_ranking) values (?, 'empresa', ?, ?, ?, 0, ?)",
                      [(i, f"RUT {n}", f"RUT {n}", n, f"RUT {n}") for i, n in ((92, "219999930011"), (93, "219999940011"))])
        c.execute("update resoluciones set texto = texto || ' a favor del proveedor, Nº 2199999300 (RUT 219999930011); RUT 219999940011' where id = 2")
        assert publish.proveedores_sin_nombre(c, frozenset(), "main") == {"219999930011"}
    target = public.serve_db_path()
    publish.build(full, target, publish.load_key(), processes=1)
    rows = sql(mcp_server.HttpConfig(str(target), 60_000), "select nombre || nombre_norm || nombre_ranking, rut from actores where actor_id in (92, 93) order by 1")["rows"]
    assert ["RUT 219999940011" * 3, "219999940011"] in rows and "219999930011" not in str(rows)


def test_which_supplier_numbers_are_of_companies(full):
    texts = {1: " a la empresa Inventada SRL, proveedor Nº 299951; a la Cooperativa Ficticia, acreedor 299952; a favor de Mengano Supuesto, RUT 2199999500, Inventada SRL"
                " a favor de Ficticia S. A. proveedor Nº 299955; a la empresa Inventada S.R.L., número de proveedor 299956; RUT 219999920018, Proveedor N.º 299957",
             2: " a favor del Sr. Mengano Supuesto, proveedor Nº 299953; a la empresa Mengano Supuesto, proveedor Nº 299953",
             3: " fue inscripta como Proveedor en SAP con el Nº 299951; proveedor 2199999200; proveedor 2199999100; proveedor 2199999300",
             4: " a la empresa Mengano Supuesto, proveedor Nº 299954, por servicios de limpieza de la Intendencia"}
    with sqlite3.connect(full) as c:
        c.execute("insert into entities (tipo, valor_norm, nombre, posible_persona_fisica) values ('organizacion', 'MENGANO SUPUESTO', 'Mengano Supuesto', 1)")
        c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, posible_persona_fisica, nombre_ranking) "
                  "values (91, 'empresa', 'x', 'FICTICIA', '219999920018', 0, 'x')")
        for rid, text in texts.items():
            c.execute("update resoluciones set texto = texto || ? where id = ?", (text, rid))
        found = publish.proveedores_empresa(c, frozenset({"219999910011"}), "main")
    assert {n for n in found if n.startswith(("2999", "21999"))} == {"299951", "299952", "299955", "299956", "299957", "2199999200"}


# ------------------------------------------------------------------ the register number of a vehicle

@pytest.mark.parametrize("text", [
    f"matrícula {M}, padrón Nº 903999911", "padrón 903-999-911", "vehículo matrícula SZZ 4111, padrón No. 411222", "vehículo padrón No.411222, matrícula SZZ 4111, ID 411333, hasta",
    "vehículo empadronado con el Nº 4112223", "padrones Nos. 903999911, matrícula SZZ 4111 y 903999912, matrícula SZZ 4112", "padrón 411.222, matrícula SZZ 4111",
    "matrícula Nº SZZ 4111, padrón Nº 411222", "matrícula Nro. SZZ 4111, padrón 411222", "vehículos padrones 411222 y 411223",
    "vehículo matrícula SZZ 4111, ID 411333", "vehículo marca Invento, año 2018, padrón 411222", "padrones Nos. 903999911, 4112223, 4112224, 411225, 411226, 4112227 y 903999912",
])
def test_the_register_number_of_a_vehicle_is_masked(text):
    out = privacy.mask_vehicle_numbers(privacy.mask_plates(text))
    assert M in out and not any(ch.isdigit() for ch in out.replace("año 2018", "")), out


@pytest.mark.parametrize("text", [
    "el predio padrón Nº 411222, sito en la calle Ficticia Nº 4111", "padrones 411222, 411223 y 411224", "un camión en el padrón Nº 411222", "$ 903999911",
    "depósito de vehículos ubicado en el padrón 411222", "40 unidades en el predio empadronado con el Nº 411222", "vehículos en infracción frente al padrón 411222",
    "camión con remolque por la calle Ficticia Nos. 1913 y 1927 (padrones Nos. 41.222 y 411.223)", "repuestos para vehículos, en los predios empadronados con los Nos. 41222 y 411223",
    "inmueble destinado a estacionamiento de vehículos, padrón Nº 411222", "taller mecánico de automóviles para el padrón Nº 411222",
    "inmueble destinado a venta de automóviles, empadronado con el Nº 411222",
])
def test_the_number_of_a_parcel_stays(text):
    assert privacy.mask_vehicle_numbers(privacy.mask_plates(text)) == text


# ------------------------------------------------------------------ the copy

@pytest.fixture
def with_numbers(full):
    texto = ("VISTO: el pago al Sr. Fulano Inventado, proveedor Nº 299941; RESUELVE: pagar a 299941 y transferir el vehículo matrícula SZZ 4111, "
             "padrón Nº 411222, con frente al predio padrón 611999.")
    with sqlite3.connect(full) as c:
        c.execute("update resoluciones set resumen = 'Pago a Fulano Inventado, PROVEEDOR Nº 299941, padrón 903999911.', texto = ? where id = 2", (texto,))
        c.execute("update chunks set texto = 'pagar a 299941 y por el 411222 al Sr. Fulano Inventado' where resolucion_id = 2")
        c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'padron', ?, ?)", [(71, "411222", "411222"), (72, "903999911", "903999911")])
        c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (2, ?, '', ?, 'test')",
                      [(71, "padrón Nº 411222, con"), (72, "Nº 299941, padrón 903999911"), (6, "padrón 611999")])
    return full


def test_no_supplier_or_vehicle_number_is_in_the_copy(with_numbers):
    target = public.serve_db_path()
    metrics = publish.build(with_numbers, target, publish.load_key(), processes=1)
    http = mcp_server.HttpConfig(str(target), 60_000)
    assert metrics["actos_con_proveedor_oculto"] == metrics["actos_con_padron_de_vehiculo_oculto"] == 1
    for statement in ("select resumen || texto from resoluciones where id = 2", "select group_concat(texto) from chunks where resolucion_id = 2",
                      "select group_concat(contexto) from resolucion_entities where resolucion_id = 2",
                      "select group_concat(valor_norm || nombre) from entities where tipo = 'padron'"):
        text = sql(http, statement)["rows"][0][0]
        assert not any(number in text for number in ("299941", "411222", "903999911")), statement
    assert sql(http, "select valor_norm from entities where tipo = 'padron'")["rows"] == [["611999"]]
    assert "611999" in sql(http, "select texto from resoluciones where id = 2")["rows"][0][0]
    with sqlite3.connect(with_numbers) as c:                    # the full database is not touched
        assert "299941" in c.execute("select resumen from resoluciones where id = 2").fetchone()[0]


@pytest.mark.parametrize("function, same, message", [
    ("mask_suppliers", lambda text, *a, **k: text, "supplier number"), ("mask_vehicle_numbers", lambda text, *a, **k: text, "register number")])
def test_publish_refuses_a_copy_with_those_numbers(with_numbers, monkeypatch, function, same, message):
    monkeypatch.setattr(privacy, function, same)
    with pytest.raises(publish.PublishError, match=message):
        publish.build(with_numbers, public.serve_db_path(), publish.load_key(), processes=1)
    assert not public.serve_db_path().exists()


# ------------------------------------------------------------------ an award and its amendments

AWARD = "Se adjudica a la empresa Hilados Ficticios SA la Licitación Abreviada Nº 99990{} por la suma de $ {}.-"


def _run(c):
    entities_job.run_entities(c)
    job.run_facts(c)
    run_aliases(c)
    return job.run_facts(c)


def test_an_amendment_does_not_count_twice(conn):
    _insert(conn, [
        ("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x"),
        ("0061/44", "2044-02-02", "2044-9999-98-000001", "ADJUDICACIÓN. Modificar la Resolución Nº 51/44, por la que se adjudicó a la empresa Hilados Ficticios SA la Licitación Abreviada Nº 999901 por la suma de $ 1.000.-", "x"),
        ("62/44", "2044-02-03", "2044-9999-98-000001", "ADJUDICACIÓN. Modificar la Resolución Nº 61/44, de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 1.000.-", "x"),
        ("52/44", "2044-02-04", "2044-9999-98-000002", "Se adjudica a la empresa Hilados Ficticios SA la Licitación Abreviada Nº 999902.-", "x"),
        ("0066/44", "2044-02-03", "2044-9999-98-000001", "ADJUDICACIÓN. Modificar la Resolución Nº 67/44, de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 1.000.-", "x"),
        ("67/44", "2044-02-03", "2044-9999-98-000001", "ADJUDICACIÓN. Modificar la Resolución Nº 51/44, de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 1.000.-", "x"),
        ("63/44", "2044-02-05", "2044-9999-98-000002", "ADJUDICACIÓN. Modificar la Resolución Nº 52/44, de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 500.-", "x"),
        ("64/44", "2044-02-06", "2044-9999-98-000003", "ADJUDICACIÓN. Modificar la Resolución Nº 7/09, de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 70.-", "x"),
    ])
    _run(conn)
    marked = dict(conn.execute("select numero, modifica_a from v_adjudicaciones"))
    assert marked == {"51/44": None, "0061/44": "51/44", "62/44": "51/44", "0066/44": "51/44", "67/44": "51/44", "52/44": None, "63/44": "52/44", "64/44": None}
    assert conn.execute("select monto from v_actos where numero = '52/44'").fetchone()[0] == 500       # stated only by its amendment
    assert conn.execute("select n_actos, total from v_actor_resumen where grupo = 'compras'").fetchone()[:] == (3, 1570)
    before = [tuple(row) for row in conn.execute("select * from actos order by 1")]
    assert job.run_facts(conn)["partes_escritas"] == 0
    assert [tuple(row) for row in conn.execute("select * from actos order by 1")] == before


def test_an_extension_adds_its_money_unless_it_states_the_same(conn):
    _insert(conn, [
        ("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x"),
        ("61/44", "2044-03-01", "2044-9999-98-000001", "AMPLIACIÓN. Ampliar la Resolución Nº 51/44 de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 300.-", "x"),
        ("62/44", "2044-03-02", "2044-9999-98-000001", "AMPLIACIÓN. Ampliar la Resolución Nº 51/44 de adjudicación a la empresa Hilados Ficticios SA por la suma de $ 1.000.-", "x")])
    _run(conn)
    assert dict(conn.execute("select numero, modifica_a from v_adjudicaciones")) == {"51/44": None, "61/44": None, "62/44": "51/44"}


def test_an_award_given_again_to_another_company_is_another_award(conn):
    _insert(conn, [
        ("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x"),
        ("61/44", "2044-03-01", "2044-9999-98-000001", "ADJUDICACIÓN. Dejar sin efecto la Resolución Nº 51/44 y adjudicar a la empresa Telares Inventados SRL la Licitación Abreviada Nº 999901 por la suma de $ 900.-", "x"),
        ("62/44", "2044-03-02", "2044-9999-98-000001", "Autorizar el pago, modificando la Resolución Nº 51/44, a la empresa Hilados Ficticios SA por la suma de $ 1.000.-", "x")])
    _run(conn)
    assert set(dict(conn.execute("select numero, modifica_a from v_actos")).values()) == {None}


def test_the_part_of_a_possible_natural_person_is_in_the_public_totals(conn, tmp_path):
    texto = ("1º.- Adjudicar la Licitación Abreviada Nº 999901 a las empresas que se detallan: HILADOS FICTICIOS SA, RUT: %s, por la suma de $ 1.000,00. "
             "MENGANO SUPUESTO, RUT: %s, por la suma de $ 3.000,00.-") % (rut(41), rut(42))
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", "ADJUDICACIÓN: se adjudica la Licitación Abreviada Nº 999901 a HILADOS FICTICIOS SA y otra.-", "VISTO: x; RESUELVE: " + texto),
                   ("52/44", "2044-02-02", "2044-9999-98-000002", f"Se adjudica a la empresa Mengano Supuesto, RUT {rut(42)}, la Licitación Abreviada Nº 999902 por la suma de $ 50.-", "x")])
    _run(conn)
    _run(conn)
    tipos = [row[0] for row in conn.execute("select e.tipo from acto_partes ap join entities e on e.id = ap.entity_id where ap.resolucion_id = 1")]
    assert len(tipos) == 2 and "rut" not in tipos


def test_the_principal_of_a_split_award_can_change(conn):
    resumen = "ADJUDICACIÓN: se adjudica la Licitación Abreviada Nº 999901 a las empresas HILADOS FICTICIOS SA y TELARES INVENTADOS SRL.-"
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", resumen, "VISTO: x; RESUELVE: " + _several(rut(41), rut(42)))])
    _run(conn)
    _run(conn)
    first, other = [row[0] for row in conn.execute("select entity_id from acto_partes order by principal desc")]
    conn.execute("update actos set beneficiario_entity_id = ?", (other,))
    job.link_partes(conn)
    assert dict(conn.execute("select entity_id, principal from acto_partes")) == {first: 0, other: 1}


def test_a_query_that_adds_amendments_is_told(conn):
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x")])
    _run(conn)
    assert "modifica_a" in call_tool("sql_query", {"sql": "select sum(monto) from v_adjudicaciones"})["note"]
    assert "note" not in call_tool("sql_query", {"sql": "select sum(monto) from v_adjudicaciones where modifica_a is null"})
    assert "note" not in call_tool("sql_query", {"sql": "select count(*) from v_adjudicaciones"})


# ------------------------------------------------------------------ an award to several companies

def _several(n1, n2, total=""):
    return (f"1º.- Adjudicar la Licitación Abreviada Nº 999901{total} a las empresas que se detallan: HILADOS FICTICIOS SA, RUT: {n1}, por la suma de "
            f"$ 1.000,00 (pesos mil) IVA incluido. TELARES INVENTADOS SRL, RUT Nº {n2}, por la suma de $ 3.000,00 (pesos tres mil) IVA incluido.-")


@pytest.mark.parametrize("text, parts", [
    (_several("219999910011", "219999920018"), [1000, 3000]),
    (_several("219999910011", "219999920018", ", por un monto total de $ 4.000,00,"), [1000, 3000]),
    (_several("219999910011", "219999920018", ", por un monto total de $ 9.000,00,"), []),              # they do not add up
    ("Adjudicar por un monto total de $ 4.000, de los cuales $ 1.000 a la empresa Ficticia SA, proveedor Nº 2199999100 y $ 3.000 a la empresa Otra SRL, proveedor Nº 2199999200.", [1000, 3000]),
    ("Adjudicar $ 1.000 a la empresa Ficticia SA, proveedor Nº 2199999100, y $ 3.000 a la empresa Otra SRL, proveedor Nº 2199999200.", [1000, 3000]),
    ("Adjudicar al consorcio formado por Ficticia SA, RUT 219999910011 y Otra SRL, RUT 219999920018, por $ 4.000.", []),
    ("Adjudicar a Ficticia SA, RUT 219999910011, por $ 4.000 y U$S 20 a Otra SRL, RUT 219999920018.", []),
    ("Adjudicar a Ficticia SA, proveedor Nº 2199999100, por $ 4.000 y aportes al BPS, proveedor Nº 2130541600, por $ 20.", []),
])
def test_the_part_of_each_company(text, parts):
    assert [part[2] for part in ac.reparto(text)] == parts


def test_each_company_of_an_award_gets_its_part(conn):
    n1, n2 = rut(41), rut(42)
    resumen = "ADJUDICACIÓN: se adjudica la Licitación Abreviada Nº 999901 a las empresas HILADOS FICTICIOS SA y TELARES INVENTADOS SRL.-"
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", resumen, "VISTO: x; RESUELVE: " + _several(n1, n2)),
                   ("52/44", "2044-02-02", "2044-9999-98-000002", AWARD.format(2, "50").replace("SA la", f"SA, RUT {n1}, la"), "x")])
    _run(conn)
    _run(conn)
    assert conn.execute("select monto, n_adjudicatarios from v_adjudicaciones where numero = '51/44'").fetchone()[:] == (4000, 2)
    rows = [tuple(row) for row in conn.execute("select actor_rut, principal, monto from v_actor_actos where numero = '51/44' order by monto")]
    assert rows == [(n1, 1, 1000), (n2, 0, 3000)]
    assert dict(conn.execute("select actor_rut, total from v_actor_resumen where grupo = 'compras'")) == {n1: 1050, n2: 3000}
    hechos = call_tool("get_resolucion", {"numero_or_id": "51/44"})["hechos"]
    assert hechos["monto"] == 4000 and [(p["rut"], p["monto"]) for p in hechos["partes"]] == [(n1, 1000), (n2, 3000)]


# ------------------------------------------------------------------ what an act does, and the facts up front

PERMISO = "el permiso para la prestación del servicio de automóviles con taxímetro"


@pytest.mark.parametrize("resumen, efecto", [
    (f"Autorizar la transferencia de {PERMISO} a favor del Sr. Fulano Inventado.", "otorga"),
    (f"Dejar sin efecto la transferencia de {PERMISO} autorizada por Resolución Nº 41/44.", "deja_sin_efecto"),
    (f"Dejar sin efecto la Res. Nº 41/44, autorizar a favor del Sr. Fulano Inventado la transferencia de {PERMISO}.", "reemplaza"),
    (f"PROYECTO DE DECRETO. Se solicita anuencia a la Junta Departamental para autorizar la transferencia de {PERMISO}.", "solicita"),
    ("VIABILIDAD DE USO. Se deja sin efecto la Resolución Nº 41/44 por la cual se otorgó la viabilidad de uso a la Sra. Fulana Inventada.", "deja_sin_efecto"),
    ("VIABILIDAD DE USO. Se deja sin efecto la Resolución Nº 41/44 y se otorga la transferencia de viabilidad de uso a la Sra. Fulana Inventada.", "reemplaza"),
    ("Se aplica una multa de UR 20 a la empresa Ficticia SA.", None),
])
def test_what_the_act_does_with_the_right(resumen, efecto):
    assert classify(resumen).efecto == efecto


@pytest.mark.parametrize("resumen, tipo", [
    ("PROYECTO DE DECRETO - SE SOLICITA ANUENCIA A LA JUNTA DEPARTAMENTAL PARA DESIGNAR CON EL NOMBRE DE BRUNILDA INVENTADA A UNA CALLE.-", True),
    ("Autorizar la bonificación del 50% del canon del puesto de venta Nº 41 con el nombre de fantasía \"Invento\".", False),
    ("NOMBRAMIENTO DE LAS LLAMADAS DE ADMISIÓN A REALIZARSE EL 10 DE OCTUBRE, CON EL NOMBRE DE FULANO INVENTADO.", False),
])
def test_what_names_a_street(resumen, tipo):
    assert (classify(resumen).tipo_acto == "nomenclatura") is tipo


def test_the_facts_come_before_the_text(conn):
    from test_run7 import EXCEPCION
    resuelve = ("Mayor aprovechamiento por la suma de 2.000.000 UI, debiendo realizar el pago correspondiente del 10 % de la suma indicada, "
                "equivalente a U.I. 200.000. Retorno de valorización por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente "
                "del 15 % de la suma indicada, equivalente a 150.000 UI.")
    exp = "2044-9999-98-000001"
    _insert(conn, [("4100/44", "2044-02-01", exp, EXCEPCION, "RESUELVE: " + resuelve),
                   ("4200/44", "2044-04-01", exp, "PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.001 Y SE AUTORIZA LO QUE SE INDICA.-", "RESUELVE: 1.- x")])
    assert "hechos" not in call_tool("get_resolucion", {"numero_or_id": "4200/44"})            # before `reso facts`
    job.run_facts(conn)
    out = call_tool("get_resolucion", {"numero_or_id": "4200/44"})
    assert list(out).index("hechos") < list(out).index("texto") and out["source_url"]
    assert out["hechos"]["urbanismo"]["a_pagar_ui"] == 350000
    assert out["hechos"]["urbanismo"]["componentes_a_pagar_ui"] == [200000, 150000]
    assert [(c["numero"], c["source_url"][:8]) for c in out["hechos"]["caso"]] == [("4100/44", "https://"), ("4200/44", "https://")]


def test_an_expropriation_tells_how_many_parcels(conn):
    from test_run7 import P_EXPR, T_EXPR
    _insert(conn, [("4101/44", "2044-02-01", "2044-9999-98-000001", P_EXPR, "RESUELVE: " + T_EXPR)])
    job.run_facts(conn)
    padrones, n = conn.execute("select padrones, n_padrones from v_expropiaciones").fetchone()
    assert n == len(padrones.split(",")) > 1


def test_every_tool_gives_the_link(conn):
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x"), ("52/44", "2044-02-02", "2044-9999-98-000001", AWARD.format(2, "1.000"), "x")])
    _run(conn)
    url = {"51/44": "https://example.invalid/1", "52/44": "https://example.invalid/2"}
    actor = call_tool("entity_resolutions", {"name": "Hilados Ficticios SA"})
    lists = [call_tool("search_resoluciones", {"query": "hilados", "mode": "keyword"})["results"], call_tool("count_resoluciones", {"query": "hilados"})["sample"],
             actor["resoluciones"], actor["actor"]["actos"], [call_tool("get_resolucion", {"numero_or_id": "51/44"})]]
    for rows in lists:
        assert rows and all(row["source_url"] == url[row["numero"]] for row in rows)


@pytest.mark.parametrize("where", [
    "(resoluciones_fts match 'taxi' or r.numero = '9/44')", "(r.numero = '9/44' or resoluciones_fts match 'taxi')"])
def test_hint_for_two_matches_joined_with_or(conn, where):
    _insert(conn, [("51/44", "2044-02-01", "2044-9999-98-000001", AWARD.format(1, "1.000"), "x")])
    statement = f"select r.numero from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid where {where}"
    assert "single MATCH" in call_tool("sql_query", {"sql": statement})["error"]["hint"]
    fixed = statement.replace(where, "resoluciones_fts match '\"taxi\" OR \"adjudica\"'")
    assert call_tool("sql_query", {"sql": fixed})["rows"] == [["51/44"]]
    assert not core._MATCH_OR_RE.search(fixed)
