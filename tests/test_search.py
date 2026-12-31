"""Search tests. All names, numbers and documents are invented; no model, no network."""
import argparse
import hashlib
import json

import numpy as np
import pytest

from pipeline import db
from pipeline.config import settings
from pipeline.jobs import embed as embed_job
from pipeline.jobs import search as search_job
from pipeline.search import query as q
from pipeline.transforms import embedder as embedder_mod

# Words the fake model treats as the same concept, so "semantic" can differ from "keyword".
SYNONYMS = {
    "MULTA": "SANCION", "MULTAS": "SANCION", "SANCIONES": "SANCION", "INFRACCION": "SANCION",
    "TAXIS": "TAXI", "TAXIMETRO": "TAXI", "TAXIMETROS": "TAXI",
    "TRIBUTOS": "TRIBUTO", "IMPUESTOS": "TRIBUTO", "PATENTE": "TRIBUTO",
}


class FakeEmbedder:
    """Deterministic bag-of-words hashing into EMBEDDING_DIM dims."""

    def __init__(self):
        self.calls = 0

    def embed(self, texts, batch_size=64):
        self.calls += 1
        out = np.zeros((len(texts), settings.EMBEDDING_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in q._WORD.findall(q.norm(text)):
                word = SYNONYMS.get(word, word)
                if len(word) < 4:
                    continue
                slot = int(hashlib.md5(word.encode()).hexdigest(), 16) % settings.EMBEDDING_DIM
                out[i, slot] += 1.0
        return embedder_mod.normalize(out)


DOCS = [
    # numero, departamento, tema, fecha, resumen, texto
    ("101/31", "MOVILIDAD", "PERMISOS DE TAXI", "2031-03-02",
     "Se transfiere el permiso de taxímetro matrícula STX 0001.",
     "VISTO: la gestión de Fulana Ejemplar para transferir el permiso del taxímetro STX 0001;\n"
     "RESUELVE:\n1º.- Autorizar la transferencia al amparo del Decreto 99.999.-"),
    ("102/31", "MOVILIDAD", "SANCIONES", "2031-03-05",
     "Se aplica una sanción a Transportes Inventados SA.",
     "VISTO: la infracción constatada a la empresa Transportes Inventados SA por circular sin habilitación;\n"
     "RESUELVE:\n1º.- Aplicar una sanción de 10 unidades reajustables.-"),
    ("103/31", "RECURSOS FINANCIEROS", "EXONERACIONES", "2031-04-10",
     "Se exonera del pago de patente al padrón 999001.",
     "VISTO: la solicitud de exoneración de la patente respecto del padrón 999001;\n"
     "RESUELVE:\n1º.- Declarar exonerado el inmueble por el ejercicio 2031.-"),
    ("104/31", "GESTIÓN HUMANA", "CONTRATACIONES", "2031-04-12",
     "Se contrata al ciudadano Mengano Ficticio.",
     "VISTO: el llamado a concurso abierto 9999-X1/31;\n"
     "RESUELVE:\n1º.- Contratar al ciudadano Mengano Ficticio como docente de ajedrez.-"),
    ("105/31", "GESTIÓN HUMANA", "LICENCIAS", "2031-05-01",
     "Se autoriza licencia a la funcionaria Fulana Ejemplar.",
     "VISTO: la solicitud de licencia de la funcionaria Fulana Ejemplar;\n"
     "RESUELVE:\n1º.- Autorizar la licencia según el Decreto 99.999.-"),
    ("106/31", "MOVILIDAD", "PERMISOS DE TAXI", "2031-06-20",
     "Se deja sin efecto la transferencia del permiso STX 0001.",
     "VISTO: la Resolución Nº 101/31 que transfirió el permiso del taxímetro STX 0001 "
     "y lo informado por Transportes Inventados SA;\n"
     "RESUELVE:\n1º.- Dejar sin efecto la transferencia, Decreto 99.999.-"),
]
N_FILLER = 90


@pytest.fixture
def fake():
    return FakeEmbedder()


@pytest.fixture
def conn(tmp_path, monkeypatch, fake):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: fake)
    c = db.connect()
    rows = list(DOCS)
    for i in range(N_FILLER):
        rows.append((f"{900 + i}/31", "SECRETARIA GENERAL", "VARIOS", "2031-01-15",
                     f"Se declara de interés la jornada ficticia {i}.",
                     f"VISTO: la nota sobre la jornada ficticia número {i} de bordado y jardinería;\n"
                     "RESUELVE:\n1º.- Declarar de interés la jornada.-"))
    for n, (numero, depto, tema, fecha, resumen, texto) in enumerate(rows, start=1):
        unid = f"{n:032x}"
        c.execute("insert into raw_documents (unid, source_url) values (?, ?)", (unid, f"http://example.invalid/{n}"))
        c.execute(
            "insert into resoluciones (id, unid, numero, expediente, departamento, tema, fecha, resumen, texto, source_url) "
            "values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (n, unid, numero, f"2031-0000-98-{n:06d}", depto, tema, fecha, resumen, texto, f"http://example.invalid/{n}"),
        )
    entities = [
        # id, tipo, valor_norm, nombre
        (1, "persona", "FULANA EJEMPLAR", "Fulana Ejemplar"),
        (2, "organizacion", "TRANSPORTES INVENTADOS SA", "Transportes Inventados SA"),
        (3, "matricula", "STX0001", "STX 0001"),
        (4, "resolucion", "101/31", "101/31"),
        (5, "norma", "DECRETO 99999", "Decreto 99.999"),
        (6, "monto", "UR 10", "10 unidades reajustables"),
        (7, "persona", "MENGANO FICTICIO", "Mengano Ficticio"),
        (8, "expediente", "2031-0000-98-000001", "2031-0000-98-000001"),
        (9, "persona", "ZUTANO DE LA PEÑA", "Zutano de la Peña"),
    ]
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)", entities)
    links = [
        # resolucion_id, entity_id, rol
        (1, 1, "titular"), (1, 3, "cita"), (1, 4, "propio"), (1, 5, "cita"), (1, 6, "cita"), (1, 8, "propio"),
        (2, 2, "sancionado"), (2, 6, "cita"),
        (4, 7, "contratado"),
        (5, 1, "funcionario"), (5, 5, "cita"), (5, 9, "firmante"),
        (6, 2, "cita"), (6, 3, "cita"), (6, 4, "cita"), (6, 5, "cita"), (6, 6, "cita"),
    ]
    c.executemany(
        "insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
        "values (?, ?, ?, 'contexto inventado', 'test')",
        links,
    )
    c.commit()
    db.refresh_derived(c)      # rows written by hand: fill the stored canonical columns
    embed_job.run(c, embedder=fake)
    yield c
    c.close()


