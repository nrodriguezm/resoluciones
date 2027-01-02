"""Structured facts (facts-v2). Every name, number, parcel and company below is invented."""
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import facts as job
from pipeline.transforms import acto_classifier as ac


def classify(resumen, numero="4100/26", texto="", **kw):
    return ac.classify(numero=numero, resumen=resumen, texto=texto or resumen, **kw)


@pytest.mark.parametrize("resumen, tipo, resultado", [
    # negative forms contain the positive ones: they must win
    ("RECURSO - NO SE HACE LUGAR AL RECURSO DE REPOSICIÓN INTERPUESTO POR LA SRA. BRUNILDA AYÇAGUER CONTRA LA RESOLUCIÓN N.º 111/26/1200.-", "recurso", "no_hace_lugar"),
    ("RECURSO - SE HACE LUGAR AL RECURSO DE APELACIÓN INTERPUESTO POR FICTICIA SA Y SE DEJA SIN EFECTO LA RESOLUCIÓN N.º 112/26/1200.-", "recurso", "hace_lugar"),
    ("RECURSO - SE HACE LUGAR PARCIALMENTE A LA PETICIÓN ADMINISTRATIVA PROMOVIDA POR EL SR. ULISES IRIGOITÍA.-", "recurso", "parcial"),
    ("No hacer lugar al recurso de reposición interpuesto por la funcionaria Sra. Olga Etcheverry.-", "recurso", "no_hace_lugar"),
    ("Se accede a la solicitud de acceso a la información pública tramitada por expediente N.º 2026-1090-98-009001.-", "acceso_informacion", "accede"),
    ("No se accede a la solicitud de acceso a la información pública tramitada por expediente N.º 2026-1090-98-009002.-", "acceso_informacion", "no_accede"),
    ("Se prorroga por 20 días hábiles el plazo para contestar la solicitud de acceso a la información pública.-", "acceso_informacion", "prorroga"),
    ("EXONERACIÓN - NO SE AUTORIZA LA EXONERACIÓN DEL PAGO DE LA TASA SOLICITADA POR FICTICIA SA.-", "exoneracion", "deniega"),
    ("Se aplica una multa de UR 20 a la empresa Ficticia Uruguay SAS, por no contar con la Declaración Jurada de Residuos.", "multa", "sanciona"),
    ("EXTENSIÓN HORARIA - SE DEJA SIN EFECTO LA RESOLUCIÓN Nº 9109/26, QUE PRORROGÓ LA EXTENSIÓN A 8 HORAS DE LA FUNCIONARIA SRA. OLGA ETCHEVERRY.-", "extension_horaria", "deja_sin_efecto"),
    ("CONVENIOS - SE DEJA SIN EFECTO LA RESOLUCIÓN Nº 9168/26 Y SE APRUEBAN LAS CLÁUSULAS DEL CONVENIO A SUSCRIBIRSE CON FICTICIA SA.-", "convenio", "autoriza"),
    ("ADJUDICACIÓN: SE ADJUDICA LA LICITACIÓN PÚBLICA Nº P999999 A LA EMPRESA FICTICIA S.A., RUT 219999990013, POR LA SUMA DE $ 1.000.000.-", "adjudicacion", "autoriza"),
    ("Se reitera el gasto dispuesto por Resolución Nº 9732/26/5000 que dejó sin efecto un pago, cód. 663.-", "reiteracion_gasto", "autoriza"),
    ("Se autoriza licencia adelantada a la funcionaria Brunilda Ayçaguer.", "licencia", "autoriza"),
    ("Se celebra el día del pan con manteca en la explanada.", "otros", "otros"),
    # access to information: more information handed over, a reserve, and the office that is not a request
    ("Se amplía la solicitud de acceso a la información pública tramitada por expediente Nº 2026-1090-98-009003.-", "acceso_informacion", "accede"),
    ("No acceso a la solicitud de acceso a la información pública tramitada por expediente Nº 2026-1090-98-009004.-", "acceso_informacion", "no_accede"),
    ("Se declara reservada la información referente a los proyectos para la Plaza Ficticia y se notifica al/la interesado/a.-", "acceso_informacion", "no_accede"),
    ("TRASLADO/ ASIGNACIÓN DE FUNCIONES/ EXTENSIÓN HORARIA - SE TRASLADA AL FUNCIONARIO SR. ULISES IRIGOITÍA, AL DEPARTAMENTO DE SECRETARÍA GENERAL, PARA DESEMPEÑAR FUNCIONES EN LA UNIDAD DE ACCESO A LA INFORMACIÓN PÚBLICA.-", "traslado", "autoriza"),
    ("PROTOCOLO-SE APRUEBA EL PROTOCOLO DE ACTUACIÓN ANTE SOLICITUDES DE ACCESO A LA INFORMACIÓN PRESENTADAS POR PERSONAS FÍSICAS O JURÍDICAS.-", "reglamentacion", "autoriza"),
    # a job title is not street naming; an office name is not a building permit
    ("DESIGNACIÓN INTERINA/TAREAS Y RESPONSABILIDADES - SE MODIFICA PARCIALMENTE EL NUMERAL 3º DE LA RESOLUCIÓN Nº 9500/26, EN LO QUE RESPECTA AL FUNCIONARIO ING. ULISES IRIGOITÍA, ESTABLECIENDO QUE LA NUEVA NOMENCLATURA DEL PUESTO ASIGNADO ES DIRECCIÓN UNIDAD FICTICIA, CÓDIGO D9999-2.-", "designacion", "modifica"),
    ("PROMULGACIÓN - SE PROMULGA EL DECRETO Nº 49.944 Y SE DESIGNA CON EL NOMBRE DE BRUNILDA AYÇAGUER A LA VÍA CONOCIDA COMO PASAJE FICTICIO.-", "nomenclatura", "autoriza"),
    ("PROMULGACIÓN -SE PROMULGA EL DECRETO Nº 49.914 Y SE FACULTA A ESTA INTENDENCIA PARA EXONERAR DEL IMPUESTO DE CONTRIBUCIÓN INMOBILIARIA A AQUELLOS INMUEBLES RESPECTO DE LOS CUALES SE PRESENTEN SOLICITUDES DE PERMISOS DE IMPLANTACIÓN O CONSTRUCCIÓN DE PARQUES INDUSTRIALES.-", "exoneracion", "autoriza"),
    ("Se designa a la funcionaria Arq. Brunilda Ayçaguer para desempeñar las funciones inherentes a la Gerencia de Permisos de Implantación y Construcción.-", "designacion", "autoriza"),
    # the decision on the appeal is the outcome; what 'por la cual' quotes is not
    ("RECURSO - SE DEJA SIN EFECTO LA RESOLUCIÓN N.º 9830/25 Y SE DESESTIMA EL RECURSO DE REPOSICIÓN INTERPUESTO POR FICTICIA SA CONTRA LA RESOLUCIÓN N.º 9355/20.-", "recurso", "no_hace_lugar"),
    ("DEJAR SIN EFECTO -SE DEJA SIN EFECTO LA RESOLUCIÓN Nº 9359/25, POR LA CUAL SE DISPUSO NO HACER LUGAR AL RECURSO DE REPOSICIÓN INTERPUESTO POR LA EMPRESA FICTICIA SA.-", "recurso", "deja_sin_efecto"),
    ("Se ratifica la adjudicación de la Licitación Abreviada A999959, no haciendo lugar al recurso de revocación interpuesto por la empresa FICTICIA S.A.", "recurso", "no_hace_lugar"),
])
def test_tipo_and_resultado(resumen, tipo, resultado):
    acto = classify(resumen)
    assert (acto.tipo_acto, acto.resultado) == (tipo, resultado)
    assert acto.tipo_acto in ac.TIPOS_ACTO and acto.resultado in ac.RESULTADOS and acto.etapa in ac.ETAPAS


