"""Watches and digest. Every name, number, plate and document here is invented; no model, no network."""
import hashlib
import json

import httpx
import numpy as np
import pytest

from pipeline import alerts, cli, db
from pipeline.alerts import digest as digest_mod
from pipeline.alerts import watches
from pipeline.chat import telegram as tg
from pipeline.config import settings
from pipeline.jobs import embed as embed_job
from pipeline.search import query as q
from pipeline.tools import core
from pipeline.transforms import embedder as embedder_mod

TOKEN = "999999:TEST-TOKEN-not-real"
RUT = "219999990019"
EXPEDIENTE = "2041-1234-98-000077"


class FakeEmbedder:
    """Deterministic bag-of-words hashing into EMBEDDING_DIM dims."""

    def embed(self, texts, batch_size=64):
        out = np.zeros((len(texts), settings.EMBEDDING_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in q._WORD.findall(q.norm(text)):
                if len(word) < 4:
                    continue
                out[i, int(hashlib.md5(word.encode()).hexdigest(), 16) % settings.EMBEDDING_DIM] += 1.0
        return embedder_mod.normalize(out)


# id, numero, fecha, tema, resumen, first seen (fetched_at)
DOCS = [
    (1, "101/41", "2041-06-03", "REITERACION DE GASTOS",
     "Se reitera el gasto de la suma de $ 1.500.000 a favor de la empresa Servicios Fingidos SRL.", "2041-06-04 10:00:00"),
    (2, "102/41", "2041-06-05", "ADJUDICACIONES",
     f"ADJUDICACIÓN: SE ADJUDICA LA LICITACIÓN PÚBLICA Nº P000111 A LA EMPRESA SERVICIOS FINGIDOS SRL, RUT {RUT}.",
     "2041-06-06 10:00:00"),
    (3, "103/41", "2041-06-10", "PROYECTOS DE DECRETO",
     "REMITIR A LA JUNTA UN PROYECTO DE DECRETO PARA EXCEDER LA ALTURA REGLAMENTARIA EN EL PADRÓN 990001.",
     "2041-06-11 10:00:00"),
    (4, "55/41/5110", "2041-06-12", "LICENCIAS",
     "Se concede licencia a la funcionaria Sra. Perengana Inexistente, C.I. Nº 9.876.543-2.", "2041-06-13 10:00:00"),
    (5, "9/41/4700", "2041-06-15", "MULTAS CGM",
     "Aplicar a los propietarios de los vehículos cuya matrícula se detalla, a nombre de Fulano Inventado.",
     "2041-06-16 10:00:00"),
    (6, "104/41", "2041-06-20", "VARIOS",
     "Se aprueba un convenio para el huerto comunitario de las cooperativas de vivienda del barrio imaginario.",
     "2041-06-21 10:00:00"),
    # approved in May, stored in June: published late
    (7, "90/41", "2041-05-20", "REITERACION DE GASTO",
     "Se reitera el gasto dispuesto a favor de Servicios Fingidos SRL por el servicio de limpieza.",
     "2041-06-18 09:00:00"),
    # approved and stored in May: outside a June digest in every sense
    (8, "80/41", "2041-05-10", "REITERACION DE GASTO", "Se reitera el gasto de mayo.", "2041-05-11 09:00:00"),
    (9, "105/41", "2041-06-22", "VARIOS", "Se modifica la Resolución Nº 101/41.", "2041-06-23 10:00:00"),
]
# resolucion_id, tipo_acto, etapa, resultado, monto, moneda, beneficiario, rut, confianza
ACTOS = [
    (1, "reiteracion_gasto", "directa", "autoriza", 1500000.0, "UYU", "Servicios Fingidos SRL", RUT, "alta"),
    (2, "adjudicacion", "directa", "autoriza", 8000000.0, "UYU", "SERVICIOS FINGIDOS SRL", RUT, "alta"),
    (3, "excepcion_urbanistica", "proyecto_decreto", "remite_junta", None, None, None, None, "alta"),
    (4, "licencia", "delegada", "autoriza", None, None, "Perengana Inexistente", None, "alta"),
    (5, "multas_transito_lote", "delegada", "sanciona", None, None, None, None, "alta"),
    (6, "convenio", "directa", "autoriza", None, None, None, None, "media"),
    (7, "reiteracion_gasto", "directa", "autoriza", None, None, "Servicios Fingidos SRL", RUT, "alta"),
    (8, "reiteracion_gasto", "directa", "autoriza", None, None, None, None, "alta"),
    (9, "otros", "directa", "modifica", None, None, None, None, "baja"),
]


@pytest.fixture
def conn(tmp_path, monkeypatch):
    fake = FakeEmbedder()
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: fake)
    core._schema_cache.clear()
    c = db.connect()
    for rid, numero, fecha, tema, resumen, seen in DOCS:
        unid = f"{rid:032x}"
        c.execute("insert into raw_documents (unid, source_url, discovered_at, fetched_at) values (?, ?, ?, ?)",
                  (unid, f"http://example.invalid/{rid}", seen, seen))
        c.execute(
            "insert into resoluciones (id, unid, numero, expediente, departamento, tema, fecha, resumen, texto, source_url) "
            "values (?, ?, ?, ?, 'SECRETARIA GENERAL', ?, ?, ?, ?, ?)",
            (rid, unid, numero, EXPEDIENTE if rid == 3 else f"2041-0000-98-{rid:06d}", tema, fecha, resumen,
             "VISTO: " + resumen + "\nRESUELVE: lo que se indica.-", f"http://example.invalid/{rid}"),
        )
    c.executemany(
        "insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)",
        [
            (1, "organizacion", "SERVICIOS FINGIDOS SRL", "Servicios Fingidos SRL"),
            (2, "organizacion", "SERVICIOS FINGIDOS", "Servicios Fingidos"),
            (3, "rut", RUT, f"RUT {RUT}"),
            (4, "padron", "990001", "990001"),
            (5, "persona", "PERENGANA INEXISTENTE", "Perengana Inexistente"),
            (6, "persona", "DIRECTORA FICTICIA", "Directora Ficticia"),
            (7, "ci", "98765432", "9.876.543-2"),
            (8, "organizacion", "OTRA EMPRESA IRREAL SA", "Otra Empresa Irreal SA"),
        ],
    )
    c.execute("insert into entity_aliases (entity_id, canonical_id, method) values (2, 1, 'sufijo')")
    c.executemany(
        "insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) values (?, ?, ?, 'x', 'test')",
        [(1, 1, "proveedor"), (2, 3, "proveedor"), (3, 4, "cita"), (4, 5, "funcionario"), (4, 7, ""),
         (4, 6, "firmante"), (7, 2, "proveedor")],
    )
    c.executemany(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, monto, moneda, beneficiario_nombre, "
        "beneficiario_rut, caso_clave, confianza, reglas, extractor) values (?, 'INTENDENTE', ?, ?, ?, ?, ?, ?, ?, ?, ?, 't', 't')",
        [(rid, tipo, etapa, res, monto, moneda, nombre, rut, f"RES:{rid}", conf)
         for rid, tipo, etapa, res, monto, moneda, nombre, rut, conf in ACTOS],
    )
    c.execute("update actos set beneficiario_entity_id = 1 where resolucion_id = 2")
    c.execute("insert into acto_urbanismo (resolucion_id, tipo_modificacion, altura_reglamentaria_m, altura_propuesta_m, "
              "supera_altura, padrones) values (3, 'modificacion_cualificada', 9, 31.5, 1, '990001, 990002')")
    c.executemany(
        "insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, categoria, monto_ur, raw_line) "
        "values (5, ?, ?, ?, ?, ?, 'x')",
        [(1, "ZZZ9999", "zzz 9999", "exceso_velocidad", 5.0), (2, "ZZZ9999", "zzz 9999", "luz_roja", 6.0),
         (3, "YYY1111", "yyy 1111", "estacionamiento", 2.0)],
    )
    c.commit()
    db.refresh_derived(c)
    embed_job.run(c, embedder=fake)
    yield c
    c.close()


JUNE = ("2041-06-01", "2041-06-30")


def by_label(digest):
    return {w["kind"]: w for w in digest["watches"]}


# ------------------------------------------------------------------ privacy helpers

def test_masks_identity_numbers_and_names_after_a_title():
    assert alerts.has_ci("titular C.I. Nº 9.876.543-2") and alerts.has_ci("cédula 9876543-2")
    assert alerts.has_ci("el 9.876.543-2 figura") and not alerts.has_ci("por $ 9.876.543,20 y UI 94.426.308")
    assert not alerts.has_ci("RUT 219999990019, expediente 2041-1234-98-000077, Res. 101/41")
    masked = alerts.mask_personal("SE CONTRATA A LA CIUDADANA SRA. PERENGANA DE LOS INEXISTENTES, C.I. 9.876.543-2, COMO DOCENTE")
    assert "PERENGANA" not in masked and "9.876" not in masked and "COMO DOCENTE" in masked
    assert alerts.mask_personal("al funcionario Sr. Fulano Inventado, del Servicio X") == \
        "al funcionario Sr. [nombre omitido], del Servicio X"
    once = alerts.mask_personal("AL FUNCIONARIO SR. FULANO INVENTADO, EQUIVALENTE A LA DIFERENCIA")
    assert once == "AL FUNCIONARIO SR. [nombre omitido], EQUIVALENTE A LA DIFERENCIA" and alerts.mask_personal(once) == once
    street = "al Sr. Fulano Inventado, sito en la calle Dr. Zutano Imaginario Nº 1197"
    assert alerts.mask_personal(street) == "al Sr. [nombre omitido], sito en la calle Dr. Zutano Imaginario Nº 1197"
    # no title, no name: companies, offices and plain words stay
    for text in ("A LA EMPRESA SERVICIOS FINGIDOS SRL, RUT 219999990019", "Se traslada al funcionario del Servicio de Compras",
                 "A LOS FUNCIONARIOS QUE SE INDICAN", "Se sanciona a un funcionario que se desempeña en la Unidad"):
        assert alerts.mask_personal(text) == text


# ------------------------------------------------------------------ watches

def test_add_normalizes_each_kind_and_resolves_aliases(conn):
    entity = watches.add(conn, "entity", "servicios fingidos")
    assert entity["value"] == "1" and "Servicios Fingidos SRL" in entity["label"]      # the alias resolves to its canonical
    assert watches.add(conn, "entity", "2")["id"] == entity["id"]                       # same watch, not a second one
    assert watches.add(conn, "rut", "21.999999.0019")["value"] == RUT
    assert watches.add(conn, "padron", "990.001/101")["value"] == "990001"
    assert watches.add(conn, "expediente", EXPEDIENTE)["value"] == EXPEDIENTE
    assert watches.add(conn, "matricula", "zzz 9999")["value"] == "ZZZ9999"
    assert watches.add(conn, "tema", "reiteración de gastos")["value"] == "REITERACION DE GASTO"
    assert watches.add(conn, "tipo_acto", "Adjudicacion")["value"] == "adjudicacion"
    assert watches.add(conn, "text", '"huerto comunitario" OR licitaci*', label="huertos")["label"] == "huertos"
    semantic = watches.add(conn, "semantic", "cooperativas de vivienda", min_similarity=0.5)
    assert semantic["min_similarity"] == 0.5
    assert watches.add(conn, "semantic", "otra frase")["min_similarity"] == watches.DEFAULT_MIN_SIMILARITY
    assert len(watches.list_all(conn)) == 10
    assert watches.remove(conn, semantic["id"]) and not watches.remove(conn, semantic["id"])
    assert len(watches.list_all(conn)) == 9


@pytest.mark.parametrize("kind, value, message", [
    ("ci", "9.876.543-2", "desconocido"),
    ("entity", "Perengana Inexistente", "personas particulares"),      # a private person: an employee
    ("entity", "7", "cédulas"),                                         # an entity of tipo ci
    ("entity", "empresa que no existe", "ninguna entidad"),
    ("text", "C.I. 9.876.543-2", "cédulas"),
    ("semantic", "cédula 9876543-2", "cédulas"),
    ("text", 'frase "sin cerrar', "inválida"),
    ("rut", "12345", "12 dígitos"),
    ("expediente", "2041-77", "AAAA-NNNN-98-NNNNNN"),
    ("matricula", "12345", "letras y números"),
    ("tema", "tema que no existe", "ningún tema"),
    ("tipo_acto", "inventado", "desconocido"),
    ("semantic", "frase", "min_similarity"),
])
def test_add_refuses_private_or_invalid_watches(conn, kind, value, message):
    with pytest.raises(watches.WatchError, match=message):
        watches.add(conn, kind, value, min_similarity=0.1 if message == "min_similarity" else None)
    assert watches.list_all(conn) == []


def test_a_signing_official_can_be_followed_and_ambiguous_names_list_candidates(conn):
    assert "Directora Ficticia" in watches.add(conn, "entity", "Directora Ficticia")["label"]
    conn.execute("insert into entities (id, tipo, valor_norm, nombre) values (20, 'organizacion', 'EMPRESA IRREAL DEL SUR', 'Empresa Irreal del Sur')")
    conn.commit()
    with pytest.raises(watches.WatchError, match=r"varias entidades.*8 = Otra Empresa Irreal SA"):
        watches.add(conn, "entity", "empresa irreal")


# ------------------------------------------------------------------ digest

def add_all(conn):
    watches.add(conn, "entity", "servicios fingidos")
    watches.add(conn, "rut", RUT)
    watches.add(conn, "padron", "990001")
    watches.add(conn, "expediente", EXPEDIENTE)
    watches.add(conn, "matricula", "ZZZ9999")
    watches.add(conn, "tema", "REITERACION DE GASTO")
    watches.add(conn, "tipo_acto", "excepcion_urbanistica")
    watches.add(conn, "text", '"huerto comunitario"')
    watches.add(conn, "semantic", "cooperativas de vivienda del barrio", min_similarity=0.5)


def numeros(watch):
    return sorted(hit["numero"] for hit in watch["hits"])


def test_digest_matches_every_kind_once_and_never_twice(conn):
    add_all(conn)
    digest = digest_mod.build(conn, *JUNE)
    assert (digest["new_by_fecha"], digest["new_late"]) == (7, 1)
    found = by_label(digest)
    assert numeros(found["entity"]) == ["101/41", "102/41", "90/41"]     # by name, by beneficiary of the award, by alias
    assert numeros(found["rut"]) == ["101/41", "102/41", "90/41"]        # rut entity + actos.beneficiario_rut
    assert numeros(found["padron"]) == ["103/41"] and numeros(found["expediente"]) == ["103/41"]
    assert numeros(found["tema"]) == ["101/41", "90/41"]                 # two spellings of the tema, one canonical
    assert numeros(found["tipo_acto"]) == ["103/41"] and numeros(found["text"]) == ["104/41"]
    assert numeros(found["semantic"]) == ["104/41"] and found["semantic"]["hits"][0]["detail"].startswith("similitud 0.")
    late = [hit for hit in found["tema"]["hits"] if hit["late"]]
    assert [hit["numero"] for hit in late] == ["90/41"]                  # approved in May, stored in June
    assert "80/41" not in json.dumps(digest)                             # May in every sense: not in a June digest

    # the plate reports its fines and nothing else: not the summary, which names somebody
    plate = found["matricula"]["hits"][0]
    assert plate["numero"] == "9/41/4700" and plate["detail"] is None
    assert plate["resumen"] == "2 multa(s) de tránsito a la matrícula ZZZ9999: exceso_velocidad x1, luz_roja x1; UR 11"
    assert "Fulano" not in json.dumps(found["matricula"], ensure_ascii=False)

    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 14
    again = digest_mod.build(conn, *JUNE)
    assert all(w["new"] == 0 and w["hits"] == [] for w in again["watches"])
    assert by_label(again)["entity"]["already_reported"] == 3
    replay = digest_mod.build(conn, *JUNE, replay=True, record=False)
    assert numeros(by_label(replay)["entity"]) == ["101/41", "102/41", "90/41"]
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 14


def test_digest_by_fecha_or_seen_dry_run_and_pending(conn):
    watches.add(conn, "tema", "REITERACION DE GASTO")
    only_fecha = digest_mod.build(conn, *JUNE, by="fecha", record=False)
    assert numeros(only_fecha["watches"][0]) == ["101/41"]
    only_seen = digest_mod.build(conn, *JUNE, by="seen", record=False)
    assert numeros(only_seen["watches"][0]) == ["90/41"]
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 0      # dry runs record nothing

    first = digest_mod.build(conn, *JUNE, max_per_watch=1)["watches"][0]
    assert (first["new"], first["pending"], numeros(first)) == (2, 1, ["101/41"])   # newest first
    second = digest_mod.build(conn, *JUNE, max_per_watch=1)["watches"][0]
    assert (second["new"], second["pending"], numeros(second)) == (1, 0, ["90/41"])  # the rest comes out next time
    assert digest_mod.build(conn, *JUNE)["watches"][0]["new"] == 0

    watches.add(conn, "padron", "990002")                                         # only in acto_urbanismo.padrones
    assert numeros(digest_mod.build(conn, *JUNE, watch_ids={2}, record=False)["watches"][0]) == ["103/41"]
    with pytest.raises(ValueError):
        digest_mod.build(conn, *JUNE, by="nunca")


def test_digest_general_section_and_formats(conn):
    add_all(conn)
    digest, text = digest_mod.run(conn, *JUNE, "md", record=False)
    general = digest["general"]
    assert dict(general["by_tipo"])["reiteracion_gasto"] == 1 and general["awards_count"] == 1
    assert general["awards"][0]["numero"] == "102/41" and general["awards"][0]["monto"] == 8000000.0
    assert (general["reiteraciones"]["count"], general["reiteraciones"]["total_uyu"]) == (1, 1500000.0)
    assert [u["numero"] for u in general["urbanismo"]] == ["103/41"]
    assert general["low_confidence"]["by_confianza"] == [("baja", 1), ("media", 1)]
    assert digest["late"] == {"count": 1, "by_month": [("2041-05", 1)]}

    assert text.startswith("# Resoluciones IMM: novedades del 2041-06-01 al 2041-06-30")
    assert "7 resoluciones por fecha de aprobación y 1 de fechas anteriores" in text
    assert "- [102/41](http://example.invalid/2) · 2041-06-05 · $ 8.000.000 · SERVICIOS FINGIDOS SRL · adjudicación" in text
    assert "supera la altura reglamentaria (9.0 m → 31.5 m)" in text
    assert "(fecha anterior, incorporada ahora)" in text and "Por mes de aprobación: 2041-05 1." in text
    # nothing personal leaves the database through a digest
    assert "9.876" not in text and "Perengana" not in text and "Fulano" not in text

    page = digest_mod.render(digest, "html")
    assert page.startswith("<!doctype html>") and '<a href="http://example.invalid/2">102/41</a>' in page
    assert "<h2>Seguimientos</h2>" in page and page.count("<ul>") == page.count("</ul>") and "9.876" not in page

    chat = digest_mod.render(digest, "telegram")
    assert "#" not in chat.replace("#1", "").replace("#2", "").replace("#3", "").replace("#4", "").replace("#5", "") \
        .replace("#6", "").replace("#7", "").replace("#8", "").replace("#9", "")
    assert chat.startswith("**Resoluciones IMM") and len(chat) <= digest_mod.TELEGRAM_MAX_CHARS
    assert all(len(tg.to_html(chunk)) <= tg.TELEGRAM_LIMIT for chunk in tg.split_message(chat))
    with pytest.raises(ValueError):
        digest_mod.render(digest, "pdf")


def test_digest_counts_an_act_published_twice_once(conn):
    add_all(conn)
    before = digest_mod.run(conn, *JUNE, "md", record=False)[0]["general"]
    award = conn.execute("select resolucion_id from actos where tipo_acto = 'adjudicacion'").fetchone()[0]
    conn.execute("update actos set duplicado_de = 1 where resolucion_id = ?", (award,))
    after = digest_mod.run(conn, *JUNE, "md", record=False)[0]["general"]
    assert (before["awards_count"], after["awards_count"]) == (1, 0) and "adjudicacion" not in dict(after["by_tipo"])


def test_digest_says_so_when_the_period_is_empty_and_period_arithmetic(conn):
    _digest, text = digest_mod.run(conn, "2042-01-01", "2042-01-07", "md", record=False)
    assert "Sin resoluciones aprobadas en el período: puede ser que todavía no se hayan publicado" in text
    assert "No hay seguimientos activos" in text
    import datetime as dt

    today = dt.date(2041, 7, 1)
    assert digest_mod.period(today=today) == ("2041-06-24", "2041-07-01")
    assert digest_mod.period(days=30, today=today) == ("2041-06-01", "2041-07-01")
    assert digest_mod.period("2041-06-01", until="2041-06-30", today=today) == JUNE
    with pytest.raises(ValueError):
        digest_mod.period("2041-07-02", today=today)


# ------------------------------------------------------------------ CLI and Telegram

def test_cli_watch_and_digest(conn, capsys, tmp_path):
    assert cli.main(["watch", "add", "rut", RUT, "--label", "Proveedor ficticio"]) == 0
    assert cli.main(["watch", "add", "semantic", "cooperativas", "de", "vivienda", "--min-similarity", "0.5"]) == 0
    assert cli.main(["watch", "add", "entity", "Perengana Inexistente"]) == 2
    captured = capsys.readouterr()
    assert "ok: #1 [rut] Proveedor ficticio" in captured.out and "personas particulares" in captured.err
    assert cli.main(["watch", "list"]) == 0 and "#2 [semantic]" in capsys.readouterr().out

    out = tmp_path / "d.html"
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--format", "html", "--dry-run", "-o", str(out)]) == 0
    assert "Proveedor ficticio" in out.read_text(encoding="utf-8")
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 0
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1]]) == 0
    assert "#1 Proveedor ficticio: 3 nueva(s)" in capsys.readouterr().out
    assert conn.execute("select count(*) from watch_hits where watch_id = 1").fetchone()[0] == 3
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--watch", "1"]) == 0
    assert "#1 Proveedor ficticio: 0 nueva(s), 3 ya informada(s)" in capsys.readouterr().out
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--replay", "--watch", "1"]) == 0
    assert "#1 Proveedor ficticio: 3 en el período" in capsys.readouterr().out
    assert cli.main(["digest", "--since", "2041-07-01", "--until", "2041-06-01"]) == 2
    assert cli.main(["watch", "remove", "1", "77"]) == 1
    captured = capsys.readouterr()
    assert "removed: #1" in captured.out and "no such watch: #77" in captured.err
    assert conn.execute("select count(*) from watch_hits where watch_id = 1").fetchone()[0] == 0
    job = conn.execute("select metrics from pipeline_runs where job_name = 'digest' order by id desc").fetchone()
    assert json.loads(job[0])["sent"] == 0


