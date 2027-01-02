"""facts-v3: action and motive of closures, transport permits and observed spending, integer `anio`,
colon-millions amounts, the undefined-alias hint, street names and spacing aliases.
Every name, number, company and address below is invented."""
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import entities as entities_job
from pipeline.jobs import facts as job
from pipeline.tools import call_tool, core
from pipeline.transforms import acto_classifier as ac
from pipeline.transforms import entity_extractor as ee


def classify(resumen, texto="", numero="4100/26", **kw):
    return ac.classify(numero=numero, resumen=resumen, texto=texto or resumen, **kw)


# ------------------------------------------------------------------ observed spending: the legal ground

OBS = "RESULTANDO: que el Contador Delegado del Tribunal de Cuentas de la República observó el gasto "
REITERA = "; CONSIDERANDO: lo previsto en los artículos 211 literal B) de la Constitución y 114 del TOCAF; RESUELVE: reiterar."


@pytest.mark.parametrize("texto, motivos", [
    (OBS + "por contravenir lo dispuesto en el Art. 33º (Procedimiento) del TOCAF" + REITERA, ["tocaf_33"]),
    (OBS + "por contravenir lo dispuesto en el artículo Nº 86 de la Constitución de la República y en el artículo 13º "
           "(ejercicio) del TOCAF" + REITERA,
     ["tocaf_13", "constitucion_86"]),
    (OBS + "por contravenir lo dispuesto en el Art. 15 (Déficit) del TOCAF" + REITERA, ["tocaf_15"]),
    (OBS + "por contravenir el artículo 211 literal B) de la Constitución (Principio de Ejecución)" + REITERA,
     ["constitucion_211_ejecucion"]),
    (OBS + "por contravenir lo dispuesto en el artículo 13o. del TOCAF" + REITERA, ["tocaf_13"]),
    (OBS + "por contravenir lo dispuesto en el Art. 74 del TOCAF" + REITERA, ["tocaf_otro"]),
    (OBS + "por derivar de un contrato ya observado" + REITERA, ["observacion_previa"]),
    # 211 B and 114 TOCAF cited to reiterate are the mechanism, never a ground
    ("RESULTANDO: que se trata de un gasto observado de acuerdo a lo previsto en el artículo 211 literal B) "
     "de la Constitución y 114 del TOCAF; RESUELVE: reiterar el gasto.", ["no_indicado"]),
    (OBS + "emergente de la compra" + REITERA, ["no_indicado"]),
    # the article under which the purchase was made is not the ground of the observation
    ("VISTO: la compra realizada al amparo del artículo 33 literal D) del TOCAF; " + OBS +
     "por contravenir lo dispuesto en el Art. 15 del TOCAF" + REITERA, ["tocaf_15"]),
    ("", ["no_indicado"]),
    # facts-v4: the delegate's glossed ground, wherever it stands (no verb of observing next to it)
    ("RESULTANDO: que el gasto de $ 100.000 a favor de Ficticia SA fue intervenido con reparos; que corresponde su "
     "reiteración por el artículo 33 del TOCAF (Procedimiento)" + REITERA, ["tocaf_33"]),
    ("RESUELVE: 1º.- Reiterar el gasto de $ 100.000 a favor de Ficticia SA, por el artículo 13 del TOCAF (Ejercicio) "
     "y el artículo 15 del TOCAF (Disponibilidad).", ["tocaf_13", "tocaf_15"]),
    ("RESUELVE: reiterar el pago por el artículo 86 de la Constitución de la República (Gasto no previsto en el "
     "presupuesto) y por el Art. 33º (Procedimiento) del TOCAF.", ["tocaf_33", "constitucion_86"]),
    (OBS + "por el artículo 33 del TOCAF (Procedimiento)" + REITERA, ["tocaf_33"]),
    # article 33 as the basis of the purchase stays out: no gloss, or a gloss that is not the delegate's
    ("VISTO: la compra directa por el artículo 33 del TOCAF, literal D), numeral 10; " + OBS + "emergente" + REITERA,
     ["no_indicado"]),
    ("VISTO: la contratación amparada por el artículo 33 del TOCAF (literal D, numeral 10) a Ficticia SA; RESUELVE: "
     "reiterar el gasto.", ["no_indicado"]),
    ("VISTO: la compra hecha por el artículo 33 del TOCAF (procedimiento de compra directa por excepción); RESUELVE: "
     "reiterar el gasto.", ["no_indicado"]),
    ("VISTO: la compra hecha por el artículo 33 literal D numeral 10 del TOCAF, " + OBS[12:] +
     "por contravenir el artículo 211 literal B) de la Constitución (Principio de Ejecución)" + REITERA,
     ["constitucion_211_ejecucion"]),
    ("RESUELVE: reiterar el gasto por el artículo 15 del Texto Ordenado de Contabilidad y Administración Financiera "
     "(Déficit).", ["tocaf_15"]),
])
def test_motivos_gasto(texto, motivos):
    found = ac.motivos_gasto(texto)
    assert found == motivos and set(found) <= set(ac.MOTIVOS_GASTO)