@pytest.mark.parametrize("resumen, tipo, subtipo", [
    ("RECURSOS - SE LEVANTA AL AMPARO DEL ARTÍCULO 73 DEL TOCAF EL EFECTO SUSPENSIVO DE LOS RECURSOS INTERPUESTOS POR FICTICIA SA.-", "recurso", "efecto_suspensivo"),
    ("RECURSO -NO SE HACE LUGAR AL RECURSO INTERPUESTO DE APELACIÓN EN SUBSIDIO POR LA ASOCIACIÓN CIVIL FICTICIA.-", "recurso", "apelacion"),
    ("PETICIÓN - NO SE HACE LUGAR A LA PETICIÓN ADMINISTRATIVA FORMULADA POR FICTICIA SA.-", "recurso", "peticion"),
    ("EXONERACIÓN - SE EXONERA EL 100% DEL COSTO DEL USO DE LA SALA AZUL DEL CENTRO DE CONFERENCIAS PARA LA JORNADA FICTICIA.-", "exoneracion", "uso_sala"),
    ("EXONERACIÓN - SE DESCUENTA EL MONTO DE $ 324.789,52 RESPECTO DEL CANON QUE DEBE ABONAR EL CLUB FICTICIO.-", "exoneracion", "canon"),
    ("EXONERACIÓN: SE EXONERA A LA FUNDACIÓN FICTICIA DEL PAGO DEL 100% DE LA TASA GENERAL RESPECTO AL INMUEBLE PADRÓN NO. 999004.-", "exoneracion", "tasas"),
])
def test_subtipo(resumen, tipo, subtipo):
    acto = classify(resumen)
    assert (acto.tipo_acto, acto.subtipo) == (tipo, subtipo)
    in_sql = job.FACTS_SQL.read_text()
    for name in ac.EXONERACION_NO_TRIBUTARIA + ac.RECURSO_NO_ES_RECURSO:     # the views repeat these lists
        assert f"'{name}'" in in_sql


