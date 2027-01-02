"""RUTs from the supplier register: names, check digit, loading, assignment and merges.

Every name and RUT below is invented (the RUTs have a right check digit unless a test says otherwise).
"""
import json

import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import aliases as aliases_job
from pipeline.jobs import facts as facts_job
from pipeline.jobs import registro as registro_job
from pipeline.search import query as q
from pipeline.tools import call_tool, core
from pipeline.transforms import registro_rut as rr


def rut(n: int, serie: str = "21") -> str:
    """The n-th invented RUT of a series, with its check digit."""
    for base in range(n * 100_000, n * 100_000 + 100):
        for digit in "0123456789":
            if rr.rut_valido(candidate := f"{serie}{base:09d}{digit}"):
                return candidate
    raise AssertionError


# ------------------------------------------------------------------ pure rules

def test_check_digit():
    assert rr.rut_valido("211763350018")                 # the Intendencia's own, printed in every contract
    assert not rr.rut_valido("211763350019") and not rr.rut_valido("217163350018")
    assert not any(rr.rut_valido(bad) for bad in (None, "", "21176335001", "2117633500180", "21176335001X", "٢١١٧٦٣٣٥٠٠١٨"))
    # a remainder that has no check digit (10) is never valid
    assert any(not any(rr.rut_valido(f"21{n:09d}{d}") for d in "0123456789") for n in range(5_000_000, 5_000_030))
    assert not any(rr.rut_valido(placeholder) for placeholder in ("000000000000", "210000000000", "990000000011"))
    assert rr.rut_valido("210001070010")                 # the sum is a multiple of 11: the digit is 0, not 11
    assert rr.rut_valido("010001010015") and not rr.rut_valido("000001000012")     # 00 is no office, whatever the digit


def test_usual_shape():
    assert rr.estructura_usual("211763350018") and rr.estructura_usual("010001010015")
    assert not rr.estructura_usual("231763350018") and not rr.estructura_usual("211763351018")


@pytest.mark.parametrize("a, b", [
    ("Hilados Ficticios S.A.", "HILADOS FICTICIOS SOCIEDAD ANONIMA"),
    ("HILADOS FICTICIOS SA", "HILADOS FICTICIOS S A EN LIQUIDACION"),
    ("Hilados Ficticios SRL", "HILADOS FICTICIOS SOC. DE RESP. LTDA."),
    ("HILADOS FICTICIOS SOCIEDAD DE RESPONSABILIDAD LTDA", "HILADOS FICTICIOS S.R.L."),      # as norm_org writes it
    ("Hilados Ficticios S.A.S.", "HILADOS FICTICIOS SOCIEDAD POR ACCIONES SIMPLIFICADA EN FORMACION"),
    ("Hilados Ltda", "HILADOS LIMITADA"),
    ("H Y F Hilados SA", "HYF HILADOS S A"),
    ("Hilos & Agujas SA", "HILOS Y AGUJAS S.A"),
    ("Compañía Inventada de Hilos SA", "CIA. INVENTADA DE HILOS S.A"),
    ("Hilados S.A.D.", "HILADOS SOCIEDAD ANONIMA DEPORTIVA"),
    ("Hilados S.C.", "HILADOS SOCIEDAD COLECTIVA"),
    ("HILADOS SA", "HILADOS S.A. EN LIQUIDACION DISUELTA LEY 19.288"),
])
def test_same_name(a, b):
    assert rr.clave(a)[:2] == rr.clave(b)[:2]


@pytest.mark.parametrize("a, b", [
    ("HILADOS FICTICIOS SA", "HILADOS FICTICIOS SRL"),
    ("HILADOS FICTICIOS", "HILADOS FICTICIOS SA"),
    ("HILADOS FICTICIOS SA", "HILADOS FICTICIO SA"),
    ("HILADOS FICTICIOS Y QUIMERA SA", "HILADOS FICTICIOS SA"),
    ("COOPERATIVA 1 23", "COOPERATIVA 12 3"),
    ("Mengano Sá", "MENGANO S.A."),                      # a surname, not a legal form
    ("Mengano Sa\u0301", "MENGANO SA"),                   # the same with a combining accent
])
def test_different_names(a, b):
    assert rr.clave(a)[:2] != rr.clave(b)[:2]


def test_a_name_that_is_only_a_legal_form_has_no_match():
    registro = rr.Registro([(rut(1), "SOCIEDAD ANONIMA", "ACTIVO"), (rut(2), "S.A.", "ACTIVO")])
    assert registro.buscar("SOCIEDAD ANONIMA") == registro.buscar("SA") == registro.buscar("") == (None, None)


