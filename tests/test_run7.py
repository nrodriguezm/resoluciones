"""Findings of the seventh graded replay: who asks for a prescription, price exemptions in words, expropriation cases,
the hand-reviewed names, RUT-only actors, applied fines and the counted plates. Every name, number, plate, RUT and
address below is invented."""
import csv
import re

import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import facts as job
from pipeline.search import query as q
from pipeline.tools import public
from pipeline.transforms import acto_classifier as ac
from pipeline.transforms import registro_rut as rr


def classify(resumen, resuelve="", visto="las actuaciones", numero="4100/44", **kw):
    texto = f"VISTO: {visto}; CONSIDERANDO: lo informado; EL INTENDENTE DE MONTEVIDEO RESUELVE: {resuelve or resumen}"
    return ac.classify(numero=numero, resumen=resumen, texto=texto, **kw)


def rut(n: int) -> str:
    for base in range(n * 1000, n * 1000 + 100):
        for digit in "0123456789":
            if rr.rut_valido(candidate := f"21{base:06d}001{digit}"):
                return candidate
    raise AssertionError


# ------------------------------------------------------------------ who asked for the prescription

PRESCRIPCION = "Se declara la prescripción de los adeudos del tributo de Patente de Rodados, padrón 990001."


@pytest.mark.parametrize("visto, key", [
    ("la gestión del Sr. Fulano Ficticio Inventado por la que solicita la prescripción de los adeudos",
     ("persona", "FULANO FICTICIO INVENTADO")),
    ("las presentes actuaciones promovidas por la Sra. Mengana Ficticia Pérez, relacionadas con la prescripción",
     ("persona", "MENGANA FICTICIA PEREZ")),
    ("la gestión de la empresa Hilados Ficticios S.A. por la que solicita la prescripción",
     ("organizacion", "HILADOS FICTICIOS SA")),
    ("la gestión del Sr. Fulano Ficticio Inventado en representación de la empresa Hilados Ficticios S.A. por la que solicita",
     ("organizacion", "HILADOS FICTICIOS SA")),
    ("la gestión de la Dra. Mengana Ficticia Pérez, representando a la empresa Hilados Ficticios S.A., por la que solicita",
     ("organizacion", "HILADOS FICTICIOS SA")),
    ("la gestión del Sr. Fulano Ficticio Inventado en calidad de presidente de la empresa Hilados Ficticios S.A. por la que solicita",
     ("organizacion", "HILADOS FICTICIOS SA")),
    ("la gestión de la empresa Hilados Ficticios S.A. y del Sr. Fulano Ficticio Inventado por la que solicitan",
     ("organizacion", "HILADOS FICTICIOS SA")),
    ("la gestión de la Sra. Mengana Ficticia Pérez, en su calidad de heredera del Sr. Fulano Ficticio Inventado, por la que solicita",
     ("persona", "MENGANA FICTICIA PEREZ")),
    ("la gestión del Sr. Fulano Ficticio Inventado, apoderado de la Sra. Mengana Ficticia Pérez, por la que solicita",
     ("persona", "MENGANA FICTICIA PEREZ")),
])
def test_petitioner_of_a_prescription(visto, key):
    acto = classify(PRESCRIPCION, visto=visto)
    assert acto.tipo_acto == "prescripcion" and acto.beneficiario_key == key and "parte:visto" in acto.reglas


@pytest.mark.parametrize("visto", [
    "la gestión del Sr. Fulano Ficticio Inventado en representación de su tía por la que solicita la prescripción",
    "la solicitud de prescripción de multas presentada en relación a las contravenciones de los vehículos que se detallan",
    "la solicitud de prescripción de los adeudos de la cuenta que fue del Sr. Fulano Ficticio Inventado",
    "las actuaciones promovidas por la funcionaria Mengana Ficticia Pérez, relacionadas con la prescripción",
    "el informe del Dr. Fulano Ficticio Inventado sobre la prescripción de adeudos",
])
def test_no_petitioner_is_guessed(visto):
    acto = classify(PRESCRIPCION, visto=visto)
    assert acto.beneficiario_key is None and "parte:visto" not in acto.reglas


