"""Entity extraction (rules-v1). Every name and number below is invented."""
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import entities as job
from pipeline.transforms import entity_extractor as ee
from pipeline.transforms.entity_extractor import extract_entities


# --------------------------------------------------------------------------- normalization

@pytest.mark.parametrize("raw, expected", [
    ("9.876.543-2", "9876543"),
    ("9876543", "9876543"),
    ("9.876.543", "9876543"),
    ("98765432", "9876543"),       # 8 digits: the last one is the check digit
    ("987.654-3", "987654"),
    ("12345", None),
])
def test_norm_ci(raw, expected):
    assert ee.norm_ci(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("219999990013", "219999990013"),
    ("21 999999 0013", "219999990013"),
    ("21.999.999.0013", "219999990013"),
    ("2199999900", None),
])
def test_norm_rut(raw, expected):
    assert ee.norm_rut(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("0308/26", "308/26"),
    ("308/26", "308/26"),
    ("972/26/5110", "972/26/5110"),
    ("3897/2026", "3897/26"),
    ("09/24/2300", "9/24/2300"),
    ("28/09/26", None),
    ("abc", None),
    (None, None),
])
def test_norm_resolucion(raw, expected):
    assert ee.norm_resolucion(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("2026-1071-98-000293", "2026-1071-98-000293"),
    ("2026 - 1071 - 98 - 000293", "2026-1071-98-000293"),
    ("expediente Nº 2026-1071-98-000293.-", "2026-1071-98-000293"),
    ("2026-1071-98", None),
])
def test_norm_expediente(raw, expected):
    assert ee.norm_expediente(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("Transportes del Sur S.A.", "TRANSPORTES DEL SUR SA"),
    ("TRANSPORTES DEL SUR SA", "TRANSPORTES DEL SUR SA"),
    ("Transportes del Sur Sociedad Anónima", "TRANSPORTES DEL SUR SA"),
    ("Pérez y Rodríguez S.R.L.", "PEREZ Y RODRIGUEZ SRL"),
    ("Viveros Ñandú Ltda.", "VIVEROS NANDU LTDA"),
    ("Viveros Ñandú LIMITADA", "VIVEROS NANDU LTDA"),
    ("Soluciones Verdes S.A.S.", "SOLUCIONES VERDES SAS"),
    ("la empresa Limpiamax SRL", "LIMPIAMAX SRL"),
    ("Tribunal de Cuentas de la República", "TRIBUNAL DE CUENTAS"),
    ("Asociación Civil  “El Faro”", "EL FARO"),
])
def test_norm_org(raw, expected):
    assert ee.norm_org(raw) == expected


@pytest.mark.parametrize("raw, expected", [
    ("Sra. María José Peña", "MARIA JOSE PENA"),
    ("FUNCIONARIO SR. RAÚL  NÚÑEZ", "RAUL NUNEZ"),
    ("Dr. Aníbal de la Fuente", "ANIBAL DE LA FUENTE"),
    ("Ing. Agrimensor Tadeo Ibarra", "TADEO IBARRA"),
])
def test_norm_persona(raw, expected):
    assert ee.norm_persona(raw) == expected


@pytest.mark.parametrize("currency, number, expected", [
    ("$", "129.777,30", "UYU 129777.30"),
    ("$", "140.470,oo", "UYU 140470.00"),
    ("$", "1.283. 293, 00", "UYU 1283293.00"),
    ("$", "7:413.430,40", "UYU 7413430.40"),
    ("$", "10.209.150", "UYU 10209150.00"),
    ("U$S", "1.500", "USD 1500.00"),
    ("UR", "40", "UR 40.00"),
    ("Unidades Indexadas", "246.240", "UI 246240.00"),
])
def test_norm_monto(currency, number, expected):
    assert ee.norm_monto(currency, number) == expected


def test_norm_padron_and_matricula():
    assert ee.norm_padron("124.653") == "124653"
    assert ee.norm_matricula("sbc 1234") == "SBC1234"
    assert ee.norm_matricula("STX-1234") == "SBC1234".replace("BC", "TX")


# --------------------------------------------------------------------------- extraction

def keys(mentions, tipo=None):
    return {(m.tipo, m.valor_norm, m.rol) for m in mentions if tipo in (None, m.tipo)}


def one(mentions, tipo, valor):
    found = [m for m in mentions if m.tipo == tipo and m.valor_norm == valor]
    assert len(found) == 1, found
    return found[0]