def test_organo_etapa_and_confidence():
    delegated = classify("Se autoriza licencia adelantada al funcionario Ulises Irigoitía.", numero="971/26/5110")
    assert (delegated.organo_emisor, delegated.etapa, delegated.confianza) == ("5110", "delegada", "alta")
    direct = classify("Se celebra el día del pan con manteca.", numero="4100/26")
    assert (direct.organo_emisor, direct.etapa, direct.confianza) == ("INTENDENTE", "directa", "baja")
    by_tema = classify("Se modifica la Resolución Nº 9392/26/1000, por un error en la dirección.", tema="MULTAS")
    assert (by_tema.tipo_acto, by_tema.resultado, by_tema.confianza) == ("multa", "modifica", "media")


def test_amount_and_beneficiary():
    acto = classify("ADJUDICACIÓN: SE ADJUDICA LA LICITACIÓN PÚBLICA Nº P999999 A LA EMPRESA FICTICIA S.A., "
                    "RUT 219999990013, POR LA SUMA DE $ 1.234.567,50.-")
    assert (acto.monto, acto.moneda) == (1234567.5, "UYU")
    assert acto.beneficiario_rut == "219999990013"
    fine = classify("Se aplica una multa de UR 54, al Sr. Ulises Irigoitía, por violación de paralización de obra.-")
    assert (fine.monto, fine.moneda) == (54, "UR")


PROYECTO = ("REMITIR A CONSIDERACIÓN DE LA JUNTA DEPARTAMENTAL PROYECTO DE DECRETO SOLICITANDO ANUENCIA PARA AUTORIZAR "
            "DESDE EL PUNTO DE VISTA URBANÍSTICO COMO MODIFICACIÓN CUALIFICADA DEL PLAN DE ORDENAMIENTO TERRITORIAL, "
            "EXCEDER LA ALTURA REGLAMENTARIA DE 9 METROS, ALCANZANDO UNA ALTURA DE 27 METROS, EN EL PADRÓN Nº 999001.-")
PROMULGACION = ("PROMULGACIÓN - SE PROMULGA EL DECRETO Nº 49.901 Y SE AUTORIZA DESDE EL PUNTO DE VISTA URBANÍSTICO COMO "
                "MODIFICACIÓN CUALIFICADA DEL PLAN DE ORDENAMIENTO TERRITORIAL, EXCEDER LA ALTURA REGLAMENTARIA DE 9 METROS, "
                "ALCANZANDO UNA ALTURA DE 27 METROS, EN EL PADRÓN Nº 999001.-")
DIRECTA = ("AUTORIZAR DESDE EL PUNTO DE VISTA URBANO - PATRIMONIAL, COMO MODIFICACIÓN SIMPLE DEL PLAN DE ORDENAMIENTO "
           "TERRITORIAL, LA SUPERACIÓN DE LA ALTURA REGLAMENTARIA EN EL PADRÓN Nº 999002.-")
RETIRO = ("AUTORIZAR DESDE EL PUNTO DE VISTA URBANÍSTICO, COMO MODIFICACIÓN SIMPLE DEL PLAN DE ORDENAMIENTO TERRITORIAL, "
          "LA OCUPACIÓN DEL RETIRO FRONTAL EN EL PADRÓN Nº 999003.-")


def test_stages_share_one_case():
    exp = "2026-9999-98-000001"
    project = classify(PROYECTO, numero="4101/26", expediente=exp)
    promulgation = classify(PROMULGACION, numero="4250/26", expediente=exp)
    assert (project.tipo_acto, project.etapa, project.resultado) == ("excepcion_urbanistica", "proyecto_decreto", "remite_junta")
    assert (promulgation.tipo_acto, promulgation.etapa, promulgation.resultado) == ("excepcion_urbanistica", "promulgacion", "autoriza")
    assert promulgation.decreto_numero == "49901"
    assert project.caso_clave == promulgation.caso_clave == f"EXP:{exp}"
    assert project.urbanismo.supera_altura and project.urbanismo.altura_reglamentaria_m == 9
    assert not classify(RETIRO).urbanismo.supera_altura


# ---- height: what the summary leaves to the body

TORRES = ("IMPLANTACIÓN. SE AUTORIZA LA SOLICITUD DE IMPLANTACIÓN URBANA DE LA PROPUESTA RESIDENCIAL Y COMERCIAL, EN EL MARCO "
          "DEL DECRETO N.º 37.912 (ARTÍCULO 4º, SOBRE SUPERACIÓN DE ALTURAS MÁXIMAS), UBICADA EN LOS PREDIOS EMPADRONADOS "
          "CON LOS NOS. 999.133 Y 999.688.-")