def test_only_a_prescription_reads_the_petitioner():
    acto = classify("Se autoriza la viabilidad de uso para depósito en la calle Inventada 1.",
                    visto="la gestión del Sr. Fulano Ficticio Inventado por la que solicita la viabilidad")
    assert "parte:visto" not in acto.reglas


# ------------------------------------------------------------------ exemption from the precio compensatorio

EXCEPCION = ("PROYECTO DE DECRETO - SE REMITE A LA JUNTA DEPARTAMENTAL UN PROYECTO DE DECRETO PARA AUTORIZAR APARTAMIENTOS "
             "NORMATIVOS EN EL PADRÓN Nº 990002.-")


@pytest.mark.parametrize("resuelve, pct", [
    ("Establécese que le alcanza lo establecido en el Art. D.223.40.7 del Volumen IV, por lo que no le corresponde el pago "
     "del precio compensatorio.", 100),
    ("Establécese que le corresponde la exoneración del pago de precio compensatorio.", 100),
    ("Facúltase a exonerar el pago del precio compensatorio.", 100),
    ("Facúltase a exonerar 50% del precio compensatorio.", 50),
    ("Establécese que no le corresponde la exoneración del pago de precio compensatorio.", None),
    ("No exonerar el pago del precio compensatorio.", None),
    # nothing is due, so nothing is exempted
    ("Establécese que no le corresponde el pago de precio compensatorio por no variar la edificabilidad.", None),
    # a price is fixed: the exemption was of a part that the act does not state
    ("Le corresponde la exoneración del pago de precio compensatorio de un sector. Establécese el precio compensatorio en "
     "U.I. 10.000.", None),
])
def test_price_exemption_in_words(resuelve, pct):
    assert classify(EXCEPCION, resuelve).urbanismo.exoneracion_pct == pct


def test_an_exemption_only_asked_for_is_not_granted():
    acto = classify(EXCEPCION, "Autorízanse los apartamientos.",
                    visto="la solicitud de exonerar el pago del precio compensatorio en el padrón Nº 990002")
    assert acto.urbanismo.exoneracion_pct is None


@pytest.mark.parametrize("resuelve, pct, ui, exoneracion", [
    ("Establécese mayor aprovechamiento por la suma de U.I. 1.000.000 (un millón), debiendo los solicitantes realizar el pago "
     "correspondiente del 10% de la suma indicada, equivalente a U.I. 100.000,5 (cien mil), por concepto de precio compensatorio.", 10, 100000.5, None),
    ("Mayor aprovechamiento por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente al 15 % de la suma indicada, "
     "equivalente a U.I. 150:000 por concepto de precio compensatorio.", 15, 150000, None),
    # two concepts: the percentage of the first price, both amounts
    ("Mayor aprovechamiento por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente del 10% de la suma indicada, equivalente "
     "a U.I. 100.000. Retorno de valorización por la suma de U.I. 200.000, debiendo realizar el pago correspondiente del 15% de la suma "
     "indicada, equivalente a U.I. 30.000.", 10, 130000, None),
    ("Aplicación de retorno de valorización por la suma de U.I. 200.000 (doscientos mil), debiendo los solicitantes realizar el pago "
     "correspondiente del 15 % de la suma indicada, equivalente a U.I. 30.000.", 15, 30000, None),
    # the amount is not readable: computed
    ("Mayor aprovechamiento por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente del 8% de la suma indicada.", 8, 80000, None),
    ("Mayor aprovechamiento, debiendo los solicitantes realizar el pago de U.I. 84.000 (ochenta y cuatro mil), por concepto de precio compensatorio.",
     None, 84000, None),
    ("Mayor aprovechamiento por la suma de U.I. 1.000.000, debiendo realizar el pago correspondiente del 10% de la suma indicada, equivalente "
     "a U.I. 100.000. ARTÍCULO 3. Facúltase a otorgar una reducción del precio compensatorio del 50%.", 10, 100000, 50),
    ("Mayor aprovechamiento por la suma de U.I. 1.000.000. La multa es equivalente al 150 % del precio compensatorio.", None, None, None),
])
def test_what_is_paid_is_a_percentage_of_the_appraisal(resuelve, pct, ui, exoneracion):
    u = classify(EXCEPCION, resuelve).urbanismo
    assert (u.a_pagar_pct, u.a_pagar_ui, u.exoneracion_pct) == (pct, ui, exoneracion)