def test_only_safe_matches():
    registro = rr.Registro([
        (rut(1), "HILADOS FICTICIOS S A", "ACTIVO"),
        (rut(2), "TELAS DOBLES S.R.L.", "ACTIVO"), (rut(3), "TELAS DOBLES LIMITADA", "ACTIVO"),
        (rut(4), "AGUJAS LTDA", "ACTIVO"),
        (rut(5, "15"), "CLUB DE BORDADO", "ACTIVO"),
        (rut(6), "QZ S A", "ACTIVO"), (rut(7), "QZX S A", "ACTIVO"),
        (rut(8), "COMERCIAL S A", "ACTIVO"), (rut(9), "KARAMBOLA", "ACTIVO"),
        (rut(10), "HILADOS FICTICIOS S A Y QUIMERA S A", "ACTIVO"),
    ])
    assert registro.buscar("HILADOS FICTICIOS SA") == (rut(1), None)
    assert registro.buscar("HILADOS FICTICIOS") == (None, None)                       # bare name
    assert registro.buscar("HILADOS FICTICIOS Y TELAS INVENTADAS SA") == (None, None)  # a consortium with a member registered
    assert registro.buscar("HILADOS FICTICIOS SA Y QUIMERA SA") == (rut(10), None)      # a registered consortium
    assert registro.buscar("TELAS DOBLES SRL") == (None, None)                        # two RUTs, one family of forms
    assert registro.buscar("AGUJAS SRL") == (rut(4), "otra_forma_legal")
    assert registro.buscar("CLUB DE BORDADO") == (rut(5, "15"), "otro_departamento")
    assert registro.buscar("QZ SA") == (None, None) and registro.buscar("QZX SA") == (rut(7), None)
    assert registro.buscar("COMERCIAL SA") == (None, None)                            # a word that names no company
    assert registro.buscar("KARAMBOLA") == (None, None)                               # one word, no legal form


def test_names_without_legal_form():
    registro = rr.Registro([
        (rut(1), "CLUB QUIMERA", None), (rut(2, "22"), "RED DE HILOS", None),
        (rut(3), "RED ABCD", None), (rut(4), "RED ABCDE", None),                       # 7 and 8 letters
        (rut(5), "ESTUDIO ZAFIRO", None), (rut(6), "ESTUDIO ZAFIRO S.A.", None),
        (rut(7), "CLUB DE LANA", None), (rut(8, "15"), "CLUB DE LANA", None),
    ])
    assert registro.buscar("Club Quimera") == (rut(1), None)
    assert registro.buscar("RED DE HILOS") == (rut(2, "22"), None)
    assert registro.buscar("RED ABCD") == (None, None) and registro.buscar("RED ABCDE") == (rut(4), None)
    assert registro.buscar("ESTUDIO ZAFIRO") == (None, None)            # it may be the S.A. with its form left out
    assert registro.buscar("ESTUDIO ZAFIRO SA") == (rut(6), None)
    assert registro.buscar("CLUB DE LANA") == (None, None)              # two, although one is of another departamento


@pytest.mark.parametrize("nombre, oficial, esperado", [
    ("TALLER QUIMERA", "BORDADOS QUIMERA SRL", True),
    ("BQF SA", "BORDADOS QUIMERA FICTICIA SRL", True),                       # its acronym
    ("HILOS Y AGUJAS SA", "HILOS & AGUJAS S.A.", True),
    ("COOPERATIVA DE BORDADORAS", "COOPERATIVA DE TEJEDORES", False),
    ("CONSTRUCCION ALFA SA", "CONSTRUCCIONES BETA SRL", False),
    ("INGENIEROS ALFA SA", "INGENIEROS BETA SA", False),
    ("BQ SA", "BORDADOS QUIMERA FICTICIA SRL", False),                       # two letters are no evidence
    ("CONSORCIO HILADOS FICTICIOS Y TELAS SUELTAS", "HILADOS FICTICIOS SA", False),
    ("HILADOS FICTICIOS SA", "HILADOS FICTICIOS S A Y TELAS SUELTAS S A", False),
    ("HILADOS Y TELAS SA", "HILADOS Y LANAS SA", False),
    ("ASOCIACION PARA LA CULTURA", "FUNDACION PARA EL DESARROLLO", False),
    ("TRANSPORTES SAN JOSE SA", "CONSTRUCCIONES SAN MARCOS SRL", False),
    ("BORDADOS SANTA QUIMERA SA", "TELAS SANTA FICTICIA SA", False),
    ("TALLER SAN QUIMERO", "BORDADOS SAN QUIMERO SA", True),
    ("COOPERATIVA 2000", "SERVICIOS 2000 SA", False),
    ("SEGUROS DEL URUGUAY SA", "HILADOS DEL URUGUAY SA", False),
    ("HILADOS DEL SUR SA", "HILADOS FICTICIOS SA", False),                   # one word in common, the others differ
    ("TELAS MARTIN SA", "TELAS MARTINEZ SA", False),
    ("HILO FILMS LTDA", "HILOFILM LTDA", True),
    ("HILADOS FICTICIOS - TELAS SUELTAS", "HILADOS FICTICIOS S.A.", False),
    ("HILADOS FICTICIOS / TELAS SUELTAS", "HILADOS FICTICIOS S.A.", False),
    ("UNION TRANSITORIA HILADOS FICTICIOS TELAS", "HILADOS FICTICIOS S.A.", False),
    ("HILADOS FICTICIOS SA TELAS SUELTAS SA", "HILADOS FICTICIOS S.A.", False),
])
def test_compatible_names(nombre, oficial, esperado):
    assert rr.compatible(nombre, oficial) is esperado