TORRES_TEXTO = ("VISTO: la solicitud de implantación de una propuesta residencial y comercial, en el marco del Decreto N.º 37.912;\n"
                "RESULTANDO: 1º) que el Servicio informa que: c) se plantea la construcción de 3 torres exentas de alturas "
                "entre +43,40 y +82,60 (cara superior de losa de último nivel habitable) y una construcción de 3 niveles;\n"
                "EL INTENDENTE DE MONTEVIDEO\nRESUELVE:\n1º. Autorizar la solicitud de implantación urbana de la propuesta.-\n"
                "2º. Comuníquese.-")
INDICAN = ("PROMULGACIÓN -SE PROMULGA EL DECRETO Nº 49.479 Y SE AUTORIZA DESDE EL PUNTO DE VISTA URBANO PATRIMONIAL, COMO "
           "MODIFICACIÓN CUALIFICADA DEL PLAN DE ORDENAMIENTO TERRITORIAL, LOS APARTAMIENTOS NORMATIVOS QUE SE INDICAN.-")
INDICAN_TEXTO = ("VISTO: el Decreto Nº 49.479 sancionado por la Junta Departamental, por el cual de conformidad con la "
                 "Resolución Nº 9470/26 se faculta a autorizar los apartamientos normativos que se indican en el padrón Nº 999664;\n"
                 "EL INTENDENTE DE MONTEVIDEO\nRESUELVE:\n1.- Promúlgase el Decreto Nº 49.479.-\n"
                 "2.- Autorizar como modificación cualificada del Plan de Ordenamiento Territorial los siguientes apartamientos normativos:\n"
                 "a) la ocupación del retiro frontal en 3,05%, equivalentes a 12,55 m², alcanzando 32,60 metros de profundidad,\n"
                 "b) exceder la altura de la torre ubicada en la calle Ficticia hasta alcanzar los 27,85 metros, con planta baja "
                 "más 9 niveles.-\n3.- Comuníquese a la Junta Departamental.-")
MUDA = "PROMULGA-SE PROMULGAN LOS DECRETOS 49.316 SANCIONADO EL 7 DE MAYO DE 2026 Y EL DECRETO 49.356.-"
MUDA_TEXTO = ("VISTO: los Decretos Nos. 49.316 y 49.356, por el cual de conformidad con la Resolución N.º 9551/26 se faculta a "
              "autorizar como modificación cualificada del Plan de Ordenamiento Territorial los apartamientos normativos que se indican;\n"
              "EL INTENDENTE DE MONTEVIDEO\nRESUELVE:\n1.- Promúlgase el Decreto N.º 49.356.-\n"
              "2.- Autorizar como modificación cualificada del Plan de Ordenamiento Territorial los siguientes apartamientos normativos:\n"
              "a) superar la altura normativa de 9 metros en 1,40 metros, alcanzando 10,40 metros en el nivel superior de la losa;\n"
              "b) ocupar parcialmente el retiro frontal de 7 metros con 11 m².-\n3.- Comuníquese.-")
RETIROS_TEXTO = ("VISTO: la solicitud de implantación en el padrón Nº 999005;\n"
                 "RESULTANDO: 1º) que el Servicio informa que: a) la altura está dentro de los parámetros admitidos, sin superar la "
                 "altura reglamentaria de 9 metros; b) en la zona se podrían admitir propuestas que superen los 31 metros de altura, "
                 "lo que no es el caso; c) el coronamiento se ubica sobre altura máxima ajustado al Art. D.223.163;\n"
                 "EL INTENDENTE DE MONTEVIDEO\nRESUELVE:\n1º. Autorizar la solicitud de implantación, admitiendo la ocupación "
                 "del retiro frontal en un 4 %.-\n2º. Comuníquese.-")
NORMA = ("REMITIR A CONSIDERACIÓN DE LA JUNTA DEPARTAMENTAL UN PROYECTO DE DECRETO PARA MODIFICAR EL PROYECTO URBANO DE DETALLE "
         "FICTICIO.-")
NORMA_TEXTO = ("VISTO: la solicitud para modificar el Proyecto Urbano de Detalle Ficticio;\nEL INTENDENTE DE MONTEVIDEO\nRESUELVE:\n"
               "1º. Remitir a la Junta Departamental el siguiente:\nPROYECTO DE DECRETO\nARTÍCULO 1º. Las edificaciones pagarán el "
               "precio compensatorio por mayor aprovechamiento que corresponda.-\n2º. Pase al Departamento de Secretaría General.-")


