"""Web explorer (`reso web`). Every name, number, C.I., plate and company below is invented."""
import hashlib
import re
import sqlite3
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import embed as embed_job
from pipeline.jobs import web as web_job
from pipeline.search import query as q
from pipeline.tools import core
from pipeline.transforms import embedder as embedder_mod
from pipeline.web import app as webapp

XSS = "<script>alert('xss')</script>"
CI_DOTTED = "9.876.543"          # invented
CI_TABLE = "9123456"             # invented
PLATE = "ZZZ9999"                # not a real plate format in use


class FakeEmbedder:
    def embed(self, texts, batch_size=64):
        out = np.zeros((len(texts), settings.EMBEDDING_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in q._WORD.findall(q.norm(text)):
                if len(word) >= 4:
                    out[i, int(hashlib.md5(word.encode()).hexdigest(), 16) % settings.EMBEDDING_DIM] += 1.0
        return embedder_mod.normalize(out)


OBSERVA = ("RESULTANDO: que el Tribunal de Cuentas observó el gasto por contravenir lo dispuesto en el "
           "artículo 33 del TOCAF; CONSIDERANDO: lo previsto en el artículo 211 literal B) de la Constitución; ")

DOCS = [
    # id, numero, departamento, tema, fecha, resumen, texto
    (1, "301/41", "DESARROLLO URBANO", "EXCEPCIONES", "2041-03-02",
     "Se autoriza exceder la altura reglamentaria de 9 metros, alcanzando 27 metros, en el padrón 990001.",
     "VISTO: la gestión de Edificadora Imaginaria SA;\nRESUELVE:\n1º.- Autorizar exceder la altura.-"),
    (2, "302/41", "RECURSOS FINANCIEROS", "REITERACION DE GASTO", "2041-03-10",
     "Se reitera el gasto de $ 1.000,50 a favor de Servicios Fingidos SRL.",
     "VISTO: el pago a Servicios Fingidos SRL; " + OBSERVA + "RESUELVE: 1º.- Reiterar el gasto.-"),
    (3, "303/41", "RECURSOS FINANCIEROS", "REITERACION DE GASTO", "2041-04-12",
     "Se reitera el gasto de $ 500 a favor de la empresa Zutano Inexistente Perengano.",
     "VISTO: el pago a la empresa unipersonal; " + OBSERVA + "RESUELVE: 1º.- Reiterar el gasto.-"),
    (4, "304/41", "RECURSOS FINANCIEROS", "ADJUDICACIONES", "2041-04-15",
     "Se adjudica la licitación pública P999999 a Servicios Fingidos SRL por la suma de $ 2.000.000.",
     "VISTO: la licitación pública P999999;\nRESUELVE:\n1º.- Adjudicar a Servicios Fingidos SRL.-"),
    (5, "305/41", "GESTIÓN HUMANA", "LICENCIAS", "2041-04-20",
     f"Se autoriza licencia a la funcionaria Perengana Inexistente {XSS}.",
     f"VISTO: la solicitud de la funcionaria Sra. Perengana Inexistente, C.I. {CI_DOTTED}-2, cédula de identidad "
     f"N° 9876543; {XSS}\n| 12 | 5248/25 {CI_TABLE} | FULANA | INVENTADA | 11 |\n"
     "RESUELVE:\n1º.- Autorizar la licencia por la suma de $ 1.234.567.-"),
    (6, "306/41/1500", "MOVILIDAD", "MULTAS DE TRANSITO", "2041-05-06",
     "Se aplican las multas del listado ResolucionInterna_1_20410506.",
     f"VISTO: el listado de multas;\n1 | {PLATE} | 13.3.A | Superar las velocidades máximas | 5\n"
     f"2 | {PLATE} | 15.4 | No respetar señales luminosas | 6\n3 | YYY8888 | 7007 | CIRCULAR CON DEUDA DE PATENTE |"),
]

ACTOS = [
    # id, tipo_acto, etapa, resultado, monto, moneda, beneficiario_entity_id, beneficiario_nombre, caso_clave
    (1, "excepcion_urbanistica", "directa", "autoriza", None, None, 1, "Edificadora Imaginaria SA", "EXP:1"),
    (2, "reiteracion_gasto", "directa", "autoriza", 1000.5, "UYU", 2, "Servicios Fingidos SRL", "EXP:2"),
    (3, "reiteracion_gasto", "directa", "autoriza", 500.0, "UYU", 9, "Zutano Inexistente Perengano", "EXP:3"),
    (4, "adjudicacion", "directa", "autoriza", 2000000.0, "UYU", 2, "Servicios Fingidos SRL", "EXP:4"),
    (5, "licencia", "directa", "autoriza", None, None, 3, "Perengana Inexistente", "EXP:5"),
    (6, "multas_transito_lote", "delegada", "sanciona", None, None, None, None, "RES:306/41/1500"),
]


def build(path: Path, fake, with_data: bool = True) -> None:
    c = db.connect()
    if with_data:
        for rid, numero, depto, tema, fecha, resumen, texto in DOCS:
            unid = f"{rid:032x}"
            url = f"http://example.invalid/{rid}"
            c.execute("insert into raw_documents (unid, source_url, fecha_aprobacion, fetched_at) values (?, ?, ?, '2041-06-01')",
                      (unid, url, fecha))
            c.execute("insert into resoluciones (id, unid, numero, expediente, departamento, tema, fecha, resumen, texto, source_url) "
                      "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (rid, unid, numero, f"2041-4450-98-{rid:06d}", depto, tema, fecha, resumen, texto, url))
        # one more listed in May but never fetched: May is partial, March and April complete
        c.execute("insert into raw_documents (unid, source_url, fecha_aprobacion) values ('ff', 'http://example.invalid/ff', '2041-05-07')")
        c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)", [
            (1, "organizacion", "EDIFICADORA IMAGINARIA SA", "Edificadora Imaginaria SA"),
            (2, "organizacion", "SERVICIOS FINGIDOS SRL", "Servicios Fingidos SRL"),
            (3, "persona", "PERENGANA INEXISTENTE", "Perengana Inexistente"),
            (4, "padron", "990001", "990001"),
            (5, "ci", "9876543", f"C.I. {CI_DOTTED}"),
            (6, "ci", CI_TABLE, f"C.I. {CI_TABLE}"),
            (7, "matricula", PLATE, PLATE),
            (9, "organizacion", "ZUTANO INEXISTENTE PERENGANO", "Zutano Inexistente Perengano"),
        ])
        c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, ?, ?, 'test')", [
            (1, 1, "", "gestión de Edificadora Imaginaria SA"), (1, 4, "cita", "padrón 990001"),
            (2, 2, "proveedor", "a favor de Servicios Fingidos SRL"), (4, 2, "proveedor", "Adjudicar a Servicios Fingidos SRL"),
            (3, 9, "proveedor", "la empresa Zutano Inexistente Perengano"),
            (5, 3, "funcionario", f"la funcionaria Sra. Perengana Inexistente, C.I. {CI_DOTTED}-2 {XSS}"),
            (5, 5, "funcionario", f"C.I. {CI_DOTTED}-2"), (5, 6, "nomina", f"| 5248/25 {CI_TABLE} | FULANA"),
            (6, 7, "", PLATE),
        ])
        for rid, tipo, etapa, resultado, monto, moneda, ent, nombre, caso in ACTOS:
            c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, monto, moneda, "
                      "beneficiario_entity_id, beneficiario_nombre, caso_clave, confianza, reglas, extractor) "
                      "values (?, 'INTENDENTE', ?, ?, ?, ?, ?, ?, ?, ?, 'alta', 'test', 'test')",
                      (rid, tipo, etapa, resultado, monto, moneda, ent, nombre, caso))
        c.execute("insert into acto_urbanismo (resolucion_id, tipo_modificacion, altura_reglamentaria_m, altura_propuesta_m, "
                  "supera_altura, padrones) values (1, 'modificacion_cualificada', 9, 27, 1, '990001')")
        c.executemany("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, articulo, descripcion, "
                      "categoria, monto_ur, raw_line) values (6, ?, ?, ?, ?, ?, ?, ?, 'linea')", [
            (1, PLATE, PLATE, "13.3.A", "Superar las velocidades máximas", "exceso_velocidad", 5.0),
            (2, PLATE, PLATE, "15.4", "No respetar señales luminosas", "luz_roja", 6.0),
            (3, "YYY8888", "YYY8888", "7007", "CIRCULAR CON DEUDA DE PATENTE", "patente_deuda", None),
        ])
        c.execute("insert into multas_transito_docs (resolucion_id, lineas_tabla, filas, fila_max, completo, extractor) "
                  "values (6, 3, 3, 3, 1, 'test')")
        c.commit()
        db.refresh_derived(c)
        embed_job.run(c, embedder=fake)
    c.commit()
    c.close()