HR_TEXT = (
    "Montevideo, 21 de Diciembre de 2026.-\n"
    "VISTO: las presentes actuaciones promovidas por la funcionaria Sra. Brunilda Ayçaguer quien se "
    "desempeña en el Municipio F - Base Operativa;\n"
    "RESULTANDO: 1º.) que la Unidad Información de Personal comunica que no registra sanciones; "
    "2º.) que el Servicio de Gestión de Retribuciones informa la disponibilidad presupuestal y el "
    "Servicio Gestión de Retribuciones lo reitera; 3º.) que la funcionaria Sra. Ayçaguer presta conformidad;\n"
    "CONSIDERANDO: 1º.) lo dispuesto en el Art. R.180.5 del Vol. III del Digesto y en los artículos "
    "D.131.1, R.351.2 y ss del Volumen III del Digesto Departamental; 2º.) las facultades delegadas "
    "por Resolución Nº 0308/26 de fecha 29 de enero de 2026 y lo solicitado por expediente "
    "Nº 2026-1071-98-000293;\n"
    "LA DIRECCIÓN DEL SERVICIO DE ADMINISTRACIÓN DE GESTIÓN HUMANA RESUELVE:\n"
    "1º.- Autorizar a la funcionaria Sra. Brunilda Ayçaguer, C.I. Nº 9.876.543-2, el adelanto de licencia.-\n"
    "2º.- Comuníquese al Departamento de Gestión Humana y Recursos Materiales, a la División Espacios "
    "Públicos y pase al Servicio Centro Comunal Zonal Nº 18.-\n"
    "Teodoro Quiñones, Dir (I) Servicio de Administración de Gestión Humana.-"
)


def test_hr_resolution():
    ms = extract_entities(HR_TEXT, numero="972/26/5110", expediente="2026-0513-98-000922",
                          resumen="Se autoriza licencia adelantada a la funcionaria Brunilda Ayçaguer.")
    assert keys(ms, "persona") == {
        ("persona", "BRUNILDA AYCAGUER", "funcionario"),
        ("persona", "TEODORO QUINONES", "firmante"),
    }
    assert keys(ms, "ci") == {("ci", "9876543", "funcionario")}
    # persona <-> C.I. linkage: each contexto contains the other
    persona, ci = one(ms, "persona", "BRUNILDA AYCAGUER"), one(ms, "ci", "9876543")
    assert "9.876.543" in persona.contexto and "Brunilda Ayçaguer" in ci.contexto
    assert persona.nombre == "Brunilda Ayçaguer"
    assert keys(ms, "resolucion") == {
        ("resolucion", "972/26/5110", "propio"), ("resolucion", "308/26", "cita")}
    assert keys(ms, "expediente") == {
        ("expediente", "2026-0513-98-000922", "propio"), ("expediente", "2026-1071-98-000293", "cita")}
    assert keys(ms, "norma") == {
        ("norma", "DIGESTO R.180.5", "cita"), ("norma", "DIGESTO D.131.1", "cita"),
        ("norma", "DIGESTO R.351.2", "cita")}
    assert keys(ms, "unidad") == {
        ("unidad", "MUNICIPIO F", ""),
        ("unidad", "UNIDAD INFORMACION DE PERSONAL", ""),
        ("unidad", "SERVICIO GESTION DE RETRIBUCIONES", ""),     # with and without 'de'
        ("unidad", "SERVICIO ADMINISTRACION DE GESTION HUMANA", ""),
        ("unidad", "DEPARTAMENTO GESTION HUMANA Y RECURSOS MATERIALES", ""),
        ("unidad", "DIVISION ESPACIOS PUBLICOS", ""),
        ("unidad", "CENTRO COMUNAL ZONAL 18", ""),
    }
    assert not keys(ms, "organizacion") and not keys(ms, "monto")


def test_one_mention_per_key_and_role():
    ms = extract_entities(HR_TEXT, numero="972/26/5110")
    assert len(ms) == len(keys(ms))