def test_height_is_read_from_the_body():
    torres = classify(TORRES, texto=TORRES_TEXTO).urbanismo
    assert (torres.supera_altura, torres.regimen_altura, torres.altura_propuesta_m) == (True, "decreto_37912", 82.6)

    indican = classify(INDICAN, texto=INDICAN_TEXTO)
    u = indican.urbanismo
    assert (indican.etapa, u.supera_altura, u.regimen_altura) == ("promulgacion", True, "apartamiento")
    assert u.altura_propuesta_m == 27.85                    # not the 32,60 m of the depth in literal a)

    muda = classify(MUDA, texto=MUDA_TEXTO)                 # the summary only names the decrees
    assert (muda.tipo_acto, muda.subtipo, muda.etapa, muda.confianza) == (
        "excepcion_urbanistica", "modificacion_cualificada", "promulgacion", "media")
    assert (muda.urbanismo.supera_altura, muda.urbanismo.altura_reglamentaria_m, muda.urbanismo.altura_propuesta_m) == (True, 9, 10.4)

    cota = classify("AUTORIZAR DESDE EL PUNTO DE VISTA URBANO PATRIMONIAL, COMO MODIFICACIÓN CUALIFICADA DEL PLAN DE ORDENAMIENTO "
                    "TERRITORIAL, EXCEDER EN 3,10 METROS LA ALTURA REGLAMENTARIA, ALCANZANDO LA COTA 12,10 METROS, EN EL PADRÓN Nº 999006.-")
    assert (cota.urbanismo.altura_reglamentaria_m, cota.urbanismo.altura_propuesta_m) == (9.0, 12.1)


def test_height_is_not_read_from_the_reports():
    retiros = classify("IMPLANTACIÓN. SE AUTORIZA LA SOLICITUD DE IMPLANTACIÓN EN EL PADRÓN Nº 999005.-", texto=RETIROS_TEXTO)
    assert retiros.tipo_acto == "excepcion_urbanistica"
    assert (retiros.urbanismo.supera_altura, retiros.urbanismo.regimen_altura) == (False, None)
    norma = classify(NORMA, texto=NORMA_TEXTO)              # a plan instrument is not a building's exception
    assert (norma.tipo_acto, norma.urbanismo) == ("proyecto_decreto", None)


def _insert(connection, rows):
    for unid, numero, fecha, expediente, resumen in rows:
        connection.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"https://example.invalid/{unid}"))
        connection.execute(
            "insert into resoluciones (unid, numero, fecha, expediente, resumen, texto, payload_hash, source_url) "
            "values (?, ?, ?, ?, ?, ?, ?, ?)",
            (unid, numero, fecha, expediente, resumen, "RESUELVE:\n1.- " + resumen, unid, f"https://example.invalid/{unid}"),
        )
    connection.commit()


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    connection = db.connect()
    rows = [
        ("f1", "4101/26", "2026-02-02", "2026-9999-98-000001", PROYECTO),
        ("f2", "4250/26", "2026-03-16", "2026-9999-98-000001", PROMULGACION),
        ("f3", "4300/26", "2026-03-20", "2026-9999-98-000002", DIRECTA),
        ("f4", "4301/26", "2026-03-20", "2026-9999-98-000003", RETIRO),
        ("f5", "4302/26", "2026-03-21", "2026-9999-98-000004",
         "RECURSO - NO SE HACE LUGAR AL RECURSO DE REPOSICIÓN INTERPUESTO POR FICTICIA SA CONTRA LA RESOLUCIÓN N.º 111/26/1200.-"),
        ("f6", "88/26/2000", "2026-03-22", "2026-9999-98-000005",
         "EXONERACIÓN - SE EXONERA A LA ASOCIACIÓN CIVIL FICTICIA DEL PAGO DEL 100% DEL IMPUESTO DE CONTRIBUCIÓN INMOBILIARIA.-"),
    ]
    _insert(connection, rows)
    yield connection
    connection.close()


def test_job_views_count_a_two_stage_decree_once(conn):
    metrics = job.run_facts(conn)
    assert metrics["resolutions"] == 6 and metrics["por_tipo"]["excepcion_urbanistica"] == 4
    assert conn.execute("select count(*) from actos where tipo_acto = 'excepcion_urbanistica'").fetchone()[0] == 4

    altura = conn.execute("select * from v_excepciones_altura order by fecha_inicio").fetchall()
    assert len(altura) == 2                                   # project + promulgation = one case; RETIRO is not height
    case = altura[0]
    assert (case["etapa_alcanzada"], case["resultado"], case["n_resoluciones"]) == ("promulgacion", "autoriza", 2)
    assert (case["numero_proyecto"], case["numero_promulgacion"], case["decreto_numero"]) == ("4101/26", "4250/26", "49901")
    assert (altura[1]["etapa_alcanzada"], altura[1]["numero_directa"]) == ("directa", "4300/26")
    assert conn.execute("select count(*) from v_excepciones_urbanisticas").fetchone()[0] == 3
    assert conn.execute("select count(*) from v_casos").fetchone()[0] == 5

    assert conn.execute("select resultado from v_recursos").fetchone()[0] == "no_hace_lugar"
    assert conn.execute("select count(*) from v_exoneraciones").fetchone()[0] == 1
    assert conn.execute("select nombre from organos where codigo = 'INTENDENTE'").fetchone() is not None
    for view in ("v_actos", "v_decretos", "v_adjudicaciones", "v_multas", "v_acceso_informacion"):
        conn.execute(f"select * from {view}").fetchall()

    runs = conn.execute("select status from pipeline_runs where job_name = 'facts'").fetchall()
    assert [r[0] for r in runs] == ["ok"]


