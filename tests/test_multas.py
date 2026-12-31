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