PURCHASE_TEXT = (
    "VISTO: estas actuaciones relacionadas con el pago de la suma de $ 129.777,30 a favor de la "
    "empresa Transportes del Sur S.A., RUT 21 999999 0013, por el servicio de traslados;\n"
    "RESULTANDO: 1o.) que se encuentra en proceso la Licitación Pública P123456 y que por "
    "Resoluciones Nos. 0411/25 y 4956/25 se amplió la Compra Directa por Excepción Nº E1 54321; "
    "2o.) que la Contadora Delegada del Tribunal de Cuentas de la República observó el gasto por "
    "contravenir el artículo 33º, literal D, numeral 10 del Texto Ordenado de Contabilidad y "
    "Administración Financiera (TOCAF); 3o.) que la firma Limpiamax SRL ofertó U$S 1.500 y la "
    "empresa adjudicataria presta su conformidad; 4o.) que el vehículo matrícula SBC 1234 se "
    "guarda en el padrón Nº 124.653 y la multa asciende a UR 40;\n"
    "CONSIDERANDO: lo previsto en los artículos 211, literal B) de la Constitución de la República "
    "y 114º del TOCAF, la Ley Nº 19.889, el Decreto Nº 35.827 y las Leyes Nos. 18.099 y 18.251;\n"
    "EL INTENDENTE DE MONTEVIDEO RESUELVE:\n"
    "1.- Reiterar el gasto a favor de Transportes del Sur SA (factura N.º 5100000001).-\n"
    "2.- Comuníquese a la Contaduría General y al Banco de Previsión Social.-\n"
    "ULISES RENZO MALDONADO IRIGOYEN, INTENDENTE DE MONTEVIDEO.-\n"
    "CLOTILDE BEATRIZ ZUNINO ARRIETA, SECRETARIA GENERAL.-"
)


def test_purchase_resolution():
    ms = extract_entities(PURCHASE_TEXT, numero="5005/26", expediente="2026-5225-98-000911")
    assert keys(ms, "organizacion") == {
        ("organizacion", "TRANSPORTES DEL SUR SA", "proveedor"),   # 'S.A.' and 'SA' collide
        ("organizacion", "LIMPIAMAX SRL", ""),
        ("organizacion", "TRIBUNAL DE CUENTAS", ""),
        ("organizacion", "BPS", ""),
    }
    assert keys(ms, "rut") == {("rut", "219999990013", "proveedor")}
    org, rut = one(ms, "organizacion", "TRANSPORTES DEL SUR SA"), one(ms, "rut", "219999990013")
    assert "RUT 21 999999 0013" in org.contexto and "Transportes del Sur" in rut.contexto
    assert keys(ms, "monto") == {
        ("monto", "UYU 129777.30", ""), ("monto", "USD 1500.00", ""), ("monto", "UR 40.00", "")}
    assert keys(ms, "licitacion") == {("licitacion", "P123456", ""), ("licitacion", "E154321", "")}
    assert keys(ms, "resolucion") == {
        ("resolucion", "5005/26", "propio"), ("resolucion", "411/25", "cita"),
        ("resolucion", "4956/25", "cita")}
    assert keys(ms, "expediente") == {("expediente", "2026-5225-98-000911", "propio")}
    assert keys(ms, "norma") == {
        ("norma", "TOCAF ART 33", "cita"), ("norma", "TOCAF ART 114", "cita"),
        ("norma", "CONSTITUCION ART 211", "cita"), ("norma", "LEY 19889", "cita"),
        ("norma", "DECRETO 35827", "cita"), ("norma", "LEY 18099", "cita"), ("norma", "LEY 18251", "cita")}
    assert keys(ms, "matricula") == {("matricula", "SBC1234", "")}
    assert keys(ms, "padron") == {("padron", "124653", "")}
    assert keys(ms, "persona") == {
        ("persona", "ULISES RENZO MALDONADO IRIGOYEN", "firmante"),
        ("persona", "CLOTILDE BEATRIZ ZUNINO ARRIETA", "firmante"),
    }
    assert one(ms, "persona", "ULISES RENZO MALDONADO IRIGOYEN").nombre == "Ulises Renzo Maldonado Irigoyen"
    assert ("unidad", "CONTADURIA GENERAL", "") in keys(ms, "unidad")


def test_firmante_field_is_used_for_signers():
    ms = extract_entities("VISTO: nada que señalar.", firmante="Dra. Olga Etcheverry, Secretaria General; "
                          "ULISES RENZO MALDONADO IRIGOYEN, INTENDENTE DE MONTEVIDEO")
    assert keys(ms) == {("persona", "OLGA ETCHEVERRY", "firmante"),
                        ("persona", "ULISES RENZO MALDONADO IRIGOYEN", "firmante")}


