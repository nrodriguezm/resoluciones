"""Traffic-fine lists (multas-v1). Every plate, number and name below is invented."""
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import facts as job
from pipeline.transforms import multas_parser as mp

BROKEN = "Superar las velocidades máximas permitidas (hasta 20 km)".encode("utf-8").decode("latin-1")

CGM_TEXT = f"""VISTO: las infracciones de tránsito detectadas por los equipos del Centro de Gestión de Movilidad;
EL DIRECTOR GENERAL EN EJERCICIO DE FACULTADES DELEGADAS
RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas en base a las infracciones constatadas.
Matrícula Artículo UR
1. ZZA1001 ART. 13.3.A: {BROKEN} 5
2 . ZZA1002 ART. 13.3.B: Superar las velocidades máximas permitidas (entre 21 y 30 km) 8
3 . ZZA1001 ART. 1/116: Vehículo abandonado 0,59
4 . ZZB 2003 ART. 15.4: No respetar señales luminosas 6
2.- Notifíquese personalmente a los infractores a sus efectos.
3.- Comuníquese y archívese.
"""

DESCARGOS_TEXT = """RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas.
Matrícula Artículo UR Descargos
1. ZZC3001-ART. 13.3.D: Superar las velocidades máximas permitidas (doble o más)-15- No
2. ZZC3002-ART. 4.8: Conductor o pasajeros no usan cinturón de seguridad-2- No
2.- Notifíquese.
"""

PATENTE_TEXT = """RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, la multa dispuesta:
Matrícula Artículo Descargos
1. ZZD4001-Art 7007: CIRCULAR CON DEUDA DE PATENTE-.- No
2. ZZD4002-Art 7007: CIRCULAR CON DEUDA DE PATENTE-.- No
3. ZZD4003-Art 7007: CIRCULAR CON DEUDA DE PATENTE-.- No
2.- Notifíquese.
"""

RESUMEN = "Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas."


def test_repair_encoding_only_touches_broken_runs():
    fixed, changed = mp.repair_encoding(BROKEN)
    assert changed and fixed == "Superar las velocidades máximas permitidas (hasta 20 km)"
    assert mp.repair_encoding("Vehículo abandonado, señal") == ("Vehículo abandonado, señal", False)


def test_parse_space_layout_with_broken_row():
    doc = mp.parse_multas(CGM_TEXT, RESUMEN)
    assert doc.layout == "Matrícula Artículo UR"
    assert (doc.filas, doc.lineas_tabla, doc.fila_max, doc.completo) == (4, 4, 4, True)
    first, second, third, fourth = doc.rows
    assert first.matricula == "ZZA1001" and first.articulo == "13.3.A" and first.monto_ur == 5
    assert first.reparada and "máximas" in first.descripcion and "Ã" not in first.descripcion
    assert (first.categoria, first.banda_velocidad) == ("exceso_velocidad", "hasta_20")
    assert not second.reparada and second.banda_velocidad == "21_a_30" and second.monto_ur == 8
    assert third.monto_ur == pytest.approx(0.59) and third.categoria == "abandono_obstruccion"
    assert fourth.matricula == "ZZB2003" and fourth.categoria == "luz_roja" and fourth.descargos is None
    assert doc.filas_reparadas == 1


def test_parse_dash_layouts():
    doc = mp.parse_multas(DESCARGOS_TEXT, RESUMEN)
    assert [(r.matricula, r.articulo, r.monto_ur, r.descargos) for r in doc.rows] == [
        ("ZZC3001", "13.3.D", 15, "No"), ("ZZC3002", "4.8", 2, "No")]
    assert doc.rows[0].banda_velocidad == "doble_o_mas" and doc.rows[1].categoria == "cinturon_casco"
    patentes = mp.parse_multas(PATENTE_TEXT, RESUMEN)
    assert patentes.filas == 3 and patentes.completo
    assert all(r.monto_ur is None and r.categoria == "patente_deuda" and r.articulo == "7007" for r in patentes.rows)


def test_missing_row_is_reported_as_incomplete():
    doc = mp.parse_multas(CGM_TEXT.replace("2 . ZZA1002 ART. 13.3.B", "ZZA1002 ART 13.3.B sin numero"), RESUMEN)
    assert not doc.completo and doc.filas == 3 and doc.fila_max == 4


