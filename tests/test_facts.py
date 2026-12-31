"""Structured facts (facts-v1). Every name, number, parcel and company below is invented."""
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
])
def test_tipo_and_resultado(resumen, tipo, resultado):
    acto = classify(resumen)
    assert (acto.tipo_acto, acto.resultado) == (tipo, resultado)
    assert acto.tipo_acto in ac.TIPOS_ACTO and acto.resultado in ac.RESULTADOS and acto.etapa in ac.ETAPAS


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
    for unid, numero, fecha, expediente, resumen in rows:
        connection.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"https://example.invalid/{unid}"))
        connection.execute(
            "insert into resoluciones (unid, numero, fecha, expediente, resumen, texto, payload_hash, source_url) "
            "values (?, ?, ?, ?, ?, ?, ?, ?)",
            (unid, numero, fecha, expediente, resumen, "RESUELVE:\n1.- " + resumen, unid, f"https://example.invalid/{unid}"),
        )
    connection.commit()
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