def test_staff_table_rows_with_an_old_number_or_a_check_digit_apart():
    text = ("C.I. | NOMBRE | DESTINO\n911122 | RAMIRO ZUBIZARRETA | 8000 - CULTURA\n9333444 8 | NOELIA BENGOECHEA | 15\n"
            "Pedido | Proveedor\n123456 | Ficticia Uruguay SA | $ 10\n2.- Comuníquese.-")
    ms = extract_entities(text, resumen="Se contrata.")
    assert keys(ms, "ci") == {("ci", "911122", "nomina"), ("ci", "9333444", "nomina")}


def test_staff_table_rows():
    text = (
        "1º.- Contratar a los/as siguientes ciudadanos/as:\n"
        "C.I. | NOMBRE | DESTINO\n"
        "9111222 | RAMIRO ZUBIZARRETA | 8000 - DEPARTAMENTO DE CULTURA\n"
        "9333444 | NOELIA | BENGOECHEA | 15 | 5248/25\n"
        "2º.- Comuníquese.-"
    )
    ms = extract_entities(text, resumen="SE CONTRATA AL/ A LA CIUDADANO/A RAMIRO ZUBIZARRETA Y OTROS/AS.")
    assert keys(ms, "persona") == {
        ("persona", "RAMIRO ZUBIZARRETA", "nomina"), ("persona", "NOELIA BENGOECHEA", "nomina")}
    assert keys(ms, "ci") == {("ci", "9111222", "nomina"), ("ci", "9333444", "nomina")}
    assert "9111222" in one(ms, "persona", "RAMIRO ZUBIZARRETA").contexto


def test_person_name_variants_collapse_within_a_document():
    text = ("VISTO: la gestión del funcionario Sr. Fabricio Lombardo; RESUELVE: incluir al funcionario "
            "Sr. Fabricio Ezequiel Lombardo, CI Nº 9.555.666, y notificar al Sr. Lombardo.-")
    ms = extract_entities(text)
    assert keys(ms, "persona") == {("persona", "FABRICIO EZEQUIEL LOMBARDO", "funcionario")}
    assert keys(ms, "ci") == {("ci", "9555666", "funcionario")}


def test_name_right_before_ci_without_cue():
    ms = extract_entities("prorrogar la pasantía del estudiante de la Universidad de la República, "
                          "Leandro Iturralde, C.I. Nº 9777888.-")
    assert ("persona", "LEANDRO ITURRALDE", "") in keys(ms)
    assert ("organizacion", "UDELAR", "") in keys(ms)
    assert "9777888" in one(ms, "persona", "LEANDRO ITURRALDE").contexto


@pytest.mark.parametrize("text", [
    "que cumple tareas de asesor del Sr. Alcalde del Municipio C;",
    "la Arq. Asesora del Centro Comunal Zonal Nº 8 expresó su conformidad;",
    "el inmueble sito en la calle Dr. Evaristo Mendizábal 1234 de esta ciudad;",
    "frente al Hospital Dr. Evaristo Mendizábal, en el barrio;",
    "LOS FUNCIONARIOS DE LOS SERVICIOS CENTROS COMUNALES ZONALES USUARIOS DEL SISTEMA;",
    "SE SANCIONA AL FUNCIONARIO MUNICIPAL AFECTADO POR LA MEDIDA;",
    "notificar a la Sra. Bengoechea y al Sr. Zubizarreta;",        # surname only: not a join key
    "Montevideo, 21 de Diciembre de 2026.- VISTO: la nota presentada por Vecinos Unidos;",
])
def test_no_false_persons(text):
    assert not keys(extract_entities(text), "persona")


@pytest.mark.parametrize("text", [
    "que la empresa adjudicataria presta su conformidad a la ampliación;",
    "a los efectos de la firma del convenio se entiende conveniente;",
    "la Cooperativa responderá por el uso indebido y la cooperativa encargada de la obra;",
    "se trata de una sociedad basada en el conocimiento y de una institución de referencia;",
    "La Intendencia de Montevideo (en adelante IdeM), RUT 211763350018, con domicilio en la Av. 18 de Julio;",
])
def test_no_false_organizations(text):
    assert not keys(extract_entities(text), "organizacion")