def test_reiteration_carries_its_grounds():
    acto = classify("Se reitera el gasto de $ 100.000 a favor de Ficticia SA.",
                    OBS + "por contravenir lo dispuesto en los Arts. 33 y 13 del TOCAF" + REITERA)
    assert acto.tipo_acto == "reiteracion_gasto"
    assert acto.motivos == ["tocaf_33", "tocaf_13"] and acto.motivo == "tocaf_33,tocaf_13"
    assert classify("Se autoriza licencia a la funcionaria Brunilda Ayçaguer.").motivos in (None, [])


# ------------------------------------------------------------------ closures

@pytest.mark.parametrize("resumen, resultando, subtipo, accion, motivo", [
    # filed under the tema CLAUSURAS: an amendment of the closure, not a new one
    ("Se modifica la Resolución Nº 9002/26 de 16/07/26, estableciendo que donde dice Pasaje Ficticio 1236 debe decir 1238.",
     "que se padeció error en el número de puerta;", None, "modificacion", None),
    ("Se clausura preventivamente el local destinado a almacén sito en Pasaje Ficticio 1234.",
     "que el local carece de habilitación de Regulación Alimentaria;", "preventiva", "clausura", "habilitacion_alimentaria"),
    ("Se clausura el local destinado a salón de fiestas sito en Pasaje Ficticio 1236.",
     "que se constataron ruidos molestos provenientes del local;", None, "clausura", "ruidos_molestos"),
    ("Se clausura el local destinado a depósito sito en Pasaje Ficticio 1238.",
     "que existe riesgo de incendio según el informe técnico;", None, "clausura", "seguridad"),
    ("Se clausura el local destinado a taller sito en Pasaje Ficticio 1240.",
     "que no cuenta con viabilidad de uso;", None, "clausura", "uso_no_autorizado"),
    ("Se clausura el local destinado a gimnasio sito en Pasaje Ficticio 1242.",
     "que funciona sin las habilitaciones correspondientes;", None, "clausura", "falta_habilitacion"),
    ("Se clausura el local destinado a quiosco sito en Pasaje Ficticio 1244.",
     "que la situación se mantiene incambiada;", None, "clausura", "otros"),
    ("Se levanta la clausura dispuesta por Resolución Nº 9001/26 del local sito en Pasaje Ficticio 1234.",
     "que el local obtuvo la habilitación de Regulación Alimentaria;", None, "levantamiento", None),
    # facts-v4: wordings that fell into 'otros'
    ("Clausurar el establecimiento sito en Bvar. Ficticio 1246 y aplicar una multa de UR 10 a la empresa Ficticia SA.",
     "que funciona sin las habilitaciones correspondientes;", None, "clausura", "falta_habilitacion"),
    ("Convalidar la clausura dispuesta por el Servicio por Resolución Nº 9003/26 del local sito en Pasaje Ficticio 1248.",
     "que se constataron ruidos molestos provenientes del local;", None, "clausura", "ruidos_molestos"),
    ("Se levanta provisoriamente, por el término de 30 días, la clausura dispuesta por Resolución Nº 9001/26.",
     "que el local inició el trámite de habilitación;", None, "levantamiento", None),
    ("Se levanta provisoriamente la clausura dispuesta por Resolución Nº 9001/26 del local sito en Pasaje Ficticio 1234.",
     "que el local inició el trámite de habilitación;", None, "levantamiento", None),
])
def test_closure_action_and_motive(resumen, resultando, subtipo, accion, motivo):
    acto = classify(resumen, f"VISTO: las actuaciones; RESULTANDO: {resultando} CONSIDERANDO: lo informado; RESUELVE: {resumen}",
                    tema="CLAUSURAS")
    assert acto.tipo_acto == "clausura" and (acto.accion, acto.motivo) == (accion, motivo)
    assert acto.accion in ac.ACCIONES["clausura"] and (motivo is None or motivo in ac.MOTIVOS_CLAUSURA)
    if subtipo:
        assert acto.subtipo == subtipo