def test_job_is_idempotent_and_follows_changes(conn):
    job.run_facts(conn)
    assert job.run_facts(conn)["resolutions"] == 0
    conn.execute("update resoluciones set payload_hash = 'changed', resumen = ?, texto = ? where numero = '4302/26'",
                 ("RECURSO - SE HACE LUGAR AL RECURSO DE REPOSICIÓN INTERPUESTO POR FICTICIA SA.-",) * 2)
    conn.commit()
    assert job.run_facts(conn)["resolutions"] == 1
    assert conn.execute("select resultado from v_recursos").fetchone()[0] == "hace_lugar"
    conn.execute("update actos set extractor = 'facts-v0'")
    conn.commit()
    assert job.run_facts(conn, limit=2)["resolutions"] == 2
    assert job.run_facts(conn)["resolutions"] == 4
    assert job.run_facts(conn, rebuild=True)["resolutions"] == 6
    assert conn.execute("select count(*) from actos").fetchone()[0] == 6


def test_views_keep_appeals_and_tributes_apart(conn):
    """v_recursos = appeals proper, v_exoneraciones = tributes; petitions and prices have their own views."""
    _insert(conn, [
        ("g1", "4401/26", "2026-04-01", "2026-9999-98-000011",
         "PETICIÓN - NO SE HACE LUGAR A LA PETICIÓN ADMINISTRATIVA FORMULADA POR FICTICIA SA.-"),
        ("g2", "4402/26", "2026-04-02", "2026-9999-98-000012",
         "RECURSOS - SE LEVANTA AL AMPARO DEL ARTÍCULO 73 DEL TOCAF EL EFECTO SUSPENSIVO DE LOS RECURSOS INTERPUESTOS POR FICTICIA SA.-"),
        ("g3", "4403/26", "2026-04-03", "2026-9999-98-000013",
         "RECURSO - SE HACE LUGAR PARCIALMENTE AL RECURSO DE APELACIÓN INTERPUESTO POR INVENTADA SRL CONTRA LA RESOLUCIÓN N.º 113/26/1200.-"),
        ("g4", "4404/26", "2026-04-04", "2026-9999-98-000014",
         "EXONERACIÓN - SE EXONERA EL 100% DEL COSTO DEL USO DE LA SALA AZUL DEL CENTRO DE CONFERENCIAS PARA LA JORNADA FICTICIA.-"),
    ])
    job.run_facts(conn)
    assert conn.execute("select count(*) from actos where tipo_acto = 'recurso'").fetchone()[0] == 4
    recursos = conn.execute("select tipo_recurso, resultado, decision from v_recursos order by numero").fetchall()
    assert [tuple(r) for r in recursos] == [("reposicion", "no_hace_lugar", "rechazado"), ("apelacion", "parcial", "acogido_parcial")]
    peticiones = conn.execute("select numero, decision from v_peticiones").fetchall()
    assert [tuple(r) for r in peticiones] == [("4401/26", "rechazado")]
    assert [r[0] for r in conn.execute("select tributo from v_exoneraciones")] == ["contribucion_inmobiliaria"]
    assert [r[0] for r in conn.execute("select concepto from v_exoneraciones_no_tributarias")] == ["uso_sala"]
    regimen = conn.execute("select regimen_altura from v_excepciones_altura order by fecha_inicio").fetchall()
    assert [r[0] for r in regimen] == ["apartamiento", "apartamiento"]


def test_schema_upgrade_adds_the_new_column(conn):
    """A database written by facts-v1 has no acto_urbanismo.regimen_altura: the job adds it and rebuilds the views."""
    for (name,) in conn.execute("select name from sqlite_master where type = 'view'").fetchall():
        conn.execute(f"drop view {name}")
    conn.execute("drop table acto_urbanismo")
    conn.execute("create table acto_urbanismo (resolucion_id integer primary key, tipo_modificacion text, "
                 "altura_reglamentaria_m real, altura_propuesta_m real, niveles integer, supera_altura integer not null default 0, "
                 "padrones text, precio_compensatorio real, exoneracion_pct real, notes text)")
    conn.execute("delete from facts_meta")
    conn.commit()
    job.run_facts(conn)
    assert conn.execute("select count(*) from v_excepciones_altura where regimen_altura = 'apartamiento'").fetchone()[0] == 2