def numeros(results):
    return [r.numero for r in results]


# ------------------------------------------------------------------ embed job

def test_embed_job_fills_chunks_and_vectors(conn, fake):
    n_chunks = conn.execute("select count(*) from chunks").fetchone()[0]
    assert n_chunks >= len(DOCS) + N_FILLER
    assert conn.execute("select count(*) from chunks_vec").fetchone()[0] == n_chunks
    assert conn.execute(
        "select count(*) from chunks c join chunks_vec v on v.rowid = c.id"
    ).fetchone()[0] == n_chunks
    assert conn.execute("select count(distinct embedding_model) from chunks").fetchone()[0] == 1
    run = conn.execute("select status, metrics from pipeline_runs where job_name = 'embed'").fetchone()
    metrics = json.loads(run["metrics"])
    assert run["status"] == "ok" and metrics["chunks"] == n_chunks
    assert metrics["resolutions"] == len(DOCS) + N_FILLER and "chunks_per_second" in metrics


def test_embed_job_is_resumable_and_idempotent(conn, fake):
    before = conn.execute("select count(*) from chunks").fetchone()[0]
    again = embed_job.run(conn, embedder=fake)
    assert again["resolutions"] == 0 and again["chunks"] == 0
    conn.execute("delete from chunks_vec where rowid in (select id from chunks where resolucion_id = 3)")
    conn.execute("delete from chunks where resolucion_id = 3")
    conn.commit()
    partial = embed_job.run(conn, embedder=fake, limit=1)
    assert partial["resolutions"] == 1
    assert conn.execute("select count(*) from chunks").fetchone()[0] == before


def test_embed_job_reembeds_on_model_change_without_orphans(conn, fake, monkeypatch):
    before = conn.execute("select count(*) from chunks").fetchone()[0]
    monkeypatch.setattr(settings, "EMBEDDING_MODEL", "fake/other-model")
    m = embed_job.run(conn, embedder=fake, limit=10)
    assert m["resolutions"] == 10
    m = embed_job.run(conn, embedder=fake)
    assert m["resolutions"] == len(DOCS) + N_FILLER - 10
    assert conn.execute("select count(*) from chunks").fetchone()[0] == before
    assert conn.execute("select count(*) from chunks_vec").fetchone()[0] == before
    assert conn.execute(
        "select count(*) from chunks where embedding_model not like 'fake/other-model%'"
    ).fetchone()[0] == 0