def test_the_appraisal_of_a_retorno_de_valorizacion_is_read():
    u = classify(EXCEPCION, "Aplicación de retorno de valorización por la suma de U.I. 200.000, debiendo realizar el pago correspondiente del 15 % "
                            "de la suma indicada, equivalente a U.I. 30.000.").urbanismo
    assert u.precio_compensatorio == 200000


def test_the_view_gives_the_net_amount_and_the_new_columns(conn):
    _insert(conn, [("4100/44", "2044-02-01", "2044-9999-98-000001", EXCEPCION, "RESUELVE: 1.- x")])
    job.run_facts(conn)
    conn.execute("insert or replace into acto_urbanismo (resolucion_id, tipo_modificacion, precio_compensatorio, exoneracion_pct, a_pagar_pct, a_pagar_ui) "
                 "values (1, 'otros', 1000000, 50, 10, 100000)")
    assert tuple(conn.execute("select precio_compensatorio_ui, a_pagar_pct, a_pagar_ui from v_excepciones_urbanisticas").fetchone()) == (1000000, 10, 50000)
    assert conn.execute("select resumen from v_casos").fetchone()[0] == EXCEPCION
    assert [row[1] for row in conn.execute("pragma table_info(v_multas_por_matricula)")][-2] == "fecha"


# ------------------------------------------------------------------ the outcome of a fine, in the operative part

@pytest.mark.parametrize("resumen, resuelve, resultado", [
    ("Aplicar al permiso de taxímetro matrícula Nº STX 0000, una multa de 35 UR por la cesión.", "1.- Aplicar al permiso, una multa de 35 UR.", "sanciona"),
    ("Aplicar tres multas de UR 50 cada una a la empresa Hilados Ficticios SA.", "1.- Aplicar tres multas de UR 50 cada una.", "sanciona"),
    ("Se aplica unta multa de UR 20 a la empresa Hilados Ficticios SA.", "1.- Aplicar una multa de UR 20.", "sanciona"),
    ("Se deja sin efeto la Resolución No. 1/44/1200, por la cual se aplicó una multa de UR 20.", "1.- Dejar sin efecto la Resolución Nº 1/44/1200.", "deja_sin_efecto"),
    ("MULTA. Se incorpora a la Resolución Nº 1/44 el domicilio.", "1.- Incorporar a la Resolución Nº 1/44, el domicilio.", "modifica"),
    ("Se aplica una multa de UR 20 a la empresa Hilados Ficticios SA.", "1.- Dejar sin efecto otra cosa.", "sanciona"),      # the summary rules
])
def test_outcome_of_a_fine(resumen, resuelve, resultado):
    acto = classify(resumen, resuelve, numero="10/44/1500")
    assert (acto.tipo_acto, acto.resultado) == ("multa", resultado)


def test_a_draft_fine_is_not_an_applied_one():
    acto = classify("MULTA - SE REMITE A LA JUNTA DEPARTAMENTAL UN PROYECTO DE DECRETO PARA APLICAR A LA EMPRESA HILADOS FICTICIOS SA UNA MULTA DE UR 100.",
                    "Remitir el proyecto: Facúltase a aplicar una multa de UR 100.")
    assert acto.etapa == "proyecto_decreto" and acto.resultado != "sanciona"


# ------------------------------------------------------------------ expropriations

P_EXPR = ("REMITIR A CONSIDERACIÓN DE LA JUNTA DEPARTAMENTAL UN PROYECTO DE DECRETO PARA DESIGNAR PARA EXPROPIAR TOTALMENTE "
          "VARIOS PADRONES.-")
T_EXPR = ("1º. Facúltase a designar para expropiar totalmente, con destino a Cartera de Tierras, los padrones que se detallan:\n"
          "Carpeta Catastral | Nº de Padrón | Área a expropiar | Área total\n7001 | 990.011 | 300 | 400\n7001 | 990012/002 | 50 | 50\n"
          "2º.- ")


def test_parcels_of_a_table_and_purpose():
    e = classify(P_EXPR, T_EXPR).expropiacion
    assert (e.tramite, e.padrones, e.destino) == ("designacion", "990011,990012", "cartera de tierras")
    plural = classify("PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.001 Y SE DESIGNAN PARA EXPROPIAR LOS PADRONES QUE SE ESTABLECEN.-",
                      T_EXPR).expropiacion
    assert (plural.tramite, plural.padrones) == ("designacion", "990011,990012")


