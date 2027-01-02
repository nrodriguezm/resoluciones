"""Wordings of 2023-2025 that the rules written on 2026 documents missed (facts-v5, multas-v4), and the case and money
views over them. Every name, number, plate, company and address below is invented."""
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import entities as entities_job
from pipeline.jobs import facts as job
from pipeline.transforms import acto_classifier as ac
from pipeline.transforms import entity_extractor as ee
from pipeline.transforms import multas_parser as mp
from pipeline.transforms import persona_fisica as pf


def classify(resumen, resuelve="", numero="4100/24", visto="las actuaciones", **kw):
    texto = f"VISTO: {visto}; CONSIDERANDO: lo informado; EL INTENDENTE DE MONTEVIDEO RESUELVE: {resuelve or resumen}"
    return ac.classify(numero=numero, resumen=resumen, texto=texto, **kw)


# ------------------------------------------------------------------ fines: the old article numbering

@pytest.mark.parametrize("descripcion, articulo, categoria", [
    ("Exceso de velocidad", "1/103/2A", "exceso_velocidad"),
    ("No reduce vel. en cruce", "1/103/4", "exceso_velocidad"),
    ("Cruzar con luz roja", "1/106", "luz_roja"),
    ("Girar a la izquierda con luz roja", "1/106", "luz_roja"),
    ("Circular sin luz roja trasera", "1/88", "luces_equipamiento"),
    ("Ticket vencido", "1/120", "estacionamiento"),
    ("Ingresa a garaje en forma incorrecta", "1/99", "senalizacion_maniobras"),
    ("Sin lic. conducir", "1/31", "licencia"),
    ("No ceda el paso", "1/95", "senalizacion_maniobras"),
    ("Adelantarse por la derecha", "1/90", "senalizacion_maniobras"),
    ("Adelantamiento no permitido", "1/90", "senalizacion_maniobras"),
    ("Cond. antirreglamentaria", "1/70", "luces_equipamiento"),
    ("No lleva lic. o div.", "1/31", "documentacion"),
    ("No utiliza Sist. Ret. Inf.", "1/33", "cinturon_casco"),
    ("Matrícula no original", "1/60", "matricula"),
    ("Circular en sentido contrario", "1/94", "senalizacion_maniobras"),
    ("Obstruye acera", "1/110", "abandono_obstruccion"),
])
def test_old_fine_wordings_get_the_category_in_use(descripcion, articulo, categoria):
    assert mp.categoria(descripcion, articulo) == categoria


def test_old_speeding_rows_state_no_band():
    for articulo in ("1/103/2A", "1/103/2B", "1/103/2C"):
        assert mp.banda_velocidad("Exceso de velocidad", articulo) is None
    assert mp.banda_velocidad("Superar las velocidades máximas permitidas (entre 21 y 30 km)", "13.3.B") is not None
    assert mp.PARSER == "multas-v4"


# ------------------------------------------------------------------ stage

def test_project_stage_is_read_from_the_operative_part():
    acto = classify("Se aplica una multa de UR 120 a la empresa Ficticia SA.",
                    "1º.- Dejar sin efecto la Resolución Nº 9001/24. 2º.- Remitir a consideración de la Junta Departamental "
                    "de Montevideo el siguiente: PROYECTO DE DECRETO: ARTICULO 1º.- Facúltase a aplicar una multa de UR 120.")
    assert acto.etapa == "proyecto_decreto"
    # quoting the act by which it was sent is not sending it
    quoted = classify("Se modifica la Resolución Nº 9001/24 por la cual se remitió a la Junta Departamental de Montevideo un "
                      "Proyecto de Decreto.")
    assert quoted.etapa == "directa"
    ordered = classify("Se modifica la Resolución Nº 9001/24.",
                       "1º.- Modificar la Resolución Nº 9001/24 por la cual se dispuso remitir a la Junta Departamental de "
                       "Montevideo el Proyecto de Decreto.")
    assert ordered.etapa == "directa"


# ------------------------------------------------------------------ main party