DEFECTS_TEXT = """RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas.
Matrícula Artículo UR
 . 123ZZQW ART. 13.3.A: Superar las velocidades máximas permitidas (hasta 20 km) 5
2 . ZZE5002 ART. 15.4: No respetar señ±ales luminosas 6
3 ZZE5003 ART. 13.3.A: Superar las máximas permitidas (hasta 20 km) 5
4. ZZE5004 ART. 18.9.1: Estacionar en lugar prohibido o regulado2
5. ZZE5005 ART. 18.9.1: Estacionar en lugar prohibido o regulado
2.- Notifíquese personalmente a los infractores a sus efectos.
"""


def test_source_defects_are_recovered_and_flagged():
    doc = mp.parse_multas(DEFECTS_TEXT, RESUMEN)
    assert (doc.filas, doc.lineas_tabla, doc.fila_max, doc.lineas_no_fila, doc.completo) == (5, 5, 5, 0, True)
    one, two, three, four, five = doc.rows
    # row number missing: taken from the position
    assert (one.fila, one.matricula, one.monto_ur, one.dudosa) == (1, "123ZZQW", 5, True)
    # half-converted accent, not a defect of the row
    assert two.descripcion == "No respetar señales luminosas" and two.reparada and not two.dudosa
    assert two.categoria == "luz_roja"
    # row number without its dot, and a description with a word missing: the article decides
    assert (three.fila, three.matricula, three.dudosa) == (3, "ZZE5003", True)
    assert (three.categoria, three.banda_velocidad, three.monto_ur) == ("exceso_velocidad", "hasta_20", 5)
    assert (four.monto_ur, four.dudosa) == (2, True)             # UR glued to the text
    assert (five.monto_ur, five.dudosa, five.categoria) == (None, True, "estacionamiento")   # UR not printed
    assert doc.filas_dudosas == 4
    # a number without dot that does not continue the numbering is not taken as a row
    broken = mp.parse_multas(DEFECTS_TEXT.replace("3 ZZE5003", "7 ZZE5003"), RESUMEN)
    assert not broken.completo and broken.lineas_no_fila == 1
    assert mp.parse_row("ZZE5003 ART. 15.4: No respetar señales luminosas 6") is None


LOST_TEXT = """RESUELVE:
1.- Aplicar a los propietarios de los vehículos cuya matrícula se detalla en la siguiente planilla, las multas impuestas.
Matrícula Artículo UR
1 . ZZF6001 ART. 1 3.3.A: Superar las velocidades máximas permitidas (hasta 20 km) 5
2 . ZZF6002 ART. 18.9.3: Estacionado con ticket vencido 1 . ZZF6003 ART. 15.4: No respetar señales luminosas 6
4 . ZZF 6004 6004 ART. 18.9.1: Estacionar en lugar prohibido o regulado 2
5. SIN MATRICULA ART. 3.1.1: No poseer licencia de conducir o tenerla suspendida 15
6 . ZZF6006 ART. 18.9.2: Estacionado sin abonar tarifa 2
7 . ZZF6007 ART. 18.9.2: Estacionado sin abonar tarifa 2
8 . ZZF6008 ART. 18.9.2: Estacionado sin abonar tarifa 2
9 . ZZF6009 ART. 18.9.2: Estacionado sin abonar tarifa 2
1 . ZZF6010 ART. 18.9.2: Estacionado sin abonar tarifa 2
11 . ZZF6011 ART. 18.9.2: Estacionado sin abonar tarifa 2
2.- Notifíquese personalmente a los infractores a sus efectos.
"""