@pytest.mark.parametrize("resumen, tramite, padrones, destino", [
    ("APROBAR LA INDEMNIZACIÓN QUE CORRESPONDE PAGAR POR LA EXPROPIACIÓN TOTAL DEL PADRÓN MATRIZ Nº 990013, CARPETA CATASTRAL Nº 7002, "
     "CON DESTINO A RENOVACIÓN, REHABILITACIÓN Y DENSIFICACIÓN URBANAS, UBICADO EN LA CALLE INVENTADA.-",
     "indemnizacion", "990013", "renovación, rehabilitación y densificación urbanas"),
    ("DESAFECTAR DE LA DESIGNACIÓN PARA EXPROPIAR TOTALMENTE EL BIEN INMUEBLE EMPADRONADO CON EL Nº 990014, CON DESTINO A LA APERTURA "
     "DE LA CALLE DR. FICTICIO, UBICADO EN EL MUNICIPIO Z.-", "desafectacion", "990014", "apertura de la calle dr. ficticio"),
])
def test_other_expropriation_acts(resumen, tramite, padrones, destino):
    e = classify(resumen).expropiacion
    assert (e.tramite, e.padrones, (e.destino or "").lower()) == (tramite, padrones, destino)


def _insert(c, rows):
    for i, (numero, fecha, expediente, resumen, texto) in enumerate(rows, 1):
        c.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (f"r{i}",))
        c.execute("insert into resoluciones (unid, numero, fecha, expediente, resumen, texto, payload_hash, source_url) "
                  "values (?,?,?,?,?,?,?,?)", (f"r{i}", numero, fecha, expediente, resumen, texto, f"h{i}", f"https://example.invalid/{i}"))
    c.commit()


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "RUT_REGISTER_PATH", tmp_path / "ruts.csv")
    monkeypatch.setattr(aliases_job, "MANUAL_PATH", tmp_path / "manual.csv")
    c = db.connect()
    yield c
    c.close()


def test_a_case_keeps_its_parcels_and_stage(conn):
    exp = "2044-9999-98-00000"
    _insert(conn, [
        ("4101/44", "2044-02-01", exp + "1", P_EXPR, "RESUELVE: " + T_EXPR),
        ("4201/44", "2044-04-01", exp + "1", "PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.001 SOBRE EXPROPIACIÓN DE PADRONES.-", "RESUELVE: 1.- x"),
        ("4102/44", "2044-02-01", exp + "2", P_EXPR, "RESUELVE: " + T_EXPR),
        ("4302/44", "2044-05-01", exp + "2", "APROBAR LA INDEMNIZACIÓN POR LA EXPROPIACIÓN TOTAL DEL PADRÓN Nº 990.011.-", ""),
        ("80/44/5000", "2044-06-01", exp + "2", "Se autoriza licencia anual reglamentaria a un funcionario.", ""),
    ])
    job.run_facts(conn)
    rows = [tuple(r) for r in conn.execute(
        "select etapa_alcanzada, tramite, padrones, destino, numero_ultimo from v_expropiaciones order by caso_clave")]
    assert rows == [("promulgacion", "designacion", "990011,990012", "cartera de tierras", "4201/44"),
                    ("proyecto_decreto", "designacion", "990011,990012", "cartera de tierras", "4302/44")]