@pytest.mark.parametrize("resumen, tema, nombre", [
    ("No hacer lugar al recurso de reposición interpuesto por la empresa Transportes Inventados SA contra la Resolución "
     "Nº 9002/24.", "RECURSOS", "Transportes Inventados SA"),
    ("Exonerar a la Asociación Civil Club Social Ficticio del pago del precio de uso de la sala.", "EXONERACIONES",
     "Asociación Civil Club Social Ficticio"),
    ("Autorizar a la empresa Producciones Inventadas SRL a realizar un evento en la explanada.", None, "Producciones Inventadas SRL"),
    ("Autorizar un pago de $ 50.000 a favor de la Fundación Ficticia.", "PAGOS", "Fundación Ficticia"),
    ("Aprobar el convenio a suscribir entre esta Intendencia y la Cooperativa Inventada.", "CONVENIOS", "Cooperativa Inventada"),
])
def test_party_named_by_the_wording_of_the_act(resumen, tema, nombre):
    acto = classify(resumen, tema=tema)
    assert ee.norm_org(nombre) == ee.norm_org(acto.beneficiario_nombre or "")


@pytest.mark.parametrize("resumen", [
    "Autorizar el uso del espacio público solicitado por el Municipio Z para la realización de una feria.",
    "Autorizar a los propietarios de los puestos a permanecer en la plaza.",
    "VARIOS - SE AUTORIZA A PRESENTAR EL PERMISO DE DEMOLICIÓN SIN TENER EL PERMISO DE CONSTRUCCIÓN APROBADO.",
    "VARIOS - SE AUTORIZA A LA CONTRATACIÓN DE LOS TRABAJOS.",
])
def test_offices_and_groups_without_a_name_are_not_the_party(resumen):
    assert classify(resumen).beneficiario_nombre is None


@pytest.mark.parametrize("resumen, tema, nombre", [
    ("Se aplica una multa de UR 1.500,50 a Brunilda Ayçaguer Irigoitía, por falta de permiso.", "MULTAS", "Brunilda Ayçaguer Irigoitía"),
    ("Autorizar el uso de la explanada a la Sra. Brunilda Ayçaguer.", None, "Brunilda Ayçaguer"),
    ("Autorizar a la productora Halo Inventado 360 a filmar en la explanada.", "ESPACIOS PÚBLICOS", "Halo Inventado 360"),
    ("Aprobar el convenio a suscribir entre esta Intendencia y la Casa Inventada de las Letras (CIL).", "CONVENIOS",
     "Casa Inventada de las Letras"),
    ('Autorizar un pago de $ 50.000 a favor de la empresa "Zarzuela Inventada", RUT 219999990013.', "PAGOS", "Zarzuela Inventada"),
])
def test_party_without_a_legal_suffix(resumen, tema, nombre):
    acto = classify(resumen, tema=tema)
    assert nombre in (acto.beneficiario_nombre, acto.beneficiario_key)


def test_names_of_a_summary_in_capitals_are_checked_against_the_body():
    """Whatever the accents of each: 'ANA PEREZ' in the summary is 'Ana Pérez' in the body."""
    assert ee._mixed_case_in("BRUNILDA AYCAGUER IRIGOITIA", "la Sra. Brunilda Ayçaguer Irigoitía, C.I. 9.999.999-9") == "Brunilda Ayçaguer Irigoitía"
    assert ee._mixed_case_in("BRUNILDA AYCAGUER", "BRUNILDA AYÇAGUER") is None


def test_a_person_named_by_the_wording_is_linked_as_a_person():
    """The flag that keeps natural persons out of rankings follows the entity type."""
    mentions = ee.extract_entities("", resumen="No hacer lugar al recurso interpuesto por el Sr. Ulises Irigoitía contra la "
                                               "Resolución Nº 9002/24.")
    assert [(m.tipo, m.nombre) for m in mentions if m.tipo in ("persona", "organizacion")] == [("persona", "Ulises Irigoitía")]


# ------------------------------------------------------------------ amounts