def test_the_name_as_written_shows_a_joint_name():
    assert rr.compatible("HILADOS FICTICIOS TELAS", "HILADOS FICTICIOS SA")
    assert not rr.compatible("HILADOS FICTICIOS TELAS", "HILADOS FICTICIOS SA", "Hilados Ficticios – Telas")
    assert not rr.es_conjunto("HILADOS-FICTICIOS S/A") and not rr.es_conjunto("Hilados S.A.")


def test_reported_as_another_name_only_when_nothing_is_shared():
    assert rr.parecido("HILADOS FICTICIOS SA", "HILADOS FICTICIOS S A Y TELAS SUELTAS S A")
    assert not rr.parecido("HILADOS FICTICIOS SA", "TELAS SUELTAS S A")
    assert not rr.parecido("COOPERATIVA DE BORDADORAS", "COOPERATIVA DE TEJEDORES")


@pytest.mark.parametrize("nombre, esperado", [
    ("HILADOS FICTICIOS S.A.", True), ("CLUB DE BORDADO", True), ("QUIMERA INC (SUCURSAL)", True),
    ("COOPERATIVA 2000", True), ("FULANO Y MENGANO S.C.", True),
    # words of an organization that are also surnames, given names or the trade of one person
    ("URUGUAY FULANO MENGANO", False), ("FULANO CAMARA", False), ("IGLESIA FULANO", False), ("CONSEJO MENGANA", False),
    ("TALLER FULANO", False), ("ESTUDIO MENGANA", False), ("SERVICIOS FULANO", False), ("TRANSPORTES MENGANO", False),
    ("TALLER FULANO Y MENGANO SOCIEDAD DE HECHO", False), ("TALLER FULANO Y MENGANO S.D.H.", False),
    ("FULANO MENGANO SÁ", False), ("Fulano Mengano Sá", False), ("FULANO SA", True),
    ("FULANO INEXISTENTE", False), ("MENGANA S. A. FICTICIO", False), ("FICTICIO MENGANA S", False),
    ("SOCIEDAD DE HECHO FULANO INEXISTENTE Y MENGANA FICTICIO", False), ("KARAMBOLA", False), ("", False),
])
def test_only_names_that_say_they_are_organizations(nombre, esperado):
    assert rr.es_organizacion(nombre) is esperado


# ------------------------------------------------------------------ the job

NOMBRES = {
    1: "HILADOS FICTICIOS SA",           # no RUT in the texts, in the register
    2: "BORDADOS QUIMERA SA",            # has a RUT in the texts ...
    3: "TALLER BORDADOS QUIMERA SRL",    # ... and this is the official name of that RUT: one company
    4: "TEJIDOS INVENTADOS SA",          # a RUT in the texts ...
    5: "AGUJAS APARENTES SA",            # ... whose official name is this unrelated one: they stay apart
    6: "FULANO INEXISTENTE",             # a possible natural person
    7: "MINISTERIO DE BORDADO",          # a public body
    8: "LUMINARIAS DUDOSAS SA",          # a RUT with a typo in the texts
    9: "TELAS SUELTAS SA",               # its RUT is printed elsewhere without a name
    10: "CONSORCIO HILADOS FICTICIOS Y TELAS SUELTAS",
    11: "FAROLES TORCIDOS SA",           # the text gives a RUT that the register gives to another name
}
R_HILADOS, R_QUIMERA, R_AGUJAS, R_FULANO, R_MINISTERIO, R_LUMINARIAS, R_TELAS, R_FAROLES = (rut(n) for n in range(21, 29))
R_MAL = R_LUMINARIAS[:-1] + str((int(R_LUMINARIAS[-1]) + 1) % 10)
TEXTOS = {2: R_QUIMERA, 4: R_AGUJAS, 8: R_MAL, 11: rut(40)}            # entity -> RUT printed next to it
CSV = [
    (R_HILADOS, "HILADOS FICTICIOS SOCIEDAD ANONIMA", "ACTIVO"), (R_QUIMERA, "TALLER BORDADOS QUIMERA S.R.L.", "BAJA DGI"),
    (R_AGUJAS, "AGUJAS APARENTES S A", "ACTIVO"), (R_FULANO, "FULANO INEXISTENTE", "ACTIVO"),
    (R_MINISTERIO, "MINISTERIO DE BORDADO", "ACTIVO"), (R_LUMINARIAS, "LUMINARIAS DUDOSAS S.A", "ACTIVO"),
    (R_TELAS, "TELAS SUELTAS S.A.", "EN INGRESO"), (R_FAROLES, "FAROLES TORCIDOS S A", "ACTIVO"),
    (rut(50), "OTRA COSA S A", None),
]