def test_closure_wordings_of_v4_keep_type_and_outcome():
    # typed by the summary alone (no tema): a lifting with an adverb, and the verb swallowed by a false label
    lifted = classify("Se levanta provisoriamente la clausura dispuesta por Resolución Nº 9001/26 del local sito en Pasaje Ficticio 1234.")
    assert (lifted.tipo_acto, lifted.accion, lifted.resultado, lifted.resolucion_origen) == ("clausura", "levantamiento", "deja_sin_efecto", "9001/26")
    closed = classify("Clausurar el establecimiento sito en Bvar. Ficticio 1246 y aplicar una multa de UR 10 a la empresa Ficticia SA.")
    assert (closed.tipo_acto, closed.accion, closed.resultado) == ("clausura", "clausura", "sanciona")
    valid = classify("Convalidar la clausura dispuesta por el Servicio por Resolución Nº 9003/26.", tema="CLAUSURAS")
    assert (valid.tipo_acto, valid.accion, valid.resultado) == ("clausura", "clausura", "sanciona")
    # a lifting that is not about a closure keeps its outcome and gets no closure action
    other = classify("Se levanta provisoriamente la suspensión del permiso de feria otorgado a Ficticia SA.")
    assert other.tipo_acto != "clausura" and other.accion != "levantamiento"
    assert ac.EXTRACTOR == "facts-v11"


def test_closing_a_disciplinary_file_is_not_a_closure():
    acto = classify("Se clausura y archiva el procedimiento disciplinario instruido al funcionario Sr. Ulises Irigoitía.")
    assert acto.tipo_acto == "sumario" and acto.accion is None


# ------------------------------------------------------------------ transport permits

@pytest.mark.parametrize("resumen, subtipo, accion", [
    ("Se autoriza la transferencia del permiso para la prestación del servicio de automóviles con taxímetro "
     "identificado con la matrícula STX 0000.", "taxi", "transferencia"),
    ("Se formaliza la transferencia del permiso para la prestación del servicio de automóviles con taxímetro "
     "identificado con la matrícula STX 0000.", "taxi", "formalizacion"),
    ("Se revoca el permiso para la prestación del servicio de automóviles con taxímetro identificado con la "
     "matrícula STX 0000.", "taxi", "revocacion"),
    ("Se autoriza la transferencia del permiso para la prestación del servicio de remise identificado con la "
     "matrícula SRE 0000.", "remise", "transferencia"),
    ("Se revoca el permiso para la prestación del servicio de remise identificado con la matrícula SRE 0000.",
     "remise", "revocacion"),
    ("Se autoriza la continuidad del permiso de taxi identificado con la matrícula STX 0000.", "taxi", "continuidad"),
    ("Se modifica la Resolución Nº 9003/26 que autorizó la transferencia del permiso de taxi matrícula STX 0000.",
     "taxi", "modificacion"),
])
def test_transport_permit_action_and_vehicle(resumen, subtipo, accion):
    acto = classify(resumen)
    assert (acto.tipo_acto, acto.subtipo, acto.accion) == ("permiso_transporte", subtipo, accion)
    assert acto.accion in ac.ACCIONES["permiso_transporte"] and acto.motivo is None


# ------------------------------------------------------------------ the job, the table and the views