def test_rows_damaged_by_lost_characters_are_recovered():
    """Patterns of the lists of 2023-2025 that were stored as incomplete (multas-v2)."""
    doc = mp.parse_multas(LOST_TEXT, RESUMEN)
    assert (doc.filas, doc.lineas_tabla, doc.fila_max, doc.completo) == (11, 11, 11, True)
    row = {r.fila: r for r in doc.rows}
    assert (row[1].articulo, row[1].monto_ur, row[1].dudosa) == ("13.3.A", 5, True)      # space inside the article
    # two rows joined in one line: the UR before the dot belongs to the first
    assert (row[2].matricula, row[2].articulo, row[2].monto_ur, row[2].dudosa) == ("ZZF6002", "18.9.3", 1, True)
    assert (row[3].matricula, row[3].articulo, row[3].monto_ur, row[3].dudosa) == ("ZZF6003", "15.4", 6, True)
    assert row[2].raw_line == row[3].raw_line and "ticket vencido" in row[3].raw_line
    assert (row[4].matricula, row[4].matricula_raw, row[4].dudosa) == ("ZZF6004", "ZZF 6004 6004", True)
    assert (row[5].matricula, row[5].forma, row[5].dudosa) == ("SINMATRICULA", "SIN MATRICULA", False)
    assert (row[10].matricula, row[10].dudosa) == ("ZZF6010", True)                      # '1 .' where 10 goes
    assert not row[11].dudosa


def test_a_lost_row_stays_reported_and_its_neighbour_is_doubtful():
    """The plate of row 3 is not in the document: nothing to recover, and row 2 may carry its UR."""
    text = LOST_TEXT.replace("ticket vencido 1 . ZZF6003 ART. 15.4: No respetar señales", "señales")
    doc = mp.parse_multas(text, RESUMEN)
    assert (doc.filas, doc.fila_max, doc.completo) == (10, 11, False)
    assert {r.fila: r.dudosa for r in doc.rows}[2] and not {r.fila: r.dudosa for r in doc.rows}[6]
    # a real duplicate (same number, not a cut one) is still kept out
    twice = mp.parse_multas(CGM_TEXT.replace("3 . ZZA1001", "2 . ZZA1001"), RESUMEN)
    assert twice.filas_duplicadas == 1 and not twice.completo


def test_regimen_and_category_edges():
    assert mp.regimen("patente_deuda") == "sucive_patente" and mp.regimen("luz_roja") == "transito"
    assert all(r.regimen == "sucive_patente" for r in mp.parse_multas(PATENTE_TEXT, RESUMEN).rows)
    assert {r.regimen for r in mp.parse_multas(CGM_TEXT, RESUMEN).rows} == {"transito"}
    assert mp.categoria("Carecer de freno de estacionamiento o no funciona adecuadamente") == "luces_equipamiento"
    assert mp.categoria("ESTAC. VEHIC DE CARGA") == "estacionamiento"
    assert mp.categoria("No mantiene distancia al contenedor") == "estacionamiento"
    assert mp.categoria("Carecer de bocina o no funciona") == "luces_equipamiento"
    assert mp.categoria("Circulación incorrecta en rotondas") == "senalizacion_maniobras"
    assert mp.categoria("No exhibir documentacióin del vehículo", "4.1.1") == "documentacion"
    assert mp.categoria("algo nunca visto", "99.9") == "otros"
    assert mp.banda_velocidad("Conducir a velocidad o forma imprudente o desatenta", "13.1") is None
    assert mp.banda_velocidad("Estacionar en doble fila", "18.2.1") is None


def test_not_a_fines_list():
    assert mp.parse_multas("RESUELVE:\n1.- Aplicar una multa de UR 20 a la empresa Ficticia SA.", "Se aplica una multa") is None
    assert all(mp.categoria(d) in mp.CATEGORIAS for d in ("Estacionar en lugar prohibido", "algo nunca visto"))
    assert mp.categoria("algo nunca visto") == "otros"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    connection = db.connect()
    for unid, numero, fecha, texto in [("m1", "901/26/4700", "2026-03-05", CGM_TEXT),
                                       ("m2", "902/26/1500", "2026-04-09", DESCARGOS_TEXT),
                                       ("m3", "903/26/1500", "2026-04-09", PATENTE_TEXT)]:
        connection.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"https://example.invalid/{unid}"))
        connection.execute(
            "insert into resoluciones (unid, numero, fecha, tema, resumen, texto, payload_hash, source_url) "
            "values (?, ?, ?, 'MULTAS CGM', ?, ?, ?, ?)",
            (unid, numero, fecha, RESUMEN, texto, unid, f"https://example.invalid/{unid}"),
        )
    connection.commit()
    yield connection
    connection.close()