# Columns each view had before the citation / join columns were appended. A deployed bot reads
# these views: columns may only be added at the end, never renamed, removed or reordered.
_VIEW_PREFIX = {
    "v_actos": "resolucion_id numero fecha anio departamento tema organo_emisor organo_nombre tipo_acto subtipo etapa "
               "resultado decreto_numero resolucion_origen monto moneda beneficiario_nombre beneficiario_rut "
               "beneficiario_entity_id licitacion n_personas caso_clave confianza expediente resumen source_url",
    "v_casos": "caso_clave tipo_acto subtipo n_resoluciones fecha_inicio fecha_fin anio etapa_alcanzada resultado "
               "decreto_numero numero_proyecto numero_promulgacion numero_ultimo numeros",
    "v_decretos": "caso_clave tipo_acto etapa_alcanzada decreto_numero numero_proyecto fecha_proyecto "
                  "numero_promulgacion fecha_promulgacion dias_en_junta resumen",
    "v_excepciones_urbanisticas": "caso_clave anio fecha_inicio fecha_fin etapa_alcanzada resultado tipo_modificacion "
                                  "supera_altura altura_reglamentaria_m altura_propuesta_m niveles padrones "
                                  "precio_compensatorio_ui exoneracion_pct decreto_numero numero_proyecto "
                                  "numero_promulgacion numero_directa n_resoluciones resumen regimen_altura",
    "v_exoneraciones": "caso_clave anio fecha etapa_alcanzada resultado tributo beneficiario beneficiario_rut "
                       "monto_estimado moneda decreto_numero n_resoluciones numeros resumen",
    "v_exoneraciones_no_tributarias": "caso_clave anio fecha etapa_alcanzada resultado concepto beneficiario "
                                      "beneficiario_rut monto_estimado moneda decreto_numero n_resoluciones numeros resumen",
    "v_adjudicaciones": "numero fecha anio organo_emisor procedimiento resultado empresa rut beneficiario_entity_id "
                        "licitacion monto moneda resolucion_origen caso_clave confianza resumen",
    "v_recursos": "numero fecha anio tipo_recurso resultado recurrente resolucion_impugnada organo_impugnado "
                  "caso_clave confianza resumen decision",
    "v_peticiones": "numero fecha anio tipo_recurso resultado recurrente resolucion_impugnada organo_impugnado "
                    "caso_clave confianza resumen decision",
    "v_multas": "numero fecha anio organo_emisor etapa resultado motivo infractor rut monto_ur moneda decreto_numero "
                "caso_clave resumen",
    "v_acceso_informacion": "caso_clave anio fecha resultado tuvo_prorroga n_resoluciones numeros",
}
_PER_RESOLUTION = ("v_actos", "v_adjudicaciones", "v_recursos", "v_peticiones", "v_multas")
_PER_CASE = ("v_casos", "v_excepciones_urbanisticas", "v_excepciones_altura", "v_exoneraciones",
             "v_exoneraciones_no_tributarias", "v_acceso_informacion")


def _columns(conn, view):
    return [row[1] for row in conn.execute(f"pragma table_info({view})")]


def test_view_columns_are_only_appended(conn):
    for view, prefix in _VIEW_PREFIX.items():
        assert _columns(conn, view)[:len(prefix.split())] == prefix.split(), view
    assert _columns(conn, "v_excepciones_altura") == _columns(conn, "v_excepciones_urbanisticas")
    for view in _PER_RESOLUTION:
        assert {"resolucion_id", "numero", "fecha", "source_url", "tema_norm", "departamento_norm"} <= set(_columns(conn, view)), view
    for view in _PER_CASE:
        assert {"caso_clave", "numeros", "numero_ultimo", "resolucion_id_ultimo", "source_url"} <= set(_columns(conn, view)), view
    assert {"resolucion_id_proyecto", "resolucion_id_promulgacion", "source_url", "source_url_proyecto"} <= set(_columns(conn, "v_decretos"))
    assert "notes" in _columns(conn, "v_excepciones_urbanisticas") and "expediente" in _columns(conn, "v_acceso_informacion")