def write_csv(path, rows=CSV, header="rut,nombre,estado,nombre_norm"):
    path.write_text("\n".join([header, *(f'{r},"{n}",{e or ""},X' for r, n, e in rows)]) + "\n", encoding="utf-8")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "RUT_REGISTER_PATH", tmp_path / "ruts.csv")
    core._schema_cache.clear()
    c = db.connect()
    facts_job.ensure_schema(c)
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)",
                  [(i, n, n.title()) for i, n in NOMBRES.items()])
    ruts = {value: 100 + i for i, value in enumerate([*TEXTOS.values(), R_TELAS])}
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, 'rut', ?, ?)",
                  [(i, value, value) for value, i in ruts.items()])
    for i in range(1, 21):
        c.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (f"u{i}",))
        c.execute("insert into resoluciones (id, unid, numero, fecha, resumen, texto) values (?, ?, ?, '2044-05-01', 'x', 't')",
                  (i, f"u{i}", f"{i}/44"))
    mentions = [(i, i, "proveedor", f"la empresa {n}") for i, n in NOMBRES.items()]
    mentions += [(i, ruts[value], "", f"la empresa {NOMBRES[i]}") for i, value in TEXTOS.items()]
    mentions.append((15, ruts[R_TELAS], "", "inscripta en el RUT"))
    c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, ?, ?, 't')",
                  mentions)
    for rid in (1, 3):
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, monto, "
                  "moneda, caso_clave, confianza, reglas, extractor) values (?, 'INTENDENTE', 'pago', 'directa', 'autoriza', ?, 10, "
                  "'UYU', ?, 'alta', 't', 't')", (rid, rid, f"RES:{rid}"))
    c.commit()
    db.refresh_derived(c)
    yield c
    c.close()


def actors(c) -> dict:
    """name entity id -> its actor."""
    return {row["e"]: dict(row) for row in c.execute(
        "select ae.entity_id e, ae.via, a.* from actor_entities ae join actores a on a.actor_id = ae.actor_id")}


def dump(c):
    return [[tuple(row) for row in c.execute(f"select * from {t} order by 1, 2")]
            for t in ("actores", "actor_entities", "rut_registro", "rut_revision")]


def test_without_the_file_only_the_texts_count(conn):
    m = aliases_job.run_aliases(conn)
    a = actors(conn)
    assert m["registro_filas"] == m["actores_con_rut_del_registro"] == 0 and "register" not in aliases_job.summary_line(m)
    assert {i: a[i]["rut"] for i in NOMBRES} == {i: TEXTOS.get(i) for i in NOMBRES}
    assert a[2]["rut_fuente"] == "texto" and a[1]["rut_fuente"] is None
    assert a[8]["rut_valido"] == 0 and a[2]["rut_valido"] == 1 and a[8]["rut"] == R_MAL      # flagged, not deleted
    assert [tuple(r) for r in conn.execute("select actor_id, motivo, rut from rut_revision")] == [(8, "rut_invalido", R_MAL)]


def test_assignment_provenance_and_merges(conn):
    write_csv(settings.RUT_REGISTER_PATH)
    m = aliases_job.run_aliases(conn)
    a = actors(conn)
    hilados = a[1]
    assert (hilados["rut"], hilados["rut_fuente"], hilados["rut_valido"], hilados["rut_estado"], hilados["rut_nombre"]) == (
        R_HILADOS, "registro", 1, "ACTIVO", "HILADOS FICTICIOS SOCIEDAD ANONIMA")
    assert hilados["n_ruts"] == 0                                         # none seen in the texts
    assert a[2]["actor_id"] == a[3]["actor_id"] and a[3]["rut_fuente"] == "texto"       # the text has the RUT
    assert a[2]["rut_estado"] == "BAJA DGI" and "registro" in {a[2]["via"], a[3]["via"]}
    assert a[4]["actor_id"] != a[5]["actor_id"] and a[4]["rut"] == R_AGUJAS and a[5]["rut"] is None
    assert a[6]["rut"] is None and a[7]["rut"] is None and a[10]["rut"] is None
    assert a[8]["rut"] == R_MAL                                            # the text wins, even with a typo
    assert a[9]["rut"] == R_TELAS and a[9]["actor_id"] in {x["actor_id"] for i, x in a.items() if i >= 100}   # its number joins it
    review = {(r["motivo"], r["actor_id"]): dict(r) for r in conn.execute("select * from rut_revision")}
    assert set(review) == {("rut_invalido", 8), ("rut_de_otro_actor", 5), ("otro_nombre", 4), ("otro_rut", 11)}
    assert review["rut_invalido", 8]["rut_registro"] == R_LUMINARIAS
    assert review["rut_de_otro_actor", 5]["otro_actor_id"] == 4
    assert review["otro_rut", 11]["rut_registro"] == R_FAROLES
    assert m["actores_con_rut_del_registro"] == 2 and "2 RUTs from the register" in aliases_job.summary_line(m)