def test_one_row_per_expropriation_case(conn):
    _insert(conn, [
        ("4101/44", "2044-02-01", "2044-9999-98-000001", P_EXPR, "RESUELVE: " + T_EXPR),
        ("4201/44", "2044-04-01", "2044-9999-98-000001",
         "PROMULGACIÓN. SE PROMULGA EL DECRETO Nº 99.001 Y SE DESIGNAN PARA EXPROPIAR LOS PADRONES QUE SE ESTABLECEN.-", "RESUELVE: " + T_EXPR),
        ("4301/44", "2044-05-01", "2044-9999-98-000002", P_EXPR, "RESUELVE: " + T_EXPR.replace("990.011", "990.021")),
        ("77/44/6000", "2044-05-02", "2044-9999-98-000003", "Designar al funcionario Encargado de la Unidad de Expropiaciones.", ""),
    ])
    job.run_facts(conn)
    rows = {r["caso_clave"]: dict(r) for r in conn.execute("select * from v_expropiaciones")}
    assert len(rows) == 2                                            # the office's own staff act is not a case
    done, pending = rows["EXP:2044-9999-98-000001"], rows["EXP:2044-9999-98-000002"]
    assert (done["etapa_alcanzada"], done["numero_proyecto"], done["numero_promulgacion"], done["numero_ultimo"],
            done["source_url"], done["source_url_proyecto"]) == (
        "promulgacion", "4101/44", "4201/44", "4201/44", "https://example.invalid/2", "https://example.invalid/1")
    assert (pending["etapa_alcanzada"], pending["padrones"]) == ("proyecto_decreto", "990021,990012")
    job.run_facts(conn, rebuild=True)
    assert conn.execute("select count(*) from acto_expropiacion").fetchone()[0] == 4


# ------------------------------------------------------------------ the hand-reviewed names

R_HILOS, R_OTRO, R_SOLO = rut(501), rut(502), rut(503)
ORGS = {1: "HILADOS FICTICIOS SA", 2: "HF CONSTRUCCIONES", 3: "OTRA EMPRESA SA", 4: "FULANO INEXISTENTE", 5: "HF Y OTRA EMPRESA SA"}


@pytest.fixture
def actores(conn):
    job.ensure_schema(conn)
    _insert(conn, [(f"{i}/44", "2044-01-01", None, "x", "t") for i in range(1, 8)])
    conn.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)",
                     [(i, n, n.title()) for i, n in ORGS.items()])
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (6, 'persona', 'FULANO INEXISTENTE', 'Fulano Inexistente')")
    conn.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'rut', ?, ?)",
                     [(11, R_HILOS, R_HILOS), (13, R_OTRO, R_OTRO), (17, R_SOLO, R_SOLO)])
    ctx = {1: f"la empresa Hilados Ficticios SA, RUT {R_HILOS}", 3: f"la empresa Otra Empresa SA, RUT {R_OTRO}"}
    conn.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?,?,?,?,'t')", [
        *[(i, i, "proveedor", ctx.get(i, f"la empresa {n}")) for i, n in ORGS.items()],
        (4, 6, "", "el Sr. Fulano Inexistente"), (1, 11, "", ctx[1]), (3, 13, "", ctx[3]), (7, 17, "", "inscripta en el RUT")])
    conn.commit()
    return conn


def _manual(*lines, header="canonico,variante,nota"):
    aliases_job.MANUAL_PATH.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")


def _actor(c, entity_id):
    return c.execute("select ae.actor_id, ae.via, a.nombre, a.rut, a.tipo, a.entity_id as name_entity from actor_entities ae "
                     "join actores a on a.actor_id = ae.actor_id where ae.entity_id = ?", (entity_id,)).fetchone()


def test_a_manual_line_merges_and_removing_it_undoes_it(actores):
    aliases_job.run_aliases(actores)
    before = [tuple(r) for r in actores.execute("select * from actor_entities order by 1")]
    _manual(f"{R_HILOS},HF CONSTRUCCIONES,same number of supplier")
    m = aliases_job.run_aliases(actores)
    assert _actor(actores, 2)["actor_id"] == _actor(actores, 1)["actor_id"] and _actor(actores, 2)["via"] == "manual"
    assert _actor(actores, 1)["rut"] == R_HILOS and m["actores_detalle"]["union_manual"] == 1
    assert _actor(actores, 5)["actor_id"] != _actor(actores, 1)["actor_id"]          # a consortium stays apart
    assert aliases_job.run_aliases(actores)["actor_entities_written"] == 0
    _manual()
    aliases_job.run_aliases(actores)
    assert [tuple(r) for r in actores.execute("select * from actor_entities order by 1")] == before