def test_own_rut_is_propio_and_other_parties_are_linked():
    text = ("POR UNA PARTE: La Intendencia de Montevideo (en adelante IdeM), RUT 211763350018, y POR OTRA "
            "PARTE: La Sociedad de Fomento Los Ceibos (en adelante “la Sociedad”), RUT 219888770015, "
            "representada por ....; y la Asociación Civil Barrio Activo, la Cooperativa de Vivienda "
            "Nuevo Amanecer y una asociación civil denominada Barrio Activo adhieren.")
    ms = extract_entities(text)
    assert keys(ms, "rut") == {("rut", "211763350018", "propio"), ("rut", "219888770015", "")}
    assert keys(ms, "organizacion") == {
        ("organizacion", "SOCIEDAD DE FOMENTO LOS CEIBOS", ""),
        ("organizacion", "BARRIO ACTIVO", ""),
        ("organizacion", "COOPERATIVA DE VIVIENDA NUEVO AMANECER", ""),
    }
    assert "Los Ceibos" in one(ms, "rut", "219888770015").contexto


def test_acronym_in_parentheses_is_the_key():
    ms = extract_entities("a favor de la Compañía Oriental de Buses SA (CUTCSA), proveedor N.º 1; y "
                          "luego CUTCSA presentó la factura.")
    assert keys(ms, "organizacion") == {("organizacion", "CUTCSA", "proveedor")}


def test_dates_and_bare_numbers_are_not_entities():
    ms = extract_entities("de fecha 28/09/26, factura N.º 5100239765, área funcional 504000707, "
                          "identificado con el Nº 2809, 700 palmeras secas, Grado SIR 15, el 100% del precio.")
    assert ms == []


def test_empty_input():
    assert extract_entities("") == []
    assert keys(extract_entities("", numero="12/26")) == {("resolucion", "12/26", "propio")}


# --------------------------------------------------------------------------- job

@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    connection = db.connect()
    rows = [
        ("u1", "972/26/5110", "2026-0513-98-000922", HR_TEXT, None),
        ("u2", "5005/26", "2026-5225-98-000911", PURCHASE_TEXT, None),
        ("u3", "5006/26", None, "VISTO: lo dispuesto por Resolución Nº 308/26 y la gestión de la "
                               "funcionaria Sra. Brunilda Ayçaguer, CI 9876543;", "Dra. Olga Etcheverry, Secretaria General"),
        ("u4", None, None, "Texto sin nada reconocible.", None),
    ]
    for unid, numero, expediente, texto, firmante in rows:
        connection.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (unid,))
        connection.execute(
            "insert into resoluciones (unid, numero, expediente, texto, firmante) values (?, ?, ?, ?, ?)",
            (unid, numero, expediente, texto, firmante),
        )
    connection.commit()
    yield connection
    connection.close()


def _counts(conn):
    return (conn.execute("select count(*) from entities").fetchone()[0],
            conn.execute("select count(*) from resolucion_entities").fetchone()[0])


def test_job_extracts_links_and_is_idempotent(conn):
    first = job.run_entities(conn)
    assert first["resolutions"] == 4 and first["without_mentions"] == 1
    assert first["por_tipo"]["persona"] >= 5 and first["mentions"] > 30
    counts = _counts(conn)

    # entities are shared across resolutions: same person / C.I. / cited resolution
    for tipo, valor, expected in [("persona", "BRUNILDA AYCAGUER", 2), ("ci", "9876543", 2),
                                  ("resolucion", "308/26", 2), ("resolucion", "5005/26", 1)]:
        n = conn.execute(
            "select count(distinct re.resolucion_id) from resolucion_entities re "
            "join entities e on e.id = re.entity_id where e.tipo = ? and e.valor_norm = ?",
            (tipo, valor)).fetchone()[0]
        assert n == expected, (tipo, valor)
    nombre = conn.execute("select nombre from entities where tipo = 'persona' and valor_norm = 'BRUNILDA AYCAGUER'")
    assert nombre.fetchone()[0] == "Brunilda Ayçaguer"
    assert {r[0] for r in conn.execute("select distinct extractor from resolucion_entities")} == {"rules-v1"}

    # every resolution is tracked, the one without mentions too, so nothing is pending next run
    tracked = conn.execute(
        "select resolucion_id, mentions from entity_extractions where extractor = 'rules-v1' "
        "order by resolucion_id").fetchall()
    assert [r["resolucion_id"] for r in tracked] == [1, 2, 3, 4] and tracked[3]["mentions"] == 0
    assert sum(r["mentions"] for r in tracked) == counts[1]
    assert conn.execute("select count(*) from entities where tipo like '\\_%' escape '\\'").fetchone()[0] == 0
    assert conn.execute("select count(*) from entities where nombre_norm is null").fetchone()[0] == 0
    second = job.run_entities(conn)
    assert second["resolutions"] == 0 and second["mentions"] == 0
    assert _counts(conn) == counts

    runs = conn.execute("select status, metrics from pipeline_runs where job_name = 'entities'").fetchall()
    assert len(runs) == 2 and all(r["status"] == "ok" for r in runs)
    assert '"resolutions": 4' in runs[0]["metrics"]