def test_cap_of_an_exemption_is_not_its_amount():
    acto = classify("Se declara exonerada a la empresa Ficticia SA del pago del 80% del impuesto de Contribución Inmobiliaria "
                    "respecto del inmueble padrón No. 999.001, por el ejercicio 2024, con el tope de UI 30.000 anuales.-")
    assert (acto.tipo_acto, acto.monto, acto.moneda) == ("exoneracion", None, None)


@pytest.mark.parametrize("escrito, monto, moneda", [
    ("$U 35.000,oo", 35000.0, "UYU"),
    ("$ U 1.418,25", 1418.25, "UYU"),
    ("$ 35.000,oo", 35000.0, "UYU"),
    ("U$S 737.72", 737.72, "USD"),
    ("U$S 1.498,20", 1498.20, "USD"),
    ("UR 942.77", 942.77, "UR"),
    ("UR 10.5", 10.5, "UR"),
    ("$ 970.632.00", 970632.0, "UYU"),
    ("U$S 3.498.20", 3498.20, "USD"),
    ("UR 1.250", 1250.0, "UR"),
])
def test_amount_formats(escrito, monto, moneda):
    acto = classify(f"Autorizar un pago de {escrito} a favor de la empresa Ficticia SA.", tema="PAGOS")
    assert (acto.monto, acto.moneda) == (monto, moneda)


def test_currency_glued_to_the_word_before_and_mistyped_number():
    assert classify("Autorizar un pago de$ 12.500 a favor de la empresa Ficticia SA.", tema="PAGOS").monto == 12500.0
    assert classify("Autorizar un pago de $ 2:7000.000,oo a favor de la empresa Ficticia SA.", tema="PAGOS").monto is None


def test_fine_that_differs_between_summary_and_resolution():
    acto = classify("Se aplica una multa de UR 20 a la empresa Ficticia SA por falta de permiso.",
                    "1.- Aplicar una multa de UR 15 (quince unidades reajustables) a la empresa Ficticia SA.")
    assert (acto.monto, acto.moneda, acto.confianza) == (15.0, "UR", "media")
    assert "monto:dispositivo_difiere_del_resumen" in acto.reglas


# ------------------------------------------------------------------ access to information

AVISO = "Se notifica al/la interesado/a el informe que consta en la actuación Nº 2 del expediente Nº 2024-9999-98-000001.-"


@pytest.mark.parametrize("resumen, visto, resuelve, resultado", [
    (AVISO, "las actuaciones", "1.- Notificar al/la interesado/a el informe.", "otros"),       # nothing states the outcome
    (AVISO, "que la asesora informa que lo solicitado es de carácter confidencial", "1.- Notificar el informe.", "no_accede"),
    (AVISO, "las actuaciones", "1.- Declarar reservado el expediente por 60 días. 2.- Notificar.", "no_accede"),
    (AVISO, "las actuaciones", "1.- Notificar e indicar que esta Intendencia no cuenta con la información.", "no_accede"),
    (AVISO, "las actuaciones", "1.- Acceder a la solicitud de información.", "accede"),
    (AVISO, "las actuaciones", "1.- No acceder a la solicitud de información.", "no_accede"),
    (AVISO, "las actuaciones", "1.- Acceder a la solicitud. 2.- Declarar reservada la foja 3.", "parcial"),
    (AVISO, "las actuaciones", "1.- Acceder a la solicitud, indicando que se ampara en el artículo 9 por las fojas 1 a 5.", "parcial"),
    (AVISO, "que el expediente no contiene información de carácter confidencial", "1.- Notificar el informe.", "otros"),
    (AVISO, "las actuaciones", "1.- Acceder a la solicitud de información, con excepción de los datos personales.", "parcial"),
    ("Se accede a la solicitud de acceso a la información pública tramitada por expediente Nº 2024-9999-98-000002 con "
     "excepción de las fojas 1 a 5.", "las actuaciones", "", "parcial"),
    ("Se accede a la solicitud de acceso a la información pública tramitada por expediente Nº 2024-9999-98-000003.",
     "las actuaciones", "", "accede"),
])
def test_outcome_of_access_requests(resumen, visto, resuelve, resultado):
    acto = classify(resumen, resuelve, visto=visto, numero="901/24/1000", tema="ACCESO A LA INFORMACIÓN PÚBLICA")
    assert (acto.tipo_acto, acto.resultado) == ("acceso_informacion", resultado)