CIERRE = "Se clausura preventivamente el local destinado a almacén sito en Pasaje Ficticio 1234."
ROWS = [
    # unid, numero, fecha, expediente, resumen, texto
    ("g1", "9001/44", "2044-03-01", "2044-9999-98-000001", CIERRE,
     f"RESULTANDO: que el local carece de habilitación de Regulación Alimentaria; CONSIDERANDO: lo informado; RESUELVE: {CIERRE}"),
    ("g2", "9050/44", "2044-04-01", "2044-9999-98-000001",
     "Se levanta la clausura dispuesta por Resolución Nº 9001/44 del local sito en Pasaje Ficticio 1234.", None),
    ("g3", "9060/44", "2044-04-02", "2044-9999-98-000002",
     "Se levanta la clausura dispuesta por Resolución Nº 8000/43 del local sito en Pasaje Ficticio 1300.", None),
    ("g4", "9100/44", "2044-05-01", "2044-9999-98-000003", "Se reitera el gasto de $ 100.000 a favor de Ficticia SA.",
     OBS + "por contravenir lo dispuesto en los Arts. 33 y 13 del TOCAF" + REITERA),
    ("g5", "9101/45", "2045-01-10", "2045-9999-98-000004", "Se reitera el gasto de $ 20:097,792,00 a favor de Ficticia SA.",
     OBS + "por contravenir lo dispuesto en el Art. 33º del TOCAF" + REITERA),
    ("g6", "9102/45", "2045-01-11", "2045-9999-98-000005", "Se reitera el gasto de $ 50.000 a favor de Ilusoria SRL.",
     "RESULTANDO: que se trata de un gasto observado de acuerdo a lo previsto en el artículo 211 literal B) de la "
     "Constitución; RESUELVE: reiterar el gasto."),
    ("g7", "9200/45", "2045-02-01", "2045-9999-98-000006",
     "Se autoriza la transferencia del permiso para la prestación del servicio de remise identificado con la matrícula SRE 0000.",
     None),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    core._schema_cache.clear()
    connection = db.connect()
    for unid, numero, fecha, expediente, resumen, texto in ROWS:
        connection.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"https://example.invalid/{unid}"))
        connection.execute(
            "insert into resoluciones (unid, numero, fecha, expediente, resumen, texto, payload_hash, source_url) "
            "values (?, ?, ?, ?, ?, ?, ?, ?)",
            (unid, numero, fecha, expediente, resumen, texto or "RESUELVE:\n1.- " + resumen, unid,
             f"https://example.invalid/{unid}"))
    connection.commit()
    job.run_facts(connection)
    yield connection
    connection.close()


def test_grounds_are_stored_and_counted_with_one_group_by(conn):
    counts = dict(conn.execute("select motivo, count(*) from v_gasto_observado_motivos group by 1").fetchall())
    assert counts == {"tocaf_33": 2, "tocaf_13": 1, "no_indicado": 1}            # overlap: 4 rows, 3 acts
    assert conn.execute("select count(distinct resolucion_id) from v_gasto_observado_motivos").fetchone()[0] == 3
    assert conn.execute("select count(*) from acto_motivos").fetchone()[0] == 4
    row = conn.execute("select * from v_gasto_observado_motivos where numero = '9100/44' and motivo = 'tocaf_13'").fetchone()
    assert (row["motivos"], row["anio"], row["monto"], row["moneda"]) == ("tocaf_33,tocaf_13", 2044, 100000.0, "UYU")
    assert row["source_url"] == "https://example.invalid/g4"
    # the amount written with a colon after the millions
    assert conn.execute("select monto from v_actos where numero = '9101/45'").fetchone()[0] == 20097792.0
    # a re-run replaces the rows, it does not add to them
    job.run_facts(conn, rebuild=True)
    assert conn.execute("select count(*) from acto_motivos").fetchone()[0] == 4


def test_lifting_takes_the_motive_of_its_closure(conn):
    rows = {r["numero"]: (r["accion"], r["motivo"]) for r in conn.execute(
        "select numero, accion, motivo from v_actos where tipo_acto = 'clausura'")}
    assert rows == {
        "9001/44": ("clausura", "habilitacion_alimentaria"),
        "9050/44": ("levantamiento", "habilitacion_alimentaria"),     # copied from 9001/44
        "9060/44": ("levantamiento", None),                           # its closure is not loaded
    }
    assert conn.execute("select subtipo, accion from v_actos where tipo_acto = 'permiso_transporte'").fetchall()[0][:] == (
        "remise", "transferencia")
    assert [r[1] for r in conn.execute("pragma table_info(v_actos)")][-14:-9] == ["accion", "motivo", "actor_rut", "efecto", "modifica_a"]


def test_anio_matches_as_number_and_as_text(conn):
    for view in ("v_actos", "v_gasto_observado_motivos"):
        for literal in ("2045", "'2045'"):
            n = conn.execute(f"select count(*) from {view} where tipo_acto = 'reiteracion_gasto' and anio = {literal}"
                             if view == "v_actos" else f"select count(distinct resolucion_id) from {view} where anio = {literal}"
                             ).fetchone()[0]
            assert n == 2, (view, literal)
    assert conn.execute("select anio, count(*) from v_actos group by 1 order by 1").fetchall()[0][:] == (2044, 4)
    assert conn.execute("select count(*) from v_actos where anio in (2044, 2045)").fetchone()[0] == 7
    assert conn.execute("select count(*) from v_actos where anio between '2044' and '2044'").fetchone()[0] == 4