def test_views_carry_the_id_and_link_of_the_resolution_to_cite(conn):
    _insert(conn, [
        ("h1", "4501/26", "2026-05-01", "2026-9999-98-000021",
         "Se accede a la solicitud de acceso a la información pública tramitada por expediente N.º 2026-9999-98-000021.-"),
        ("h2", "4502/26", "2026-05-02", "2026-9999-98-000022",
         "Se aplica una multa de UR 54 a la empresa FICTICIA SA, responsable del establecimiento sito en la calle Inventada 1234.-"),
    ])
    conn.execute("update resoluciones set tema = 'RECURSOS', tema_norm = 'RECURSOS', departamento = 'Asesoría Jurídica', "
                 "departamento_norm = 'ASESORIA JURIDICA' where numero = '4302/26'")
    conn.commit()
    job.run_facts(conn)

    # a height case links both of its resolutions: the latest one and the project that states the figures
    for view in ("v_excepciones_altura", "v_excepciones_urbanisticas"):
        case = conn.execute(f"select * from {view} where numero_proyecto = '4101/26'").fetchone()
        assert case["source_url_proyecto"] == "https://example.invalid/f1" and case.keys()[-16:-7] == [
            "source_url_proyecto", "a_pagar_pct", "a_pagar_ui", "precio_compensatorio_2_ui", "a_pagar_pct_2", "numero", "fecha", "beneficiario", "beneficiario_tipo"]
        assert conn.execute(f"select count(*) from {view} where numero_proyecto is null "
                            "and source_url_proyecto is not null").fetchone()[0] == 0

    # per resolution: the id joins back to the same row of resoluciones, and the link is that row's
    for view in _PER_RESOLUTION:
        rows = conn.execute(
            f"select v.numero, v.fecha, v.source_url, r.numero, r.fecha, r.source_url from {view} v "
            "join resoluciones r on r.id = v.resolucion_id").fetchall()
        assert len(rows) == conn.execute(f"select count(*) from {view}").fetchone()[0], view
        assert all(tuple(row[:3]) == tuple(row[3:]) for row in rows), view
    recurso = conn.execute("select tema_norm, departamento_norm, source_url from v_recursos").fetchone()
    assert tuple(recurso) == ("RECURSOS", "ASESORIA JURIDICA", "https://example.invalid/f5")
    assert conn.execute("select tema_norm from v_actos where numero = '4302/26'").fetchone()[0] == "RECURSOS"
    assert conn.execute("select source_url from v_multas").fetchone()[0] == "https://example.invalid/h2"

    # per case: the link, id and number of the latest resolution (the promulgation of the two-stage case)
    case = conn.execute("select * from v_excepciones_altura order by fecha_inicio").fetchone()
    assert sorted(case["numeros"].split(", ")) == ["4101/26", "4250/26"]
    assert (case["numero_ultimo"], case["source_url"]) == ("4250/26", "https://example.invalid/f2")
    for view in _PER_CASE:
        rows = conn.execute(
            f"select v.numero_ultimo, v.source_url, r.numero, r.source_url from {view} v "
            "join resoluciones r on r.id = v.resolucion_id_ultimo").fetchall()
        assert len(rows) == conn.execute(f"select count(*) from {view}").fetchone()[0], view
        assert all(tuple(row[:2]) == tuple(row[2:]) for row in rows), view
    exo = conn.execute("select numeros, numero_ultimo, source_url from v_exoneraciones").fetchone()
    assert tuple(exo) == ("88/26/2000", "88/26/2000", "https://example.invalid/f6")
    acceso = conn.execute("select caso_clave, expediente, source_url from v_acceso_informacion").fetchone()
    assert tuple(acceso) == ("EXP:2026-9999-98-000021", "2026-9999-98-000021", "https://example.invalid/h1")
    decreto = conn.execute("select * from v_decretos where numero_promulgacion = '4250/26'").fetchone()
    assert (decreto["source_url"], decreto["source_url_proyecto"]) == ("https://example.invalid/f2", "https://example.invalid/f1")


def test_a_number_published_twice_does_not_duplicate_the_case(conn):
    """The source sometimes publishes one numero as two documents: views join on the id, not on numero."""
    _insert(conn, [("f1bis", "4101/26", "2026-02-02", "2026-9999-98-000001", PROYECTO)])
    job.run_facts(conn)
    rows = conn.execute("select numero_proyecto, resolucion_id_proyecto, numero_promulgacion from v_decretos "
                        "where caso_clave = 'EXP:2026-9999-98-000001'").fetchall()
    assert len(rows) == 1 and (rows[0]["numero_proyecto"], rows[0]["numero_promulgacion"]) == ("4101/26", "4250/26")
    assert conn.execute("select numero from resoluciones where id = ?", (rows[0]["resolucion_id_proyecto"],)).fetchone()[0] == "4101/26"
    assert conn.execute("select count(*) from v_actos where numero = '4101/26'").fetchone()[0] == 1
    assert conn.execute("select count(*) from actos a join resoluciones r on r.id = a.resolucion_id where r.numero = '4101/26'").fetchone()[0] == 2     # both are stored
    assert conn.execute("select count(distinct resolucion_id) from v_actos where numero = '4101/26'").fetchone()[0] == 1


def test_existing_database_gets_the_new_view_columns(conn):
    """A database whose views were created by an older facts.sql: `reso facts` recreates them."""
    job.run_facts(conn)
    conn.execute("drop view v_multas")
    conn.execute("create view v_multas as select r.numero, r.fecha, r.resumen from actos a "
                 "join resoluciones r on r.id = a.resolucion_id where a.tipo_acto = 'multa'")
    conn.execute("update facts_meta set value = 'older' where key = 'views_sha'")
    conn.commit()
    conn.close()
    again = db.connect()                       # connect() alone keeps the old view ('if not exists')
    assert "source_url" not in _columns(again, "v_multas")
    job.run_facts(again)
    assert {"resolucion_id", "source_url", "tema_norm"} <= set(_columns(again, "v_multas"))
    again.close()