# ------------------------------------------------------------------ wordings

@pytest.mark.parametrize("resumen, tipo, resultado", [
    ("Formalizar la transferencia del permiso para la prestación de servicios de automóviles con taxímetro.",
     "permiso_transporte", "autoriza"),
    ("Se levanta la clausura dispuesta por Resolución Nº 901/24/1000 del local sito en Pasaje Ficticio 1234.",
     "clausura", "deja_sin_efecto"),
    ("Disponer la clausura del establecimiento comercial sito en Pasaje Ficticio 1234.", "clausura", "sanciona"),
    ("Conceder la adjudicación directa del local D99 a la empresa Ficticia SA.", "adjudicacion", "autoriza"),
])
def test_outcomes_that_were_otros(resumen, tipo, resultado):
    tema = {"permiso_transporte": "TRANSFERENCIAS", "adjudicacion": "ADJUDICAR"}.get(tipo)
    acto = classify(resumen, tema=tema)
    assert (acto.tipo_acto, acto.resultado) == (tipo, resultado)


def test_carnival_contest_is_not_a_personnel_call():
    acto = classify('Autorizar a la empresa Ficticia SA a erigir un escenario popular denominado "Teatro Inventado" durante el '
                    "Concurso Oficial de Agrupaciones Carnavalescas 2025.")
    assert acto.tipo_acto != "llamado_concurso"
    assert classify("Aprobar las bases del concurso abierto Nº 9999 para cubrir cargos.").tipo_acto == "llamado_concurso"


def test_single_credit_assignment():
    acto = classify("Aprobar el texto de la cesión de crédito entre Ficticia SA y Banco Inventado SA.")
    assert (acto.tipo_acto, acto.subtipo) == ("convenio", "cesion_creditos")


# ------------------------------------------------------------------ heights

def test_plots_listed_after_empadronados():
    u = ac._urbanismo("SE AUTORIZA EL APARTAMIENTO PARA LOS PREDIOS EMPADRONADOS CON LOS NOS. 999.001 (ANTES NOS. 888.001 Y "
                      "888.002), 999.002 Y 999.003, CON FRENTE A CALLE FICTICIA NOS. 1808, 1812.", "", None)
    assert u.padrones == "999001,999002,999003"


def test_heights_take_neither_areas_nor_crash_without_a_height():
    u = ac._urbanismo("SE AUTORIZA LA OCUPACIÓN DEL RETIRO ALCANZANDO UN TOTAL DE 45 METROS CUADRADOS EN EL PADRÓN Nº 999.001.", "", None)
    assert (u.altura_propuesta_m, u.supera_altura) == (None, False)


ALTURA = "AUTORIZAR COMO MODIFICACIÓN SIMPLE DEL PLAN DE ORDENAMIENTO TERRITORIAL LA SUPERACIÓN DE LA ALTURA EN EL PADRÓN Nº 999.001."


def test_heights_that_the_text_contradicts_stay_null():
    u = ac._urbanismo(ALTURA, "RESULTANDO: que se alcanza una altura de 42,70 metros, siendo la altura máxima 31 metros por la calle "
                              "Ficticia y la altura máxima 27 metros por la calle Inventada; RESUELVE: 1.- " + ALTURA, None)
    assert u.altura_reglamentaria_m is None


# ------------------------------------------------------------------ views