def test_embed_job_removes_vectors_of_deleted_resolutions(conn, fake):
    conn.execute("delete from resoluciones where id = 2")     # cascades to chunks, not to vec0
    conn.commit()
    m = embed_job.run(conn, embedder=fake, rebuild=True, limit=1)
    assert m["orphan_vectors_deleted"] >= 1
    assert conn.execute(
        "select count(*) from chunks_vec where rowid not in (select id from chunks)"
    ).fetchone()[0] == 0


# ------------------------------------------------------------------ search modes

def test_keyword_mode(conn):
    results = q.search(conn, "exoneración patente", mode="keyword")
    assert numeros(results)[0] == "103/31"
    r = results[0]
    assert r.matched == ["keyword"] and r.similarity is None
    assert r.departamento == "RECURSOS FINANCIEROS" and r.tema == "EXONERACIONES"
    assert r.fecha == "2031-04-10" and r.source_url and r.snippet and r.score > 0


def test_keyword_plural_and_accents(conn):
    assert "102/31" in numeros(q.search(conn, "sanciones", mode="keyword"))
    assert "101/31" in numeros(q.search(conn, "TAXIMETROS", mode="keyword"))


def test_semantic_mode_finds_what_keywords_miss(conn, fake):
    assert q.search(conn, "multas", mode="keyword") == []
    results = q.search(conn, "multas", mode="semantic", limit=3, embedder=fake)
    assert results[0].numero == "102/31"
    assert results[0].matched == ["semantic"] and 0 < results[0].similarity <= 1.0
    assert "sanción" in results[0].snippet.lower() or "infracción" in results[0].snippet.lower()


def test_hybrid_mode_fuses_both(conn):
    results = q.search(conn, "sanción a Transportes Inventados", limit=5)
    assert results[0].numero == "102/31"
    assert set(results[0].matched) == {"semantic", "keyword"}
    assert results[0].score > results[-1].score
    assert q.search(conn, "multas", limit=3)[0].numero == "102/31"      # semantic-only hit survives fusion
    assert len({r.id for r in results}) == len(results)


def test_limit_and_bad_mode(conn):
    assert len(q.search(conn, "jornada ficticia", limit=7)) == 7
    assert len(q.search(conn, "jornada ficticia", limit=7, mode="semantic")) == 7
    with pytest.raises(ValueError):
        q.search(conn, "x", mode="fuzzy")


@pytest.mark.parametrize("mode", q.MODES)
@pytest.mark.parametrize("text", [
    '925/26', '"permiso', 'taxi - permiso', 'Decreto 99.999 (art. 3)', 'AND OR NOT', 'NEAR(a b)',
    'resumen:taxi', 'taxi*', "d'Ejemplar", '2031-0000-98-000001', '^taxi', '', '   ', '"" -- //', 'a+b',
    '{x} [y] <z> col:1 ~ \\',
])
def test_unsafe_queries_do_not_raise(conn, mode, text):
    assert isinstance(q.search(conn, text, mode=mode), list)


def test_numbers_with_slashes_match_as_phrases(conn):
    assert q.fts_query("925/26") == '"925 26"'
    results = q.search(conn, "101/31", mode="keyword")
    assert set(numeros(results)) == {"101/31", "106/31"}       # its own numero and the one citing it
    assert numeros(q.search(conn, "2031-0000-98-000001", mode="keyword")) == []   # expediente is not in FTS
    assert q.fts_query('de la') == '"de" OR "la"' and q.fts_query(" - ") == ""


# ------------------------------------------------------------------ filters

@pytest.mark.parametrize("mode", q.MODES)
def test_departamento_and_tema_filters(conn, mode):
    results = q.search(conn, "permiso taxímetro transferencia", departamento="movilidad", mode=mode)
    assert results and all(r.departamento == "MOVILIDAD" for r in results)
    results = q.search(conn, "permiso taxímetro transferencia", tema="permisos de taxi", mode=mode)
    assert set(numeros(results)) == {"101/31", "106/31"}
    assert set(numeros(q.search(conn, "permiso", tema="taxi", mode=mode))) == {"101/31", "106/31"}
    assert q.search(conn, "permiso", departamento="NO EXISTE", mode=mode) == []
    by_accent = q.search(conn, "licencia contratar", departamento="gestion humana", mode=mode)
    assert by_accent and all(r.departamento == "GESTIÓN HUMANA" for r in by_accent)


@pytest.mark.parametrize("mode", q.MODES)
def test_date_filters(conn, mode):
    results = q.search(conn, "permiso taxímetro", date_from="2031-06-01", mode=mode)
    assert numeros(results) == ["106/31"]
    results = q.search(conn, "permiso taxímetro", date_to="2031-03-02", date_from="2031-03-01", mode=mode)
    assert numeros(results) == ["101/31"]