@pytest.fixture
def setup(tmp_path, monkeypatch):
    def make(with_data=True):
        fake = FakeEmbedder()
        monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
        monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
        monkeypatch.setattr(embedder_mod, "get_embedder", lambda: fake)
        monkeypatch.delenv("RESO_WEB_ASK", raising=False)
        core._schema_cache.clear()
        webapp._cache.clear()
        build(tmp_path / "t.db", fake, with_data)
        return TestClient(webapp.create_app())
    return make


@pytest.fixture
def client(setup):
    return setup()


ROUTES = [
    "/", "/buscar", "/buscar?q=altura", "/buscar?q=altura+edificio&modo=semantic", "/buscar?q=gasto&modo=keyword",
    "/buscar?tipo_acto=reiteracion_gasto", "/buscar?q=gasto&tipo_acto=reiteracion_gasto&departamento=recursos",
    "/buscar?departamento=DESARROLLO+URBANO&desde=2041-01-01&hasta=2041-12-31", "/buscar?entidad=fingidos",
    "/buscar?desde=no-es-fecha", "/resolucion/1", "/resolucion/301/41", "/resolucion/306/41/1500",
    "/entidad/2", "/entidad/3", "/entidad/7", "/entidades", "/entidades?q=fingidos", "/entidades?q=zzzz&tipo=organizacion",
    "/temas", "/multas", f"/multas?matricula={PLATE}", "/gasto-observado", "/gasto-observado?mes=2041-03",
    "/gasto-observado?mes=1999-01", "/excepciones", "/excepciones?solo_altura=1", "/adjudicaciones",
    "/adjudicaciones?orden=monto_asc", "/adjudicaciones?orden=cualquiera", "/consulta",
    "/consulta?sql=select+count(*)+from+resoluciones", "/preguntar", "/api/tools", "/static/app.css", "/static/ask.js",
]