@pytest.mark.parametrize("line", [
    f"{R_HILOS},OTRA EMPRESA SA,two companies with different RUTs",
    f"{R_HILOS},FULANO INEXISTENTE,a natural person",
    "FULANO INEXISTENTE,HF CONSTRUCCIONES,a natural person",
    f"{R_HILOS},NO ESTA AQUI SA,not in this database",
])
def test_a_manual_line_that_must_not_merge(actores, line):
    aliases_job.run_aliases(actores)
    before = [tuple(r) for r in actores.execute("select * from actor_entities order by 1")]
    _manual(line)
    detalle = aliases_job.run_aliases(actores)["actores_detalle"]
    assert detalle.get("manual_rechazado", 0) + detalle.get("manual_sin_actor", 0) == 1
    assert [tuple(r) for r in actores.execute("select * from actor_entities order by 1")] == before


@pytest.mark.parametrize("line, header", [
    ("A SA,B SA,", "canonico,variante,nota"), ("A SA,B SA", "canonico,variante,nota"), ("A SA,B SA,x,y", "canonico,variante,nota"),
    ("A SA,B SA,x", "canonical,variant,note"),
])
def test_a_malformed_list_is_an_error(conn, line, header):
    _manual(line, header=header)
    with pytest.raises(ValueError):
        aliases_job.read_manual()


def test_the_shipped_list():
    path = settings.__file__.replace("settings.py", "actor_aliases.csv")
    lines = aliases_job.read_manual(path)
    assert lines and len({v for _, v in lines}) == len(lines)
    assert all(rr.rut_valido(c) for c, _ in lines)                   # a RUT, so nobody has to guess the canonical name
    with open(path, encoding="utf-8") as handle:
        names = [re.sub(r"CONSTRUC\w+ Y MONTE?AJES", "", row["variante"]) for row in csv.DictReader(handle)]      # a trade, not two parties
    assert not any(" Y " in name or " - " in name or "CONSORCIO" in name for name in names)


def test_an_actor_known_only_by_rut_shows_the_name_of_the_register(actores):
    aliases_job.run_aliases(actores)
    assert _actor(actores, 17)["nombre"] == f"RUT {R_SOLO}"
    settings.RUT_REGISTER_PATH.write_text(f'rut,nombre,estado,nombre_norm\n{R_SOLO},"MINISTERIO DE BORDADO",ACTIVO,X\n', encoding="utf-8")
    aliases_job.run_aliases(actores)
    row = _actor(actores, 17)
    assert (row["nombre"], row["tipo"], row["name_entity"]) == ("MINISTERIO DE BORDADO", "organismo_publico", None)


COOP_CORTADA, COOP = 21, 22


def _cooperativa(c, nombre="COOPERATIVA DE TRABAJO", printed=False):
    """An appeal of a cooperative, whose name the summary cuts, with one RUT in its text, and the register's name of it."""
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)",
                  [(COOP_CORTADA, nombre, nombre.title()), (COOP, "COOPERATIVA BORDADO FICTICIO", "Cooperativa Bordado Ficticio")])
    c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, '', ?, 't')",
                  [(7, COOP_CORTADA, "inscripta en el RUT" if printed else "recurso de la cooperativa"), (6, COOP, "la Cooperativa Bordado Ficticio")])
    c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, caso_clave, confianza, "
              "reglas, extractor) values (7, '1500', 'recurso', 'directa', 'no_hace_lugar', ?, 'EXP:7', 'alta', 't', 't')", (COOP_CORTADA,))
    c.commit()
    settings.RUT_REGISTER_PATH.write_text(
        f'rut,nombre,estado,nombre_norm\n{R_SOLO},"COOPERATIVA BORDADO FICTICIO",ACTIVO,X\n', encoding="utf-8")
    return aliases_job.run_aliases(c)


def test_a_cut_name_does_not_keep_the_rut_that_the_register_gives_to_another_actor(actores):
    m = _cooperativa(actores)
    assert (_actor(actores, COOP)["rut"], _actor(actores, COOP_CORTADA)["rut"]) == (R_SOLO, None)
    assert _actor(actores, 17)["actor_id"] == _actor(actores, COOP)["actor_id"]                  # the number follows
    assert m["actores_detalle"]["rut_unico_cedido"] == 1
    assert [tuple(r) for r in actores.execute("select actor_id, motivo, rut_registro, otro_actor_id from rut_revision")] == [
        (COOP_CORTADA, "rut_de_otro_actor", R_SOLO, COOP)]
    assert aliases_job.run_aliases(actores)["actores_written"] == 0