@pytest.mark.parametrize("mode", q.MODES)
def test_entity_filter(conn, mode):
    results = q.search(conn, "licencia permiso", entity="fulana ejemplar", mode=mode)
    assert set(numeros(results)) == {"101/31", "105/31"}
    assert set(numeros(q.search(conn, "licencia permiso", entity="EJEMPLAR, Fulana", mode=mode))) == {"101/31", "105/31"}
    assert numeros(q.search(conn, "licencia", entity="zutano de la pena", mode=mode)) == ["105/31"]
    assert numeros(q.search(conn, "licencia", entity=9, mode=mode)) == ["105/31"]
    assert q.search(conn, "licencia", entity="nadie con ese nombre", mode=mode) == []
    assert q.search(conn, "licencia", entity="100%_", mode=mode) == []


def test_combined_filters(conn):
    results = q.search(conn, "permiso", departamento="MOVILIDAD", entity="transportes inventados",
                       date_from="2031-06-01")
    assert numeros(results) == ["106/31"]


@pytest.mark.parametrize("scan_max", [0, 10**9])
def test_narrow_filter_beats_many_nearer_chunks(conn, monkeypatch, scan_max):
    """90 filler documents are far closer to the query than the only one passing the filter."""
    monkeypatch.setattr(q, "SCAN_MAX_CHUNKS", scan_max)     # 0 forces the growing-k KNN path
    query = "jornada ficticia de bordado y jardinería"
    unfiltered = q.search(conn, query, mode="semantic", limit=5)
    assert all(r.tema == "VARIOS" for r in unfiltered)
    narrow = q.search(conn, query, mode="semantic", limit=5, tema="EXONERACIONES")
    assert numeros(narrow) == ["103/31"]
    narrow = q.search(conn, query, mode="semantic", limit=1, entity="mengano")
    assert numeros(narrow) == ["104/31"]
    assert numeros(q.search(conn, query, mode="hybrid", limit=5, tema="EXONERACIONES")) == ["103/31"]


def test_knn_cap_falls_back_to_exact_scan(conn, monkeypatch):
    monkeypatch.setattr(q, "SCAN_MAX_CHUNKS", 0)
    monkeypatch.setattr(q, "KNN_MAX_K", 8)
    query = "jornada ficticia de bordado y jardinería"
    assert numeros(q.search(conn, query, mode="semantic", limit=5, tema="EXONERACIONES")) == ["103/31"]
    assert len(q.search(conn, query, mode="semantic", limit=30)) == 30


def test_search_without_embeddings_degrades_to_keyword(conn):
    conn.execute("delete from chunks_vec")
    conn.execute("delete from chunks")
    conn.commit()
    assert q.search(conn, "exoneración", mode="semantic") == []
    assert numeros(q.search(conn, "exoneración", mode="hybrid")) == ["103/31"]


# ------------------------------------------------------------------ topics and entities

def test_topics(conn):
    rows = q.topics(conn)
    as_map = {(r["departamento"], r["tema"]): r["resoluciones"] for r in rows}
    assert as_map[("MOVILIDAD", "PERMISOS DE TAXI")] == 2
    assert as_map[("SECRETARIA GENERAL", "VARIOS")] == N_FILLER
    only = q.topics(conn, departamento="movilidad")
    assert {r["departamento"] for r in only} == {"MOVILIDAD"} and len(only) == 2
    assert only[0]["tema"] == "PERMISOS DE TAXI"


def test_find_entities(conn):
    found = q.find_entities(conn, "ejemplar")
    assert [(e["nombre"], e["resoluciones"]) for e in found] == [("Fulana Ejemplar", 2)]
    assert q.find_entities(conn, "peña")[0]["id"] == 9 and q.find_entities(conn, "PENA zutano")[0]["id"] == 9
    assert [e["tipo"] for e in q.find_entities(conn, "stx 0001")] == ["matricula"]
    assert q.find_entities(conn, "ficticio", tipo="organizacion") == []
    assert len(q.find_entities(conn, "a", limit=3)) == 3
    assert q.find_entities(conn, "%") == []


def test_entity_resolutions_newest_first(conn):
    rows = q.entity_resolutions(conn, 1)
    assert [r["numero"] for r in rows] == ["105/31", "101/31"]
    assert rows[0]["rol"] == "funcionario" and rows[1]["roles"] == ["titular"]
    assert rows[0]["contexto"] == "contexto inventado"