@pytest.mark.parametrize("url", ROUTES)
def test_every_route_returns_200(client, url):
    r = client.get(url)
    assert r.status_code == 200, r.text[:500]
    if r.headers["content-type"].startswith("text/html"):
        assert "Internal Server Error" not in r.text
        assert "default-src 'none'" in r.headers["content-security-policy"]
        assert r.headers["referrer-policy"] == "no-referrer"


def test_empty_database_shows_empty_states(setup):
    c = setup(with_data=False)
    for url in ROUTES:
        if url.startswith(("/resolucion/", "/entidad/")):
            assert c.get(url).status_code == 404
        else:
            assert c.get(url).status_code == 200, url
    assert "no hay ningún listado de multas" in c.get("/multas").text
    assert "No hay reiteraciones de gasto" in c.get("/gasto-observado").text
    assert "No hay adjudicaciones" in c.get("/adjudicaciones").text
    assert "No hay excepciones" in c.get("/excepciones").text


def test_missing_database_is_reported_not_raised(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "nope.db")
    core._schema_cache.clear()
    webapp._cache.clear()
    c = TestClient(webapp.create_app())
    for url in ("/", "/buscar?q=x", "/multas", "/gasto-observado", "/temas", "/consulta?sql=select+1"):
        r = c.get(url)
        assert r.status_code == 200 and "database not found" in r.text


def test_resolution_text_is_escaped(client):
    for url in ("/resolucion/5", "/buscar?q=licencia&modo=keyword", "/buscar?q=perengana", "/entidad/3",
                "/buscar?tipo_acto=licencia", "/consulta?sql=select+resumen,texto+from+resoluciones+where+id=5"):
        text = client.get(url).text
        assert "<script>alert" not in text, url
        assert "&lt;script&gt;alert" in text, url
    # a hostile query string is escaped too
    r = client.get("/buscar", params={"q": '"><script>alert(1)</script>', "tema": "<img src=x onerror=1>"})
    assert r.status_code == 200 and "<script>alert(1)" not in r.text and "<img src=x" not in r.text
    r = client.get("/consulta", params={"sql": "select '<script>alert(2)</script>' as x"})
    assert "<script>alert(2)" not in r.text and "&lt;script&gt;alert(2)" in r.text