def test_a_rut_printed_next_to_the_name_is_not_taken_away(actores):
    _cooperativa(actores, printed=True)
    assert (_actor(actores, COOP)["rut"], _actor(actores, COOP_CORTADA)["rut"]) == (None, R_SOLO)
    assert actores.execute("select count(*) from rut_revision where motivo = 'rut_de_otro_actor'").fetchone()[0] == 1


def test_a_trade_name_of_the_list_joins_the_actor_that_got_its_rut(actores):
    _manual(f"{R_SOLO},BORDADITOS,the trade name of the cooperative")
    _cooperativa(actores, nombre="BORDADITOS")
    assert _actor(actores, COOP_CORTADA)["actor_id"] == _actor(actores, COOP)["actor_id"] and _actor(actores, COOP)["rut"] == R_SOLO
    assert not actores.execute("select 1 from rut_revision where motivo = 'rut_de_otro_actor'").fetchone()


# ------------------------------------------------------------------ rankings: no person's RUT, applied fines apart

def _acto(c, rid, entity_id, etapa, resultado, monto, caso):
    c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, monto, moneda, "
              "caso_clave, confianza, reglas, extractor) values (?, '1500', 'multa', ?, ?, ?, ?, 'UR', ?, 'alta', 't', 't')",
              (rid, etapa, resultado, entity_id, monto, caso))


def test_the_persons_line_has_no_rut_and_drafts_are_not_applied_fines(actores):
    c = actores
    c.execute("insert into entities (id, tipo, valor_norm, nombre) values (20, 'rut', ?, 'x')", (rut(504),))
    c.execute("update resolucion_entities set contexto = ? where entity_id = 4", (f"la empresa Fulano Inexistente, RUT {rut(504)}",))
    c.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (4, 20, '', ?, 't')",
              (f"la empresa Fulano Inexistente, RUT {rut(504)}",))
    _acto(c, 1, 1, "proyecto_decreto", "remite_junta", 75, "EXP:1")
    _acto(c, 2, 1, "promulgacion", "sanciona", 75, "EXP:1")
    _acto(c, 3, 1, "delegada", "sanciona", 30, "EXP:2")
    _acto(c, 5, 1, "delegada", "deja_sin_efecto", 30, "EXP:3")
    _acto(c, 4, 4, "delegada", "sanciona", 20, "EXP:4")
    c.commit()
    aliases_job.run_aliases(c)
    job.link_partes(c)
    assert c.execute("select rut from actores where posible_persona_fisica = 1 and rut is not null").fetchone()      # kept in actores
    for view in ("v_actor_resumen", "v_actor_resumen_anual"):
        rows = {r["quien"]: dict(r) for r in c.execute(
            f"select actor_ranking as quien, actor_rut, max(actor_rut) as m, max(actor_rut_nombre) as n, sum(n_actos) as actos, "
            f"sum(n_sanciones_aplicadas) as aplicadas, sum(total_sanciones_aplicadas) as ur from {view} where grupo = 'sanciones' "
            f"and moneda = 'UR' group by 1")}
        assert rows["(personas físicas)"] == {"quien": "(personas físicas)", "actor_rut": None, "m": None, "n": None, "actos": 1,
                                             "aplicadas": 1, "ur": 20}
        empresa = rows["Hilados Ficticios Sa"]
        assert (empresa["actor_rut"], empresa["actos"], empresa["aplicadas"], empresa["ur"]) == (R_HILOS, 4, 2, 105)
        assert not c.execute(f"select 1 from {view} where posible_persona_fisica = 1 and actor_rut is not null").fetchone()
        assert not c.execute(f"select 1 from {view} where posible_persona_fisica = 1 and actor_rut_fuente is not null").fetchone()
        columns = [r[1] for r in c.execute(f"pragma table_info({view})")]
        assert columns[-4:-2] == ["n_sanciones_aplicadas", "total_sanciones_aplicadas"]
    # the views by act neither: the act is there, without the number
    c.execute("update actos set licitacion = 'P990001' where resolucion_id in (3, 4)")
    c.execute("update actos set tipo_acto = 'designacion' where resolucion_id = 5")
    c.execute("insert into acto_partes (resolucion_id, entity_id, rol, fuente) values (5, 4, 'funcionario', 't')")
    c.commit()
    persona = _actor(c, 4)["actor_id"]
    for view in ("v_actos", "v_actor_actos", "v_actor_actos_personal"):
        assert c.execute(f"select count(*) from {view} where actor_id = ?", (persona,)).fetchone()[0] == 1, view
        rows = c.execute(f"select * from {view} where posible_persona_fisica = 1").fetchall()
        assert rows and all(r["actor_rut"] is None for r in rows), view
        if view != "v_actos":
            assert all(r[k] is None for r in rows for k in ("actor_rut_fuente", "actor_rut_estado", "actor_rut_nombre")), view
            assert [r[1] for r in c.execute(f"pragma table_info({view})")][-5 if view == "v_actor_actos" else -3:][0 if view == "v_actor_actos" else -1] == ("licitacion" if view == "v_actor_actos_personal" else "modifica_a")
    assert c.execute("select count(*) from v_actos where actor_rut = ?", (R_HILOS,)).fetchone()[0] >= 3
    assert {r[0] for r in c.execute("select licitacion from v_actor_actos where licitacion is not null")} == {"P990001"}