def test_related_entities(conn):
    related = q.related_entities(conn, 1)          # Fulana Ejemplar: resolutions 1 and 5
    ids = [e["id"] for e in related]
    assert ids[0] == 5 and related[0]["compartidas"] == 2      # Decreto 99.999 in both
    assert set(ids) == {5, 3, 9}                   # matricula, firmante; no monto, no 'propio' rows
    assert 6 not in ids and 4 not in ids and 8 not in ids
    assert [e["id"] for e in q.related_entities(conn, 3)][:2] == [5, 2] or \
        {e["id"] for e in q.related_entities(conn, 3)} == {1, 2, 4, 5}
    assert q.related_entities(conn, 7) == []


def test_related_resolutions_explain_why(conn):
    related = q.related_resolutions(conn, 1, limit=5)
    assert related[0]["numero"] == "106/31"
    why = related[0]["why"]
    shared = {e["nombre"]: e for e in why["shared_entities"]}
    assert {"STX 0001", "101/31", "Decreto 99.999"} <= set(shared)
    assert shared["101/31"]["vinculo"] == "citada por esa resolución"
    assert "10 unidades reajustables" not in shared            # amounts never count
    assert why["similarity"] is not None and why["similarity"] > 0.2
    assert shared["STX 0001"]["peso"] > shared["Decreto 99.999"]["peso"]      # rarer weighs more
    assert related[1]["numero"] == "105/31"                    # shares the person and the decree
    assert all(r["id"] != 1 for r in related)
    assert related[0]["score"] > related[1]["score"] > related[-1]["score"]
    # A resolution with no entities still gets neighbours, by similarity alone.
    alone = q.related_resolutions(conn, 10, limit=3)
    assert len(alone) == 3 and all(r["why"]["shared_entities"] == [] for r in alone)
    assert all(r["tema"] == "VARIOS" and r["why"]["similarity"] > 0.5 for r in alone)


def test_related_resolutions_cites_direction(conn):
    back = q.related_resolutions(conn, 6, limit=3)
    assert back[0]["numero"] == "101/31"
    links = {e["nombre"]: e["vinculo"] for e in back[0]["why"]["shared_entities"]}
    assert links["101/31"] == "cita a esa resolución"


# ------------------------------------------------------------------ CLI

def _run_cli(argv):
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    search_job.register(sub)
    embed_job.register(sub)
    args = parser.parse_args(argv)
    return args.func(args) or 0


def test_cli_search_json_and_text(conn, capsys):
    assert _run_cli(["search", "multas", "--depto", "movilidad", "--limit", "2", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data[0]["numero"] == "102/31" and {"score", "snippet", "source_url", "tema"} <= set(data[0])
    assert _run_cli(["search", "exoneración", "--mode", "keyword", "--from", "2031-04-01", "--to", "2031-04-30"]) == 0
    out = capsys.readouterr().out
    assert "103/31" in out and "RECURSOS FINANCIEROS / EXONERACIONES" in out
    assert _run_cli(["search", "zzzz", "--mode", "keyword"]) == 0
    assert "sin resultados" in capsys.readouterr().out


def test_cli_topics_entity_related_stats(conn, capsys):
    assert _run_cli(["topics", "--depto", "movilidad"]) == 0
    assert "PERMISOS DE TAXI" in capsys.readouterr().out

    assert _run_cli(["entity", "ejemplar"]) == 0                # one match: shows the detail
    out = capsys.readouterr().out
    assert "persona: Fulana Ejemplar" in out and "105/31" in out and "Decreto 99.999" in out

    assert _run_cli(["entity", "an", "--tipo", "persona"]) == 0  # several matches: just the list
    out = capsys.readouterr().out
    assert "Mengano Ficticio" in out and "--id" in out

    assert _run_cli(["entity", "--id", "2", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["entity"]["nombre"] == "Transportes Inventados SA"
    assert [r["numero"] for r in data["resoluciones"]] == ["106/31", "102/31"]
    assert _run_cli(["entity"]) == 2
    capsys.readouterr()

    assert _run_cli(["related", "101/31"]) == 0
    out = capsys.readouterr().out
    assert "106/31" in out and "matricula STX 0001" in out and "similitud" in out
    assert _run_cli(["related", "1", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["relacionadas"][0]["numero"] == "106/31"
    assert _run_cli(["related", "nope/00"]) == 1
    capsys.readouterr()

    assert _run_cli(["stats"]) == 0
    out = capsys.readouterr().out
    assert "resoluciones" in out and "2031-01-15 a 2031-06-20" in out and "embed" in out
    assert _run_cli(["stats", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["tables"]["resoluciones"] == len(DOCS) + N_FILLER

    assert _run_cli(["embed"]) == 0
    assert "embed: 0 resoluciones" in capsys.readouterr().out