def test_ci_numbers_are_never_rendered(client):
    pages = ["/resolucion/5", "/buscar?q=perengana&modo=keyword", "/buscar?q=cédula+identidad", "/entidad/3",
             "/buscar?tipo_acto=licencia", "/entidades?q=perengana",
             "/consulta?sql=select+tipo,valor_norm,nombre+from+entities+where+tipo='ci'",
             "/consulta?sql=select+texto+from+resoluciones+where+id=5",
             "/consulta?sql=select+contexto+from+resolucion_entities+where+resolucion_id=5"]
    for url in pages:
        text = client.get(url).text
        for leaked in (CI_DOTTED, "9876543", CI_TABLE):
            assert leaked not in text, (url, leaked)
    detail = client.get("/resolucion/5").text
    assert webapp.MASK in detail and "cédula detectados y ocultados" in detail
    assert "1.234.567" in detail                     # an amount is not a C.I.
    assert "/entidad/5" not in detail and "/entidad/6" not in detail
    # searching entities by the number finds nothing (only the typed value is echoed in the form)
    for number in ("9876543", CI_TABLE):
        found = client.get("/entidades", params={"q": number}).text
        assert "/entidad/" not in found and "Ninguna entidad contiene" in found
    # the C.I. entities have no page
    assert client.get("/entidad/5").status_code == 404
    assert CI_DOTTED not in client.get("/entidad/5").text


def test_mask_ci_patterns():
    m = webapp.mask_ci
    assert "1.234.567" not in m("la Sra. Fulana, CI Nº 1.234.567, solicita")
    assert "7654321" not in m("C.I. 7654321")
    assert "1.234.567" not in m("titular Sra. Fulana CI: 1.234.567-8; RESULTANDO")
    assert "4449508" not in m("| ECONOMIA | V 4449508 | FULANA | INVENTADA |")
    assert "7654321" not in m("| FULANA INVENTADA | 7654321 3 | ZUTANA FICTICIA | 7654322 4 |")
    assert "7654322" not in m("| FULANA INVENTADA | 7654321 3 | ZUTANA FICTICIA | 7654322 4 |")
    assert m("| 1 | ZZZ9999 | 13.3.A | Superar las velocidades | 5 |") == "| 1 | ZZZ9999 | 13.3.A | Superar las velocidades | 5 |"
    assert m("por la suma de $ 1.234.567 y UR 20") == "por la suma de $ 1.234.567 y UR 20"
    assert m("padrón 123456, expediente 2041-4450-98-000001") == "padrón 123456, expediente 2041-4450-98-000001"
    assert "7654321" not in webapp.mask_known("número 7.654.321 sin etiqueta", ["C.I. 7.654.321"])


def test_no_browsable_person_index(client):
    text = client.get("/entidades").text
    assert "Perengana" not in text and "Escribir un nombre" in text
    assert "Perengana" not in client.get("/temas").text
    assert "Perengana Inexistente" in client.get("/entidades?q=perengana").text      # explicit search works


def test_plate_lookup(client):
    text = client.get("/multas", params={"matricula": "zzz-9999"}).text
    assert f"<strong>2</strong> fila(s) para la matrícula <strong>{PLATE}</strong>" in text
    assert "13.3.A" in text and "15.4" in text and "306/41/1500" in text and "http://example.invalid/6" in text
    assert "no la de la infracción" in text and "2041-05-06" in text
    missing = client.get("/multas", params={"matricula": "AAA0000"}).text
    assert "no figura en los listados descargados" in missing
    assert "Perengana" not in text                   # plates are never joined to people


def test_search_count_labels(client):
    exact = client.get("/buscar?q=gasto&modo=keyword").text
    assert 'badge ok">exacto' in exact and "<strong>2</strong>" in exact and "aproximado" not in exact
    approx = client.get("/buscar?q=reiterar+gasto&modo=semantic").text
    assert 'badge warn">aproximado' in approx and 'badge ok">exacto' not in approx
    tipo = client.get("/buscar?tipo_acto=adjudicacion").text
    assert "<strong>1</strong>" in tipo and "304/41" in tipo and "302/41" not in tipo
    assert "No hay resoluciones que coincidan" in client.get("/buscar?q=xyzzyqwerty&modo=keyword").text


def test_detail_page(client):
    text = client.get("/resolucion/301/41").text
    for expected in ("excepcion_urbanistica", "modificacion_cualificada", "27", "990001",
                     "Edificadora Imaginaria SA", "http://example.invalid/1", "Cómo se calculó"):
        assert expected in text, expected
    assert client.get("/resolucion/9999").status_code == 404


def test_home_coverage_marks_partial_months(client):
    text = client.get("/").text
    rows = re.findall(r"(2041-\d\d)</a></td>.*?(completo|parcial)", text, re.S)
    assert dict(rows) == {"2041-03": "completo", "2041-04": "completo", "2041-05": "parcial"}


def test_gasto_names_organizations_only(client):
    text = client.get("/gasto-observado").text
    assert "TOCAF art. 33" in text and 'href="/entidad/2"' in text
    assert 'href="/entidad/9"' not in text           # a person-named firm is counted, not named as payee
    assert "nombre no mostrado" in text
    assert "1.500,5" in text                         # 1000.50 + 500