def test_idempotent_and_undone_without_the_file(conn):
    aliases_job.run_aliases(conn)
    texts_only = dump(conn)
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    loaded = dump(conn)
    m = aliases_job.run_aliases(conn)
    assert dump(conn) == loaded and m["registro_escritas"] == m["actores_written"] == m["actor_entities_written"] == 0
    settings.RUT_REGISTER_PATH.unlink()
    aliases_job.run_aliases(conn)
    assert dump(conn) == texts_only
    metrics = json.loads(conn.execute("select metrics from pipeline_runs order by id desc limit 1").fetchone()[0])
    assert metrics["registro_borradas"] > 0


def test_two_spellings_of_one_registered_name_become_one_actor(conn):
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (50, 'organizacion', "
                 "'COMPANIA DE HILOS INVENTADOS SA', 'x'), (51, 'organizacion', 'CIA DE HILOS INVENTADOS SA', 'y')")
    conn.commit()
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(60), "CIA. DE HILOS INVENTADOS S.A.", "ACTIVO")])
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[50]["actor_id"] == a[51]["actor_id"] and a[50]["rut"] == rut(60) and a[50]["rut_fuente"] == "registro"


def test_natural_persons_and_bad_rows_are_not_loaded(conn):
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (R_MAL, "TELAS MALAS S A", "ACTIVO"), (rut(61), "MENGANA FICTICIO S", "ACTIVO")])
    m = registro_job.load_register(conn)
    loaded = {row[0] for row in conn.execute("select rut from rut_registro")}
    assert not loaded & {R_FULANO, R_MAL, rut(61)}
    assert (m["registro_personas"], m["registro_rut_invalido"], m["registro_filas"]) == (2, 1, len(CSV) - 1)


@pytest.mark.parametrize("broken", ["header", "short", "latin-1", "folder"])
def test_a_broken_file_keeps_what_was_loaded(conn, broken):
    write_csv(settings.RUT_REGISTER_PATH)
    registro_job.load_register(conn)
    before = dump(conn)[2]
    if broken == "header":
        write_csv(settings.RUT_REGISTER_PATH, header="a,b,c,d")
    elif broken == "latin-1":
        settings.RUT_REGISTER_PATH.write_bytes("rut,nombre,estado\n1,HILADOS ÑANDÚ SA,\n".encode("latin-1"))
    elif broken == "folder":
        settings.RUT_REGISTER_PATH.unlink()
        settings.RUT_REGISTER_PATH.mkdir()
    else:
        write_csv(settings.RUT_REGISTER_PATH, CSV[:2])
    m = aliases_job.run_aliases(conn)
    assert m["registro_error"] and dump(conn)[2] == before and "NOT loaded" in aliases_job.summary_line(m)


def test_views_and_tools_say_where_the_rut_comes_from(conn):
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    facts_job.link_partes(conn)
    extra = ["actor_rut_fuente", "actor_rut_estado", "actor_rut_nombre"]
    for view in ("v_actor_actos", "v_actor_actos_personal", "v_actor_resumen", "v_actor_resumen_anual"):
        columns = [row[1] for row in conn.execute(f"pragma table_info({view})") if "aplicadas" not in row[1] and row[1] not in ("licitacion", "modifica_a", "motivo", "n_multas", "actor_clase", "actor_sigla", "monto_ur", "cita", "conjunta", "monto_de_parte", "mayor")]      # added later
        assert columns[-3:] == extra, view
    assert tuple(conn.execute("select total, actor_rut_fuente, actor_rut_estado from v_actor_resumen where actor_rut = ?",
                              (R_HILADOS,)).fetchone()) == (10, "registro", "ACTIVO")
    row = call_tool("find_entities", {"text": "hilados ficticios sa"})["entities"][0]
    assert (row["rut"], row["rut_fuente"], row["rut_nombre"]) == (R_HILADOS, "registro", "HILADOS FICTICIOS SOCIEDAD ANONIMA")
    assert "rut_valido" not in row                                         # only said when it is wrong
    assert call_tool("entity_resolutions", {"rut": R_HILADOS})["actor"]["rut_fuente"] == "registro"
    assert call_tool("related_entities", {"rut": R_MAL})["actor"]["rut_valido"] is False