def test_existing_actos_table_gets_the_new_columns(conn):
    conn.execute("drop view v_gasto_observado_motivos")
    conn.execute("drop view v_actos")
    for view in ("v_partes_por_tipo", "v_ranking_gasto_observado", "v_prescripciones_deuda", "v_actor_resumen", "v_actor_resumen_anual", "v_actor_actos"):
        conn.execute(f"drop view {view}")
    conn.execute("alter table actos drop column accion")
    conn.execute("alter table actos drop column motivo")
    conn.execute("drop table acto_motivos")
    conn.execute("update actos set extractor = 'facts-v2'")
    conn.commit()
    metrics = job.run_facts(conn)                                # the version bump re-extracts every resolution
    assert metrics["resolutions"] == len(ROWS)
    assert conn.execute("select count(*) from v_gasto_observado_motivos").fetchone()[0] == 4
    assert conn.execute("select count(*) from v_actos where accion = 'levantamiento'").fetchone()[0] == 2


def test_describe_schema_lists_actions_and_motives(conn):
    result = call_tool("describe_schema", {})
    assert result.get("ok", True) is not False
    schema = result.get("result", result)
    codes = schema["code_values"]
    assert codes["accion_clausura"]["values"] == ["levantamiento", "clausura"]
    assert codes["motivo_clausura"]["values"] == ["habilitacion_alimentaria"]
    assert codes["accion_permiso_transporte"]["values"] == ["transferencia"]
    assert set(codes["motivo_gasto_observado"]["values"]) == {"tocaf_33", "tocaf_13", "no_indicado"}
    assert "v_gasto_observado_motivos" in schema["views"]


# ------------------------------------------------------------------ the hint for an alias the query does not define

def _hint(sql):
    result = call_tool("sql_query", {"sql": sql})
    error = result["error"]
    assert error["type"] == "sqlite_error"
    return error["hint"]


def test_undefined_alias_hint_names_the_defined_ones(conn):
    hint = _hint("select r.numero, a.tipo_acto from v_actos a where a.tipo_acto = 'clausura'")
    assert "alias r is not defined" in hint and "a (v_actos)" in hint and "write a.numero" in hint
    assert "describe_schema" not in hint
    hint = _hint("select r.texto from v_actos a where a.tipo_acto = 'clausura'")
    assert "alias r is not defined" in hint and "join resoluciones r on r.id = a.resolucion_id" in hint
    hint = _hint("select x.numero from v_actos")
    assert "alias x is not defined" in hint and "v_actos" in hint and "write v_actos.numero" in hint
    # a defined alias and a wrong column keep the hint that lists the real columns
    hint = _hint("select a.nope from v_actos a")
    assert "not defined" not in hint and "v_actos has no column nope" in hint
    # a quoted 'r.' inside a string is not an alias
    hint = _hint("select m.numero from v_actos a where a.resumen like 'from resoluciones m %'")
    assert "alias m is not defined" in hint and "a (v_actos)" in hint


# ------------------------------------------------------------------ amounts, street names, spacing

@pytest.mark.parametrize("currency, number, expected", [
    ("$", "20:097,792,00", "UYU 20097792.00"),
    ("$", "1:620,000", "UYU 1620000.00"),
    ("$", "2:300:150,400,oo", "UYU 2300150400.00"),
    ("$", "7:413.430,40", "UYU 7413430.40"),         # the notation that already worked
    ("$", "129.777,30", "UYU 129777.30"),
    ("$", "1.500", "UYU 1500.00"),
])
def test_colon_millions_amounts(currency, number, expected):
    assert ee.norm_monto(currency, number) == expected


def test_colon_millions_amount_is_extracted_whole():
    mentions = ee.extract_entities("RESUELVE: 1.- Reiterar el gasto de $ 20:097,792,00 a favor de Ficticia S.A.-")
    assert [m.valor_norm for m in mentions if m.tipo == "monto"] == ["UYU 20097792.00"]