def test_observed_spending_counts_an_act_published_twice_once(client):
    c = sqlite3.connect(settings.DB_PATH)
    c.execute("update actos set duplicado_de = 1 where tipo_acto = 'reiteracion_gasto' and monto = 500")
    assert c.total_changes == 1
    c.commit()
    c.close()
    webapp._cache.clear()
    text = client.get("/gasto-observado").text
    assert "1.000,5" in text and "1.500,5" not in text


def test_adjudicaciones_and_excepciones(client):
    adj = client.get("/adjudicaciones").text
    assert "Servicios Fingidos SRL" in adj and "2.000.000" in adj and "RECURSOS FINANCIEROS" in adj
    exc = client.get("/excepciones?solo_altura=1").text
    assert "301/41" in exc and "990001" in exc and "supera" in exc


def test_sql_page_rejects_writes(client):
    for sql in ("delete from resoluciones", "update resoluciones set resumen = 'x'", "drop table actos",
                "insert into entities (tipo, valor_norm, nombre) values ('x', 'y', 'z')",
                "select 1; delete from resoluciones"):
        r = client.get("/consulta", params={"sql": sql})
        assert r.status_code == 200 and "Consulta rechazada" in r.text, sql
    assert "<strong>1</strong> fila(s)" in client.get("/consulta?sql=select+count(*)+from+resoluciones").text
    count = core.call_tool("sql_query", {"sql": "select count(*) from resoluciones"})["rows"][0][0]
    assert count == len(DOCS)


def test_api_tool_endpoints(client):
    names = [t["name"] for t in client.get("/api/tools").json()["tools"]]
    assert "sql_query" in names and "search_resoluciones" in names
    r = client.post("/api/tool/sql_query", json={"sql": "select count(*) from actos"})
    assert r.status_code == 200 and r.json()["rows"] == [[len(ACTOS)]]
    r = client.post("/api/tool/sql_query", json={"sql": "delete from actos"})
    assert r.status_code == 400 and r.json()["error"]["type"] == "not_allowed"
    assert client.post("/api/tool/no_such_tool", json={}).status_code == 404
    assert client.post("/api/tool/list_topics", json={}).json()["departamentos"]
    # a cross-site HTML form cannot send JSON: other content types are refused
    assert client.post("/api/tool/sql_query", data={"sql": "select 1"}).status_code == 415
    assert client.post("/api/tool/sql_query", content=b"{not json", headers={"content-type": "application/json"}).status_code == 400


def test_foreign_host_header_is_rejected(client):
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"host": "127.0.0.1:8787"}).status_code == 200


def test_non_loopback_host_warns():
    assert web_job.warning_for("127.0.0.1") is None and web_job.warning_for("localhost") is None
    assert "NO authentication" in web_job.warning_for("0.0.0.0")


def test_ask_is_off_by_default_and_masks_answers(client, monkeypatch):
    assert client.post("/api/ask", json={"question": "hola"}).status_code == 403
    assert "Desactivado" in client.get("/preguntar").text

    from pipeline.chat import engines

    class FakeEngine:
        def answer(self, question, history=None, on_tool=None):
            return engines.Answer(text=f"La Sra. Perengana, C.I. {CI_DOTTED}-2, pidió licencia.", engine="fake",
                                  seconds=0.1, model="none",
                                  tool_calls=[engines.ToolCall("sql_query", {"sql": "select 1"}, 0.01)])

    monkeypatch.setenv("RESO_WEB_ASK", "1")
    monkeypatch.setattr(engines, "get_engine", lambda *a, **k: FakeEngine())
    data = client.post("/api/ask", json={"question": "¿quién pidió licencia?"}).json()
    assert CI_DOTTED not in data["text"] and webapp.MASK in data["text"] and data["tool_calls"][0]["name"] == "sql_query"
    assert "ask-form" in client.get("/preguntar").text


def test_no_external_resources():
    """Offline and private: templates and static files reference no other origin."""
    web = Path(webapp.__file__).parent
    for path in [*web.glob("templates/*.html"), *web.glob("static/*")]:
        text = path.read_text(encoding="utf-8")
        for url in re.findall(r"""(?:src|href|url)\s*[=(]\s*["']?(https?:)?//[^"') >]+""", text):
            raise AssertionError(f"{path.name} references an external resource")
        assert "style=" not in text, f"{path.name}: inline styles are blocked by the CSP"
        assert "<script>" not in text, f"{path.name}: inline scripts are blocked by the CSP"