def test_job_stores_rows_and_views_answer(conn):
    metrics = job.run_facts(conn)
    assert metrics["multas_filas"] == 9 and metrics["multas_docs"] == 3 and metrics["multas_docs_incompletos"] == 0
    assert metrics["por_tipo"] == {"multas_transito_lote": 3}
    assert conn.execute("select sum(completo), sum(filas), sum(filas_reparadas) from multas_transito_docs").fetchone()[:] == (3, 9, 1)

    plate = conn.execute(
        "select numero, fecha_resolucion, articulo, categoria, monto_ur, source_url from v_multas_por_matricula "
        "where matricula = 'ZZA1001' order by fila").fetchall()
    assert [tuple(r) for r in plate] == [
        ("901/26/4700", "2026-03-05", "13.3.A", "exceso_velocidad", 5.0, "https://example.invalid/m1"),
        ("901/26/4700", "2026-03-05", "1/116", "abandono_obstruccion", 0.59, "https://example.invalid/m1")]

    totals = {r["nivel"] + ":" + r["periodo_resolucion"]: (r["n_multas"], r["n_sin_monto"]) for r in conn.execute("select * from v_multas_totales")}
    assert totals == {"total:TOTAL": (9, 3), "anio:2026": (9, 3), "mes:2026-03": (4, 0), "mes:2026-04": (5, 3)}
    top = conn.execute("select matricula, n_multas, puesto from v_multas_top_matriculas limit 1").fetchone()
    assert tuple(top) == ("ZZA1001", 2, 1)
    year = conn.execute("select categoria, n_multas, puesto from v_multas_ranking_anual where anio_resolucion = '2026' and categoria = 'exceso_velocidad'").fetchone()
    assert tuple(year) == ("exceso_velocidad", 3, 1)
    assert conn.execute("select count(*) from v_multas_ranking_mensual").fetchone()[0] >= 4
    assert conn.execute("select sum(n_multas) from v_multas_por_tipo").fetchone()[0] == 9
    # no person data anywhere near the plates
    for view in ("v_multas_por_matricula", "v_multas_top_matriculas"):
        columns = {d[0] for d in conn.execute(f"select * from {view} limit 0").description}
        assert not columns & {"nombre", "beneficiario_nombre", "ci", "valor_norm"}

    assert job.run_facts(conn)["resolutions"] == 0          # idempotent
    assert conn.execute("select count(*) from multas_transito").fetchone()[0] == 9


def test_rows_without_plate_are_not_one_most_fined_vehicle(conn):
    conn.execute("update resoluciones set texto = ? where unid = 'm1'", (LOST_TEXT.replace("ZZF6006", "SIN MATRICULA"),))
    conn.commit()
    job.run_facts(conn)
    assert conn.execute("select count(*) from multas_transito where matricula = 'SINMATRICULA'").fetchone()[0] == 2
    assert conn.execute("select count(*) from v_multas_top_matriculas where matricula = 'SINMATRICULA'").fetchone()[0] == 0


def test_regimen_column_separates_patente_fines(conn):
    job.run_facts(conn)
    split = dict(conn.execute("select regimen, count(*) from multas_transito group by 1").fetchall())
    assert split == {"transito": 6, "sucive_patente": 3}
    assert conn.execute("select count(*) from multas_transito where dudosa = 1").fetchone()[0] == 0
    row = conn.execute("select regimen, monto_ur from v_multas_por_matricula where matricula = 'ZZD4001'").fetchone()
    assert tuple(row) == ("sucive_patente", None)
    assert {r["regimen"] for r in conn.execute("select regimen from v_multas_por_tipo where categoria = 'patente_deuda'")} == {"sucive_patente"}


def test_columns_are_added_to_a_table_from_the_first_release(conn):
    conn.executescript(
        "drop view if exists v_multas_por_matricula; drop view if exists v_multas_por_tipo; drop table multas_transito;"
        "create table multas_transito (resolucion_id integer not null, fila integer not null, matricula text not null, "
        "matricula_raw text not null, forma text, articulo text, descripcion text, categoria text not null, "
        "banda_velocidad text, monto_ur real, descargos text, reparada integer not null default 0, "
        "raw_line text not null, primary key (resolucion_id, fila));"
        "delete from facts_meta;"
    )
    assert job.run_facts(conn)["multas_filas"] == 9
    assert conn.execute("select count(*) from v_multas_por_matricula where regimen = 'sucive_patente'").fetchone()[0] == 3