DOCS = [
    # a project, its annulment by a newer project, and the decree that answers the newer one; '900/24' > '1200/24' as text
    ("p1", "900/24", "2024-01-10", "PROYECTO DE DECRETO: SE SOLICITA ANUENCIA A LA JUNTA DEPARTAMENTAL PARA APLICAR UNA MULTA DE UR 120 A LA EMPRESA FICTICIA SA."),
    ("p2", "1200/24", "2024-02-10", "PROYECTO DE DECRETO: SE SOLICITA ANUENCIA A LA JUNTA DEPARTAMENTAL PARA APLICAR UNA MULTA DE UR 100 A LA EMPRESA FICTICIA SA."),
    ("d1", "3000/24", "2024-06-10", "SE PROMULGA EL DECRETO Nº 49.999 Y SE APLICA UNA MULTA DE UR 100 A LA EMPRESA FICTICIA SA."),
    ("p3", "4000/24", "2024-09-10", "PROYECTO DE DECRETO: SE SOLICITA ANUENCIA A LA JUNTA DEPARTAMENTAL PARA APLICAR UNA MULTA DE UR 130 A LA EMPRESA FICTICIA SA."),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "test.db")
    conn = db.connect()
    with conn:
        for doc, numero, fecha, resumen in DOCS:
            _add(conn, doc, numero, fecha, resumen, "2024-9999-98-000077")
        pago = "Autorizar un pago de $ 50.000 a favor de la empresa Ficticia SA."
        _add(conn, "a", "901/24/5000", "2024-03-01", pago, "2024-9999-98-000078")
        _add(conn, "b", "901/24/5000", "2024-03-01", pago, "2024-9999-98-000078")
        _add(conn, "c", "901/24/5000", "2024-03-01", pago.replace("50.000", "70.000"), "2024-9999-98-000078")
    entities_job.run_entities(conn)
    job.run_facts(conn)
    yield conn
    conn.close()


def _add(conn, doc, numero, fecha, resumen, expediente):
    conn.execute("insert into raw_documents (unid, source_url) values (?, ?)", (doc, f"https://example.invalid/{doc}"))
    conn.execute("insert into resoluciones (unid, numero, fecha, expediente, resumen, texto, payload_hash, source_url) "
                 "values (?, ?, ?, ?, ?, ?, ?, ?)",
                 (doc, numero, fecha, expediente, resumen, f"RESUELVE: {resumen}", doc, f"https://example.invalid/{doc}"))


def test_case_views_take_the_latest_of_each_stage(conn):
    for view in ("v_casos", "v_decretos"):
        row = conn.execute(f"select * from {view} where caso_clave = 'EXP:2024-9999-98-000077'").fetchone()
        assert (row["numero_proyecto"], row["numero_promulgacion"]) == ("1200/24", "3000/24"), view
        assert conn.execute("select numero from resoluciones where id = ?", (row["resolucion_id_proyecto"],)).fetchone()[0] == "1200/24"


def test_an_exact_copy_counts_once_and_a_reused_number_does_not_hide_another_act(conn):
    rows = conn.execute("select monto from v_actos where numero = '901/24/5000' order by monto").fetchall()
    assert [r[0] for r in rows] == [50000.0, 70000.0]
    first, copy = [r[0] for r in conn.execute("select id from resoluciones where unid in ('a', 'b') order by id")]
    assert dict(conn.execute("select resolucion_id, duplicado_de from actos where duplicado_de is not null")) == {copy: first}
    with conn:
        conn.execute("update resoluciones set texto = texto || ' (corregida)' where id = ?", (copy,))
    job.run_facts(conn)
    assert conn.execute("select count(*) from actos where duplicado_de is not null").fetchone()[0] == 0


def test_a_project_later_than_the_decree_is_not_its_project(conn):
    with conn:
        conn.execute("delete from resoluciones where unid in ('p1', 'p2')")
    job.run_facts(conn)
    row = conn.execute("select * from v_decretos where caso_clave = 'EXP:2024-9999-98-000077'").fetchone()
    assert (row["numero_proyecto"], row["numero_promulgacion"], row["dias_en_junta"]) == (None, "3000/24", None)
    assert "4000/24" in conn.execute("select numeros from v_casos where caso_clave = 'EXP:2024-9999-98-000077'").fetchone()[0]