def test_job_limit_and_rebuild(conn):
    assert job.run_entities(conn, limit=1)["resolutions"] == 1
    assert job.run_entities(conn)["resolutions"] == 3
    counts = _counts(conn)

    # rows from another extractor survive a rebuild; stale rules-v1 rows and orphans do not
    conn.execute("insert into entities (tipo, valor_norm, nombre) values ('persona', 'X LLM', 'X Llm')")
    other = conn.execute("select id from entities where valor_norm = 'X LLM'").fetchone()[0]
    conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) "
                 "values (1, ?, '', 'llm-v1')", (other,))
    conn.execute("insert into entities (tipo, valor_norm, nombre) values ('persona', 'STALE', 'Stale')")
    stale = conn.execute("select id from entities where valor_norm = 'STALE'").fetchone()[0]
    conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, extractor) "
                 "values (1, ?, '', 'rules-v1')", (stale,))
    conn.commit()

    rebuilt = job.run_entities(conn, rebuild=True)
    assert rebuilt["resolutions"] == 4 and rebuilt["rebuild"] is True
    assert _counts(conn) == (counts[0] + 1, counts[1] + 1)
    assert conn.execute("select count(*) from entities where valor_norm = 'STALE'").fetchone()[0] == 0
    assert conn.execute("select count(*) from resolucion_entities where extractor = 'llm-v1'").fetchone()[0] == 1


def test_cli_subcommand(conn, capsys):
    from pipeline import cli

    assert cli.main(["entities", "--limit", "2"]) == 0
    assert capsys.readouterr().out.startswith("entities: 2 resolutions, ")
    assert cli.main(["entities", "--rebuild"]) == 0
    assert capsys.readouterr().out.startswith("entities: 4 resolutions, ")


def test_bank_accounts_are_not_amounts():
    """An account number printed with the currency of the account is not money."""
    text = ("RESUELVE:\n1.- Aprobar los ganadores según el siguiente detalle:\n"
            "Proyecto | Responsable | Nro de Cédula o RUT | Medio de pago | Nro de Cuenta | Monto | SPFI\n"
            "Plaza Ficticia | Colectivo Ficticio | 219999990013 | Banco Ficticio | $ 9077540600 | $ 123.200,oo | 201\n"
            "Rieles Ficticios | Colectivo Dos | 219999990014 | BROU | C.A: $ 990656371- 00001 | $ 74.647,oo | 202\n"
            "2.- El pago se hará a la cuenta que indicaron los ganadores, caja de ahorros $ 000196172-00001.-\n"
            "3.- La Facultad Ficticia transferirá la cantidad de $ 11935000 (pesos uruguayos once millones).-")
    ms = extract_entities(text, firmante="-")
    assert keys(ms, "monto") == {
        ("monto", "UYU 123200.00", ""), ("monto", "UYU 74647.00", ""), ("monto", "UYU 11935000.00", "")}


def test_plural_cue_names_each_firm():
    ms = extract_entities("SE ADJUDICA LA LICITACIÓN PÚBLICA Nº P999998 A LAS EMPRESAS ZUNILDO QUEBRACHO FICTICIO NAHUEL "
                          "Y INVENTADA SOCIEDAD ANONIMA.", firmante="-")
    assert {k[1] for k in keys(ms, "organizacion")} == {"ZUNILDO QUEBRACHO FICTICIO NAHUEL", "INVENTADA SA"}
    # the plural also names kinds of firms: no legal suffix, no RUT, no entity
    ms = extract_entities("Se intima a las empresas Constructoras de Obras a retirar los materiales.", firmante="-")
    assert not keys(ms, "organizacion")