def test_digest_send_posts_to_the_allowed_chats_and_records_only_when_sent(conn, monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)                       # no .env here
    watches.add(conn, "rut", RUT)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.setenv("RESO_TELEGRAM_ALLOWED", "42, -500")
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--send"]) == 2
    assert "needs TELEGRAM_BOT_TOKEN" in capsys.readouterr().err
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 0

    calls, fail = [], {"on": True}

    def handle(request):
        assert request.url.host == "api.telegram.org" and request.url.path == f"/bot{TOKEN}/sendMessage"
        body = json.loads(request.content)
        calls.append(body)
        if fail["on"]:
            return httpx.Response(403, json={"ok": False, "error_code": 403, "description": "bot was blocked by the user"})
        return httpx.Response(200, json={"ok": True, "result": True})

    client = httpx.Client(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(tg.httpx, "Client", lambda **kwargs: client)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--send", "--format", "md"]) == 2
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--send"]) == 1          # Telegram refused
    err = capsys.readouterr().err
    assert "not sent" in err and "nothing recorded" in err and TOKEN not in err
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 0

    fail["on"] = False
    calls.clear()
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--send"]) == 0
    assert sorted({call["chat_id"] for call in calls}) == [-500, 42]
    assert all(call["parse_mode"] == "HTML" and len(call["text"]) <= tg.TELEGRAM_LIMIT for call in calls)
    assert '<a href="http://example.invalid/2">102/41</a>' in calls[0]["text"] and "<b>Seguimientos</b>" in calls[0]["text"]
    assert "sent to 2 chat(s)" in capsys.readouterr().err
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 3
    calls.clear()
    assert cli.main(["digest", "--since", JUNE[0], "--until", JUNE[1], "--send"]) == 0          # nothing twice
    assert "0 nueva(s), 3 ya informada(s)" in calls[0]["text"]


def test_telegram_default_watch_and_digest_commands(conn, monkeypatch):
    assert "No hay seguimientos." in tg.default_watch([]) and "/watch add TIPO VALOR" in tg.default_watch(["help"])
    assert tg.default_watch(["add", "rut", RUT]) == f"Listo: #1 [rut] RUT {RUT}"
    assert tg.default_watch(["add", "matricula", "zzz", "9999"]) == "Listo: #2 [matricula] matrícula ZZZ9999 (solo multas de tránsito)"
    assert "personas particulares" in tg.default_watch(["add", "entity", "Perengana", "Inexistente"])
    assert "cédulas" in tg.default_watch(["add", "text", "C.I.", "9.876.543-2"])
    assert tg.default_watch(["add", "rut"]) == tg.WATCH_USAGE and tg.default_watch(["remove", "x"]) == tg.WATCH_USAGE
    listing = tg.default_watch(["list"])
    assert "- #1 [rut]" in listing and "- #2 [matricula]" in listing
    assert tg.default_watch(["remove", "#2"]) == "Listo, quité el seguimiento #2."
    assert tg.default_watch(["remove", "2"]) == "No hay un seguimiento #2."

    monkeypatch.setattr(digest_mod, "period", lambda days=None, **kw: JUNE)
    text = tg.default_digest(30)
    assert f"#1 RUT {RUT}: 3 en el período" in text and "[102/41](http://example.invalid/2)" in text
    assert conn.execute("select count(*) from watch_hits").fetchone()[0] == 0      # /digest never marks anything