def test_a_database_without_the_new_columns_still_answers(conn):
    """The query tools open the file read-only: they can meet it before `reso aliases` has migrated it."""
    aliases_job.run_aliases(conn)
    for view in ("v_ranking_gasto_observado", "v_actor_resumen_anual", "v_actor_resumen", "v_actor_actos_personal", "v_actor_actos"):
        conn.execute(f"drop view {view}")
    for column in q.RUT_COLUMNS:
        conn.execute(f"alter table actores drop column {column}")
    assert q.actors_by_rut(conn, R_QUIMERA)[0]["rut"] == R_QUIMERA
    assert q.find_entities(conn, "bordados quimera")[0]["rut"]


def add(c, entity_id, nombre, numero=None, resolucion=16):
    """One more organization, with a RUT printed next to it when `numero` is given."""
    c.execute("insert into entities (id, tipo, valor_norm, nombre) values (?, 'organizacion', ?, ?)", (entity_id, nombre, nombre))
    mentions = [(resolucion, entity_id, "proveedor", nombre)]
    if numero:
        c.execute("insert or ignore into entities (tipo, valor_norm, nombre) values ('rut', ?, ?)", (numero, numero))
        rut_id = c.execute("select id from entities where tipo = 'rut' and valor_norm = ?", (numero,)).fetchone()[0]
        mentions.append((resolucion, rut_id, "", nombre))
    c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
                  "values (?, ?, ?, ?, 't')", mentions)
    c.commit()


@pytest.mark.parametrize("dueno, persona", [
    ("CONSORCIO ZAFIRO LARGO Y LANAS SA", 0),          # a consortium printed with the number of a member
    ("DIRECCION NACIONAL DE ZAFIRO", 0),               # a public body
    ("ZAFIRO PERENGANO", 1),                           # a possible natural person
])
def test_an_actor_that_may_not_be_the_company_is_not_merged(conn, dueno, persona):
    add(conn, 49, "ZAFIRO LARGO SA", resolucion=17)
    add(conn, 50, dueno, rut(60))
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(60), "ZAFIRO LARGO S.A.", "ACTIVO")])
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[50]["rut"] == rut(60) and a[50]["posible_persona_fisica"] == persona
    assert a[49]["actor_id"] != a[50]["actor_id"] and a[49]["rut"] is None
    assert conn.execute("select motivo, otro_actor_id from rut_revision where actor_id = 49").fetchone()[:] == ("rut_de_otro_actor", 50)


def test_every_name_of_the_other_actor_must_be_compatible(conn):
    add(conn, 50, "HILADOS DEL SUR SA", R_HILADOS, 16)
    add(conn, 51, "UNIDAD INVENTADA", R_HILADOS, 17)           # the texts already put both under one RUT
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[50]["actor_id"] == a[51]["actor_id"] != a[1]["actor_id"]


def test_near_misses_are_listed_and_not_used(conn):
    add(conn, 50, "AGUJAS LARGAS SRL", resolucion=16)
    add(conn, 51, "CLUB DE BORDADO", resolucion=17)
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (52, 'organizacion', 'LANA PURA', 'x'), "
                 "(53, 'organizacion', 'LANA PURA SA', 'x')")       # one actor ('sufijo'), two registered names
    conn.commit()
    write_csv(settings.RUT_REGISTER_PATH, [
        *CSV, (rut(60), "AGUJAS LARGAS LTDA", None), (rut(61, "15"), "CLUB DE BORDADO", None),
        (rut(62), "LANA PURA S A", None), (rut(63), "RED LANA PURA", None)])
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[50]["rut"] is None and a[51]["rut"] is None and a[52]["rut"] == a[53]["rut"] == rut(62)
    assert {tuple(row) for row in conn.execute("select actor_id, motivo, rut_registro from rut_revision where actor_id in (50, 51)")} == {
        (50, "otra_forma_legal", rut(60)), (51, "otro_departamento", rut(61, "15"))}
    registro = rr.Registro([(rut(62), "LANA PURA S A", None), (rut(63), "LANAS PURAS S A", None)])
    assert registro.candidatos(["LANA PURA SA", "LANAS PURAS SA"])[0] == {rut(62), rut(63)}       # -> varios_rut


def test_natural_persons_get_nothing_from_the_register(conn):
    add(conn, 50, "PERENGANO APARENTE", R_TELAS)
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    a = actors(conn)[50]
    assert a["posible_persona_fisica"] == 1 and (a["rut_fuente"], a["rut_valido"]) == ("texto", 1)
    assert a["rut_nombre"] is None and a["rut_estado"] is None
    conn.execute("update entities set valor_norm = ? where tipo = 'rut' and valor_norm = ?", (rut(70)[:-1] + "x", R_TELAS))
    conn.execute("update entities set valor_norm = '210000000000' where valor_norm like '%x'")
    conn.commit()
    aliases_job.run_aliases(conn)
    assert conn.execute("select nombre from rut_revision where actor_id = 50").fetchone()[0] == "(personas físicas)"