LISTA = """RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas.
Matrícula Artículo UR
1. ZZA1001 ART. 1/103/2A: Exceso de velocidad 5
2. ZZA1002 ART. 13.3.B: Superar las velocidades máximas permitidas (entre 21 y 30 km) 8
3. ZZA1003 ART. 1/106: Cruzar con luz roja 6
2.- Notifíquese.
"""


def test_rankings_count_rows_without_band_and_a_list_published_twice_once(conn):
    resumen = "Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas."
    with conn:
        for doc in ("m1", "m2"):
            _add(conn, doc, "902/24/2590", "2024-01-20", resumen, None)
        conn.execute("update resoluciones set texto = ? where unid in ('m1', 'm2')", (LISTA,))
    job.run_facts(conn)
    for view in ("v_multas_ranking_anual", "v_multas_ranking_mensual"):
        rows = conn.execute(f"select * from {view}").fetchall()
        assert rows[0].keys()[-2:] == ["n_velocidad_sin_banda", "regimen"]
        assert {(r["categoria"], r["n_multas"], r["n_velocidad_sin_banda"]) for r in rows} == {
            ("exceso_velocidad", 2, 1), ("luz_roja", 1, 0)}
    assert conn.execute("select n_multas, total_ur from v_multas_totales where nivel = 'total'").fetchone()[:] == (3, 19.0)
    assert conn.execute("select count(*) from v_multas_por_matricula").fetchone()[0] == 3


# ------------------------------------------------------------------ natural persons stay marked as such

@pytest.mark.parametrize("nombre", [
    "AYÇAGUER IRIGOITIA BRUNILDA Y IRIGOITIA ULISES SOCIEDAD DE HECHO",       # the kind of partnership after the names
    "ULISES IRIGOITIA Y BRUNILDA AYCAGUER SOCIEDAD",                          # cut by the rules
    "D AYCAGUER ULISES",                                                      # D'Ayçaguer
])
def test_partnerships_and_surnames_with_an_apostrophe_are_flagged(nombre):
    lexicon = pf.build_lexicon(["ULISES IRIGOITIA", "BRUNILDA AYCAGUER"], ["CLUB FICTICIO", "CLUB INVENTADO"])
    assert pf.classify(nombre, lexicon) is True
    assert pf.classify("SOCIEDAD FICTICIA DE AMIGOS", lexicon) is False and pf.classify("CLUB FICTICIO", lexicon) is False


def test_a_surname_that_is_also_an_organization_word():
    mentions = ee.extract_entities("", resumen="Se aplica una multa de UR 20 al Sr. Camara Irigoitía Ulises Brunildo, por falta de permiso.")
    assert not [m for m in mentions if m.tipo == "organizacion"]


def test_who_assigns_a_credit_is_the_party():
    acto = classify("Se aprueba la Cesión de Créditos en Garantía de Ficticia SA, RUT 219999990013, a favor de Banco Inventado SA.",
                    tema="CONTRATOS")
    assert (acto.tipo_acto, acto.subtipo, acto.beneficiario_nombre) == ("convenio", "cesion_creditos", "Ficticia SA")


@pytest.mark.parametrize("resumen", [
    "SE AUTORIZA A LA ESTUDIANTE DE LA ESCUELA FICTICIA DEL URUGUAY SRA. BRUNILDA AYÇAGUER IRIGOITÍA, A FILMAR.",
    "Autorizar a la Escuela Ficticia del Uruguay Sr. Ulises Irigoitía, el uso de los espacios públicos.",
    "SE AUTORIZA AL FUNCIONARIO DEL MINISTERIO DEL INTERIOR EN COMISIÓN EN ESTA INTENDENCIA, A REALIZAR HORAS EXTRAS.",
    "SE AUTORIZA A 8 HORAS DIARIAS DE LABOR AL FUNCIONARIO.",
])
def test_an_organization_never_swallows_a_persons_name_or_a_phrase(resumen):
    for mention in ee.extract_entities("", resumen=resumen):
        if mention.tipo == "organizacion":
            assert mention.valor_norm in ("ESCUELA FICTICIA DEL URUGUAY",)