@pytest.mark.parametrize("text", [
    "el inmueble sito en Av. Dr. Evaristo Mendizábal 1234 de esta ciudad;",
    "con frente a la Avda. Gral. Evaristo Mendizábal y a la calle Ficticia;",
    "en la intersección de las avenidas Dr. Evaristo Mendizábal y Dra. Brunilda Ayerza;",
    "sobre Bv. Gral. Evaristo Mendizábal esquina Rbla. Dr. Leandro Iturralde;",
    "por Cno. Cnel. Evaristo Mendizábal, padrón Nº 999001;",
])
def test_a_street_named_after_a_person_is_not_a_person(text):
    assert not [m for m in ee.extract_entities(text) if m.tipo == "persona"]


def _add(conn, n, texto):
    unid = f"{n:032x}"
    conn.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (unid,))
    conn.execute("insert into resoluciones (id, unid, numero, fecha, resumen, texto, payload_hash) "
                 "values (?, ?, ?, '2044-05-01', 'Resumen inventado.', ?, ?)", (n, unid, f"{n}/44", texto, unid))
    conn.commit()


@pytest.fixture
def empty(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "e.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "RAW_DATA_DIR", tmp_path / "raw")
    core._schema_cache.clear()
    connection = db.connect()
    yield connection
    connection.close()


def test_spacing_alias_links_only_the_same_letters_and_suffix(empty):
    conn = empty
    texts = [
        "VISTO: la compra a la empresa Q y Z Ingenieros S.R.L. de repuestos;",
        "VISTO: la compra a la empresa QyZ Ingenieros S.R.L. de repuestos;",
        "VISTO: la compra a la empresa Nuevo Molino S.A. de harina;",
        "VISTO: la compra a la empresa Nuevomolino S.A. de harina;",
        "VISTO: la compra a la empresa Nuevomolino S.R.L. de harina;",          # another legal form: not merged
        "VISTO: la compra a la empresa Ruta 1 2 S.A. de carteles;",
        "VISTO: la compra a la empresa Ruta 12 S.A. de carteles;",              # digits apart: another name
    ]
    for n, texto in enumerate(texts, start=1):
        _add(conn, n, texto)
    entities_job.run_entities(conn)
    metrics = aliases_job.run_aliases(conn)
    names = {r["id"]: r["valor_norm"] for r in conn.execute("select id, valor_norm from entities")}
    links = {frozenset((names[r["entity_id"]], names[r["canonical_id"]]))
             for r in conn.execute("select * from entity_aliases where method = 'espacios'")}
    compact = {frozenset(n.replace(" ", "") for n in pair) for pair in links}
    assert len(links) == 2 and metrics["groups_by_method"].get("espacios") == 2
    assert all(len(pair) == 1 for pair in compact)                               # only the spacing differs
    assert not any("RUTA" in n for pair in links for n in pair)
    assert not any(n.endswith("SRL") and "MOLINO" in n for pair in links for n in pair)


def test_recheck_restores_only_the_resolutions_whose_mentions_changed(empty):
    conn = empty
    _add(conn, 1, "VISTO: la gestión de la funcionaria Sra. Brunilda Ayerza Sosa, de la Unidad Ficticia;")
    _add(conn, 2, "VISTO: la compra a la empresa Viveros Ilusorios S.R.L. de plantines;")
    entities_job.run_entities(conn)
    kept = conn.execute("select id from entities where tipo = 'organizacion'").fetchone()[0]
    assert entities_job.changed_ids(conn) == []
    assert entities_job.run_entities(conn, recheck=True)["rechecked_changed"] == 0
    # what an older rule would have stored: a street read as a person in resolution 1
    conn.execute("insert into entities (tipo, valor_norm, nombre) values ('persona', 'EVARISTO MENDIZABAL', 'Evaristo Mendizábal')")
    wrong = conn.execute("select id from entities where valor_norm = 'EVARISTO MENDIZABAL'").fetchone()[0]
    conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
                 "values (1, ?, '', 'Av. Dr. Evaristo Mendizábal', ?)", (wrong, entities_job.EXTRACTOR))
    conn.commit()
    assert entities_job.changed_ids(conn) == [1]
    metrics = entities_job.run_entities(conn, recheck=True)
    assert metrics["rechecked_changed"] == 1
    assert conn.execute("select count(*) from resolucion_entities where entity_id = ?", (wrong,)).fetchone()[0] == 0
    assert conn.execute("select id from entities where tipo = 'organizacion'").fetchone()[0] == kept
    assert entities_job.changed_ids(conn) == []