def test_a_link_to_nowhere_is_not_an_absent_file(conn, tmp_path):
    write_csv(settings.RUT_REGISTER_PATH)
    registro_job.load_register(conn)
    settings.RUT_REGISTER_PATH.unlink()
    settings.RUT_REGISTER_PATH.symlink_to(tmp_path / "gone.csv")
    m = registro_job.load_register(conn)
    assert m["registro_error"] and m["registro_filas"] == conn.execute("select count(*) from rut_registro").fetchone()[0] > 0


def test_an_existing_database_is_upgraded_in_place(conn):
    aliases_job.run_aliases(conn)
    before = [tuple(row) for row in conn.execute("select actor_id, nombre, rut from actores order by 1")]
    for view in ("v_ranking_gasto_observado", "v_actor_resumen_anual", "v_actor_resumen", "v_actor_actos_personal", "v_actor_actos"):
        conn.execute(f"drop view {view}")
    for column in q.RUT_COLUMNS:
        conn.execute(f"alter table actores drop column {column}")
    conn.execute("drop table rut_registro")
    conn.execute("drop table rut_revision")
    conn.commit()
    c = db.connect()
    try:
        assert [row[1] for row in c.execute("pragma table_info(actores)")][-4:] == list(q.RUT_COLUMNS)
        assert q.actors_by_rut(c, R_QUIMERA)[0]["rut"] == R_QUIMERA             # migrated, `reso aliases` not run yet
        aliases_job.run_aliases(c)
        assert [tuple(row) for row in c.execute("select actor_id, nombre, rut from actores order by 1")] == before
    finally:
        c.close()


def test_the_web_page_says_when_no_resolution_prints_the_rut(conn):
    from fastapi.testclient import TestClient

    from pipeline.web import app as web

    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    facts_job.link_partes(conn)
    client = TestClient(web.create_app())
    assert "según el registro de proveedores" in client.get("/entidad/1").text
    assert "según el registro de proveedores" not in client.get("/entidad/3").text


def test_the_web_page_when_the_rut_is_printed_without_the_name(conn):
    from fastapi.testclient import TestClient

    from pipeline.web import app as web

    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    facts_job.link_partes(conn)
    client = TestClient(web.create_app())
    conn.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, "
                 "caso_clave, confianza, reglas, extractor) values (9, 'INTENDENTE', 'pago', 'directa', 'autoriza', 9, 'RES:9', 'alta', 't', 't')")
    conn.commit()
    facts_job.link_partes(conn)
    assert "no consta en las resoluciones" in client.get("/entidad/1").text
    page = client.get("/entidad/9").text
    assert "ninguna resolución lo da junto al nombre" in page and "no consta en las resoluciones" not in page


def test_an_empty_variable_is_not_the_current_folder():
    import os
    import subprocess
    import sys

    out = subprocess.run([sys.executable, "-c", "from pipeline.config import settings; print(settings.RUT_REGISTER_PATH)"],
                         env={**os.environ, "RESO_RUT_REGISTER": "", "RESO_DATA_DIR": "/datos"}, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "/datos/ruts.csv"


def test_the_register_itself_is_not_open_to_queries(conn):
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    facts_job.link_partes(conn)
    for sql in ("select nombre from rut_registro", "select count(*) from RUT_REGISTRO", 'select x.rut from "rut_registro" x',
                "with t as (select * from main.rut_registro) select count(*) from t",
                "select a.nombre from actores a where a.rut in (select rut from rut_registro)"):
        error = call_tool("sql_query", {"sql": sql})["error"]
        assert error["type"] == "not_allowed" and "rut_nombre" in error["hint"], sql
    tables = call_tool("describe_schema", {})["tables"]
    assert "rut_registro" not in tables and "rut_revision" in tables
    assert call_tool("sql_query", {"sql": "select count(*) from actores where rut_nombre is not null"})["rows"][0][0] > 0
    assert call_tool("sql_query", {"sql": "select count(*) from v_actor_resumen"})["rows"][0][0] > 0


def test_a_rut_of_the_register_finds_the_company(conn):
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    assert [e["id"] for e in call_tool("find_entities", {"text": R_HILADOS})["entities"]] == [1]
    assert [e["id"] for e in call_tool("find_entities", {"text": R_HILADOS, "tipo": "organizacion"})["entities"]] == [1]
    assert call_tool("find_entities", {"text": R_HILADOS, "tipo": "rut"})["entities"] == []
    printed = call_tool("find_entities", {"text": R_QUIMERA})["entities"]
    assert [e["tipo"] for e in printed] == ["rut"] and printed[0]["actor_id"] == 2         # as before


def test_an_unusual_rut_is_reported_and_kept(conn):
    raro = next(r for d in range(10) if rr.rut_valido(r := f"9912345600{1}{d}"))
    add(conn, 50, "ZAFIRO RARO SA", raro)
    write_csv(settings.RUT_REGISTER_PATH)
    aliases_job.run_aliases(conn)
    a = actors(conn)[50]
    assert (a["rut"], a["rut_valido"]) == (raro, 1)
    assert [r[0] for r in conn.execute("select motivo from rut_revision where actor_id = 50")] == ["rut_estructura"]


def test_a_surname_that_looks_like_a_legal_form_gets_nothing(conn):
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (50, 'organizacion', 'PERENGANO SA', 'Perengano Sá')")
    conn.commit()
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(60), "PERENGANO S.A.", "ACTIVO")])
    aliases_job.run_aliases(conn)
    assert actors(conn)[50]["rut"] is None