def test_the_summary_of_an_actor_tells_the_applied_fines(actores):
    _acto(actores, 1, 1, "proyecto_decreto", "remite_junta", 75, "EXP:1")
    _acto(actores, 2, 1, "promulgacion", "sanciona", 75, "EXP:1")
    actores.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, monto, moneda, "
                    "caso_clave, confianza, reglas, extractor) values (3, '1500', 'pago', 'delegada', 'autoriza', 1, 9, 'UYU', 'x', 'alta', 't', 't')")
    actores.commit()
    aliases_job.run_aliases(actores)
    job.link_partes(actores)
    by = {r["grupo"]: r for r in q.actor_summary(actores, _actor(actores, 1)["actor_id"])}
    assert (by["sanciones"]["n_actos"], by["sanciones"]["n_sanciones_aplicadas"], by["sanciones"]["total_sanciones_aplicadas"]) == (2, 1, 75)
    assert "n_sanciones_aplicadas" not in by["pagos"]


# ------------------------------------------------------------------ the counted plates

def _lista(c, unid, numero, plates):
    rows = list(enumerate(plates, 1))
    c.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (unid,))
    rid = c.execute("insert into resoluciones (unid, numero, fecha, resumen, texto, payload_hash) values (?,?, '2044-01-05', 'x', 't', ?)",
                    (unid, numero, unid)).lastrowid
    c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor, "
              "payload_hash) values (?, '1500', 'multas_transito_lote', 'delegada', 'sanciona', ?, 'alta', 't', ?, ?)",
              (rid, numero, job.VERSION, unid))
    c.executemany("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, categoria, monto_ur, raw_line) "
                  "values (?, ?, ?, ?, 'luz_roja', 2, 'x')", [(rid, i, p, p) for i, p in rows])
    c.execute("insert into multas_transito_docs (resolucion_id, lineas_tabla, filas, completo, extractor) values (?, ?, ?, 1, ?)",
              (rid, len(plates), len(plates), job.VERSION))
    c.commit()
    return rid


def test_the_counted_plates_follow_the_lists(conn):
    job.ensure_schema(conn)

    def top():
        return [tuple(r) for r in conn.execute("select matricula, n_multas, puesto from v_multas_top_matriculas")]

    _lista(conn, "a", "1/44/1500", ["ZZZ9901", "ZZZ9901", "ZZZ9902", "SINMATRICULA"])
    assert job.refresh_matriculas(conn) == 2 and top() == [("ZZZ9901", 2, 1), ("ZZZ9902", 1, 2)]
    assert job.refresh_matriculas(conn) is None                      # nothing changed
    b = _lista(conn, "b", "2/44/1500", ["ZZZ9902", "ZZZ9902"])
    job.refresh_matriculas(conn)
    assert top() == [("ZZZ9902", 3, 1), ("ZZZ9901", 2, 2)]
    conn.execute("update actos set duplicado_de = 1 where resolucion_id = ?", (b,))       # found to be a copy
    job.refresh_matriculas(conn)
    assert top()[0] == ("ZZZ9901", 2, 1)
    job._delete(conn, 1)
    job.refresh_matriculas(conn)
    assert top() == []
    assert {"multas_matriculas", "acto_expropiacion"} <= set(public.PUBLIC_TABLES)