def test_a_joint_name_known_by_its_sign_is_not_merged_with_a_member(conn):
    add(conn, 50, "ZAFIRO LARGO LANAS", rut(60))
    conn.execute("update entities set nombre = 'Zafiro Largo - Lanas' where id = 50")
    add(conn, 49, "ZAFIRO LARGO SA", resolucion=17)
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(60), "ZAFIRO LARGO S.A.", "ACTIVO")])
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[49]["actor_id"] != a[50]["actor_id"] and a[49]["rut"] is None


def test_a_rut_that_two_actors_claim_is_given_to_no_third(conn):
    add(conn, 49, "ZAFIRO LARGO SA", resolucion=18)
    add(conn, 50, "ZAFIRO LARGO SRL", rut(60), 16)
    add(conn, 51, "TELAS PERLA SA", rut(60), 17)                # a tie: both keep the number
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(60), "ZAFIRO LARGO S.A.", "ACTIVO")])
    aliases_job.run_aliases(conn)
    a = actors(conn)
    assert a[50]["rut"] == a[51]["rut"] == rut(60) and len({a[i]["actor_id"] for i in (49, 50, 51)}) == 3
    assert a[49]["rut"] is None
    assert conn.execute("select motivo from rut_revision where actor_id = 49").fetchone()[0] == "rut_de_otro_actor"


def test_an_actor_whose_names_match_two_ruts_gets_none(conn):
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (50, 'organizacion', 'LANA PURA SA', 'x'), "
                 "(51, 'organizacion', 'LANAPURA SAS', 'x')")
    conn.execute("insert into entity_aliases (entity_id, canonical_id, method, evidence) values (51, 50, 'sufijo', 't')")
    conn.commit()
    write_csv(settings.RUT_REGISTER_PATH, [*CSV, (rut(62), "LANA PURA S A", None), (rut(63), "LANAPURA S.A.S.", None)])
    registro_job.load_register(conn)
    aliases_job.write_actores(conn)
    assert actors(conn)[50]["actor_id"] == actors(conn)[51]["actor_id"] and actors(conn)[50]["rut"] is None
    assert {tuple(r) for r in conn.execute("select motivo, rut_registro from rut_revision where actor_id = 50")} == {
        ("varios_rut", rut(62)), ("varios_rut", rut(63))}


def test_an_organization_that_is_also_a_person_gets_nothing(conn):
    add(conn, 50, "RED PERENGANO")                             # the same name as a person in the same resolution
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (51, 'persona', 'RED PERENGANO', 'x')")
    conn.execute("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (16, 51, '', 'x', 't')")
    conn.execute("insert into rut_registro values (?, 'RED PERENGANO', 'ACTIVO', 'RED PERENGANO')", (rut(60),))
    conn.commit()
    aliases_job.write_actores(conn)
    a = actors(conn)
    assert a[50]["actor_id"] == a[51]["actor_id"] and a[50]["tipo"] == "persona_fisica" and a[50]["rut"] is None


def test_totals_follow_a_merge_and_its_undoing(conn):
    conn.executemany("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, beneficiario_entity_id, monto, moneda, "
                     "caso_clave, confianza, reglas, extractor) values (?, 'INTENDENTE', 'pago', 'directa', 'autoriza', ?, ?, 'UYU', ?, 'alta', 't', 't')",
                     [(9, 9, 5, "RES:9"), (2, 2, 7, "RES:2")])
    conn.commit()

    def totales():
        aliases_job.run_aliases(conn)
        facts_job.link_partes(conn)
        a = actors(conn)
        return [conn.execute("select sum(total) from v_actor_resumen where actor_id = ?", (a[i]["actor_id"],)).fetchone()[0]
                for i in (2, 3, 9)], a[9]["rut"]

    assert totales() == ([7, 10, 5], None)
    write_csv(settings.RUT_REGISTER_PATH)
    assert totales() == ([17, 17, 5], R_TELAS)                 # 2 and 3 are one company, 9 joined its number
    settings.RUT_REGISTER_PATH.unlink()
    assert totales() == ([7, 10, 5], None)
