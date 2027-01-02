"""The query server against somebody who writes the SQL: one test or more per finding of the security review.

Every number, name and plate here is invented. `full` is a database as the pipeline leaves it, with C.I. numbers in
the places where the real one has them; `served` is the copy `reso publish` makes of it, which is all that the HTTP
server reads.
"""
import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from pipeline import db
from pipeline.alerts import ensure_schema
from pipeline.config import settings
from pipeline.jobs import embed as embed_job
from pipeline.jobs import publish
from pipeline.tools import TOOLS, call_tool, core, mcp_server, privacy, public, sandbox
from pipeline.transforms import embedder as embedder_mod

ROOT = Path(__file__).resolve().parents[1]
CI = "4111222"                   # 7 digits
CI_DV = CI + privacy.check_digit(CI)
DOTTED = "4.111.222"
CI6 = "611333"                   # an old one, 6 digits
UNLABELED = "3222111"            # only the entity index knows that this is a C.I.
TEXTS = [
    (1, "1/41", "Se contrata a la Sra. Fulana Inventada.",
     f"VISTO: la contratación de la Sra. Fulana Inventada, C.I. {DOTTED}-{CI_DV[-1]};\nRESUELVE:\n1º.- Contratar.-"),
    (2, "2/41", "Se designa a Mengana Ficticia.",
     f"VISTO: la designación de Mengana Ficticia, CI Nº {CI6};\nRESULTANDO: que {CI6} es su número;\nRESUELVE:\n1º.- Designar.-"),
    (3, "3/41", f"Licencia de Zutano Supuesto {UNLABELED}.",
     f"VISTO: la nómina\n| FULANA INVENTADA | {CI} |\nZutano Supuesto {UNLABELED}, licencia;\nRESUELVE:\n1º.- Conceder.-"),
    (4, "4/41", "Se adjudica una licitación de bancos de plaza.",
     "VISTO: la licitación;\nRESUELVE:\n1º.- Adjudicar por la suma de $ 1.234.567 (pesos uruguayos) el padrón 611999.-"),
]


class HashEmbedder:
    """A different vector for every text: enough to see which text a vector was computed from."""
    model_name = "fake"

    def embed(self, texts, batch_size=64):
        out = []
        for text in texts:
            rng = np.random.default_rng(abs(hash(text)) % 2**32)
            out.append(rng.normal(size=settings.EMBEDDING_DIM))
        return embedder_mod.normalize(np.array(out)) if out else np.zeros((0, settings.EMBEDDING_DIM), np.float32)


@pytest.fixture
def full(tmp_path, monkeypatch):
    path = tmp_path / "full.db"
    monkeypatch.setattr(settings, "DB_PATH", path)
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.delenv("RESO_SERVE_DB_PATH", raising=False)
    monkeypatch.delenv("RESO_CI_KEY", raising=False)
    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: HashEmbedder())
    core._schema_cache.clear()
    c = db.connect()
    ensure_schema(c)
    c.executescript((Path(db.__file__).parent / "sql" / "classify.sql").read_text())
    for n, numero, resumen, texto in TEXTS:
        c.execute("insert into raw_documents (unid, source_url, payload_path) values (?, ?, ?)",
                  (f"{n:032x}", f"http://example.invalid/{n}", f"/srv/private/{n}.html"))
        c.execute("insert into resoluciones (id, unid, numero, expediente, departamento, tema, fecha, resumen, texto, "
                  "source_url, payload_hash) values (?, ?, ?, ?, 'SECRETARIA GENERAL', 'VARIOS', '2041-05-01', ?, ?, ?, 'hash')",
                  (n, f"{n:032x}", numero, f"2041-4111-98-{n:06d}", resumen, texto, f"http://example.invalid/{n}"))
        c.execute("insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, "
                  "reglas, extractor) values (?, 'INTENDENTE', 'otros', 'directa', 'autoriza', ?, 'alta', '', 'test')",
                  (n, f"EXP:2041-4111-98-{n:06d}"))
    c.executemany("insert into entities (id, tipo, valor_norm, nombre) values (?, ?, ?, ?)", [
        (1, "persona", "FULANA INVENTADA", "Fulana Inventada"),
        (2, "ci", CI, f"C.I. {DOTTED}"),
        (3, "ci", CI6, f"C.I. {CI6}"),
        (4, "ci", UNLABELED, f"C.I. {UNLABELED}"),
        (5, "persona", "FULANA C INVENTADA", "Fulana C. Inventada"),
        (6, "padron", "611999", "611999"),
        (7, "persona", f"ZUTANO SUPUESTO {UNLABELED}", f"Zutano Supuesto {UNLABELED}"),
        (8, "persona", "ZUTANO SUPUESTO •••", "Zutano Supuesto •••"),      # what 7 becomes
        (9, "_meta", "X", "x"),
        (10, "persona", f"PERENGANA {CI6}", f"Perengana {CI6}"),
    ])
    c.executemany("insert into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
                  "values (?, ?, ?, ?, 'test')", [
                      (1, 1, "", f"Sra. Fulana Inventada, C.I. {DOTTED}"), (1, 2, "", f"C.I. {DOTTED}-{CI_DV[-1]}"),
                      (2, 3, "", f"que {CI6} es su"), (3, 1, "nomina", f"| {CI} |"), (3, 2, "nomina", f"| {CI} |"),
                      (3, 4, "", f"Supuesto {UNLABELED}, licencia"), (3, 7, "", ""), (4, 6, "cita", "padrón 611999"),
                      (4, 9, "_interno", "")])
    c.execute("insert into entity_aliases values (5, 1, 'ci', ?)", (f"C.I. {CI}",))
    c.execute("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, forma, articulo, "
              "descripcion, categoria, monto_ur, raw_line) values (4, 1, 'SZZ4111', 'SZZ 4111', 'x', '1', 'Exceso', 'exceso_velocidad', 5, '| 1 | SZZ4111 |')")
    c.execute("insert into watches (kind, value, label) values ('text', 'algo', 'privado')")
    c.commit()
    db.refresh_derived(c)
    embed_job.run(c, embedder=HashEmbedder())
    c.close()
    return path


@pytest.fixture
def served(full):
    target = public.serve_db_path()
    publish.build(full, target, publish.load_key(), processes=1)
    return target


@pytest.fixture
def http(served):
    return mcp_server.HttpConfig(str(served), 60_000)


def remote(http, name, arguments):
    """A call as the HTTP server answers it."""
    return json.loads(mcp_server.render_result(name, arguments, http)[0])


def sql(http, statement, **extra):
    return remote(http, "sql_query", {"sql": statement, **extra})


def refused(result, type_="not_allowed"):
    assert result.get("error", {}).get("type") == type_, result
    return result["error"]


def long_text(ch: str, size: int) -> str:
    """An SQL expression whose value is `ch` many times over."""
    return (f"(with recursive g(x) as (select '{ch}' union all select x || x from g where length(x) < {size}) "
            f"select substr(x, 1, {size}) from g where length(x) >= {size})")


def digits_of(value) -> str:
    return re.sub(r"\D", "", json.dumps(value, ensure_ascii=False))


# ------------------------------------------------------------------ 1. C.I. numbers

# Each one returns the number, or answers yes or no about it, and no mask of the result can notice.
EXTRACTIONS = [
    "select cast(valor_norm as integer) + 1 from entities where tipo = 'ci'",
    "select hex(valor_norm) from entities where tipo = 'ci'",
    "select substr(valor_norm, 1, 4) || ' - ' || substr(valor_norm, 5) from entities where tipo = 'ci'",
    "select replace(valor_norm, '1', 'one') from entities where tipo = 'ci'",
    "select hex(contexto) from resolucion_entities",
    "select hex(evidence) from entity_aliases",
    "select hex(texto) from resoluciones",
    "select hex(resumen) from resoluciones",
    "select hex(texto) from chunks",
    "select hex(snippet(resoluciones_fts, 3, '', '', '', 60)) from resoluciones_fts where resoluciones_fts match 'visto'",
    "select hex(nombre || valor_norm || nombre_norm) from entities where tipo = 'persona'",
]
PROBES = [
    f"select count(*) from entities where tipo = 'ci' and valor_norm like '{CI[:4]}%'",
    f"select count(*) from entities where valor_norm = '{CI}'",
    "select count(*) from entities where tipo = 'ci' and cast(valor_norm as integer) between 1 and 99999999",
    "select count(*) from entities where tipo = 'ci' and valor_norm glob '*[0-9]*'",
    f"select count(*) from resoluciones where texto like '%{DOTTED}%' or texto like '%{CI}%' or texto like '%{CI6}%'",
    f"select count(*) from resoluciones where instr(resumen, '{UNLABELED}')",
    f"select count(*) from resoluciones_fts where resoluciones_fts match '\"{DOTTED}\" OR {CI} OR {CI6} OR {UNLABELED}'",
    f"select count(*) from resoluciones_fts where resoluciones_fts match '{CI[:3]}*'",
    f"select count(*) from entities_fts where entities_fts match '{CI[:3]} OR {UNLABELED[:4]}'",
    f"select count(*) from resolucion_entities where contexto like '%{CI[-3:]}%'",
    "select count(*) from entity_aliases where evidence glob '*[0-9]*'",
]


def test_finding_1_masking_the_result_did_not_protect(full):
    """Why the copy exists: over the full database the same calls give the number, masks on."""
    known = privacy.known_ci_digits()
    leaks = 0
    for statement in EXTRACTIONS:
        out = json.dumps(privacy.mask_result(call_tool("sql_query", {"sql": statement}), known))
        leaks += any(x in out for x in (CI.encode().hex().upper(), DOTTED.encode().hex().upper(), str(int(CI) + 1),
                                        f"{CI[:4]} - {CI[4:]}", CI.replace("1", "one"), UNLABELED.encode().hex().upper()))
    assert leaks == len(EXTRACTIONS)
    assert all(call_tool("sql_query", {"sql": statement})["rows"][0][0] > 0 for statement in PROBES)


def test_finding_1_no_sql_gives_a_ci_over_http(http):
    numbers = (CI, CI6, UNLABELED)
    for statement in EXTRACTIONS:
        result = sql(http, statement)
        assert result["rows"], statement
        for cell in (cell for row in result["rows"] for cell in row):
            text = bytes.fromhex(cell).decode() if isinstance(cell, str) and re.fullmatch(r"(?:[0-9A-F]{2})+", cell) else str(cell)
            assert not any(number in digits_of(text) for number in numbers), (statement, text)
    for statement in PROBES:
        assert sql(http, statement)["rows"] == [[0]], statement


def test_finding_1_the_file_does_not_contain_the_numbers(served):
    """Not in a table, an index, a shadow table or a free page."""
    data = served.read_bytes()
    for number in (CI, DOTTED, CI6, UNLABELED):
        assert number.encode() not in data, number
    c = sqlite3.connect(served)
    c.enable_load_extension(True)
    __import__("sqlite_vec").load(c)
    assert c.execute("pragma integrity_check").fetchone()[0] == "ok"
    terms = c.execute("select 1 from resoluciones_fts where resoluciones_fts match '\"4 111 222\"'").fetchall()
    c.close()
    assert terms == []


def test_finding_1_other_tools_are_not_an_oracle(http):
    for text in (CI, DOTTED, UNLABELED):
        assert remote(http, "find_entities", {"text": text})["entities"] == []
        assert remote(http, "count_resoluciones", {"query": f'"{text}"'})["total"] == 0
        assert remote(http, "count_resoluciones", {"query": f'"{text}"', "match": "raw"})["total"] == 0
        assert remote(http, "count_resoluciones", {"entity": text})["total"] == 0
    shown = remote(http, "get_resolucion", {"numero_or_id": "1/41"})
    assert shown["entities"]["ci"][0]["nombre"] == "C.I. •••" and CI not in digits_of(shown["texto"])


def test_copy_keeps_joins_counts_and_everything_else(full, served, http):
    joined = ("select count(*), count(distinct re.entity_id) from resolucion_entities re join entities e "
              "on e.id = re.entity_id where e.tipo = 'ci'")
    assert sql(http, joined)["rows"] == call_tool("sql_query", {"sql": joined})["rows"] == [[4, 3]]
    assert sql(http, "select entity_id, canonical_id, evidence from entity_aliases")["rows"] == [[5, 1, "C.I. •••"]]
    tokens = [row[0] for row in sql(http, "select valor_norm from entities where tipo = 'ci'")["rows"]]
    assert len(set(tokens)) == 3 and all(re.fullmatch(r"CI:[A-P]{16}", token) for token in tokens)
    # a parcel number that looks like a short C.I., an amount and an expediente stay
    assert sql(http, "select valor_norm from entities where tipo = 'padron'")["rows"] == [["611999"]]
    assert "$ 1.234.567" in sql(http, "select texto from resoluciones where id = 4")["rows"][0][0]
    assert sql(http, "select expediente from resoluciones where id = 1")["rows"] == [["2041-4111-98-000001"]]
    assert sql(http, "select matricula from multas_transito")["rows"] == [["SZZ4111"]]
    # two entities that only differ in the number are still two
    assert sql(http, "select count(*) from entities where valor_norm like 'ZUTANO SUPUESTO%'")["rows"] == [[2]]
    again = publish.build(full, served, publish.load_key(), processes=2)
    assert again["vectors_computed"] == 0 and again["vectors_changed"] > 0          # cached
    assert tokens == [row[0] for row in sql(http, "select valor_norm from entities where tipo = 'ci'")["rows"]]
    assert publish.ci_token(b"k" * 32, CI) != publish.ci_token(b"q" * 32, CI)


def test_vectors_of_masked_passages_are_recomputed(full, served):
    """The vector of 'C.I. 4.111.222 ...' can be compared with vectors of candidate numbers."""
    def vectors(path):
        conn = core.connect_ro(path)
        try:
            return {row[0]: (row[1], row[2]) for row in conn.execute(
                "select c.id, c.texto, v.embedding from chunks c join chunks_vec v on v.rowid = c.id")}
        finally:
            conn.close()

    before, after = vectors(full), vectors(served)
    assert before.keys() == after.keys()
    changed = [k for k in before if before[k][0] != after[k][0]]
    assert changed and all(before[k][1] != after[k][1] for k in changed)
    assert all(before[k][1] == after[k][1] for k in before if k not in changed)


@pytest.mark.parametrize("text", [
    "C.I. 1.234.567-8", "CI Nº 1234567", "C.I.: 1.234.567", "C.I:1.234.567", "C.Id. 1234567-2", "c:i: 1.234.567",
    "cédula de identidad Nros. 1.234.567-8 y 2.345.678-9", "CI Nos. 1.234.567, 2.345.678 y 234.567",
    "cédula de identidad uruguaya Nº 1.234.567", "C.I. 1:234.567-8", "C.I. 1,234,567", "DNI 12.345.678",
    "documento de identidad 1234567", "Fulana 1.234.567-8", f"Fulana 1 234 567-{privacy.check_digit('1234567')}",
    f"Fulana {CI}-{privacy.check_digit(CI)}", f"Fulana 234.567-{privacy.check_digit('234567')}",
    "1234567 3 INVENTADA FULANA 1/2/2041 2345678 4 FICTICIA MENGANA 3/4/2041", "| FULANA | 1234567 |", "| 1234567 3 | FULANA",
    f"{CI} {privacy.check_digit(CI)} | INVENTADA FULANA", f"{CI} {privacy.check_digit(CI)} Inventada Fulana",
    f"C.I. Cargo Nombre Vínculo {CI} {privacy.check_digit(CI)} INVENTADA FULANA", "C.I. 98.765-4",
    f"C.I. Cargo Nombre {CI} {(int(privacy.check_digit(CI)) + 1) % 10} INVENTADA FULANA", "C.I. 98765",
    "cédula de identidad civil Nº 4.111.222",
])
def test_finding_1_pattern_gaps(text):
    assert not re.search(r"\d{3}", privacy.mask_ci(text).replace("2041", "")), privacy.mask_ci(text)


@pytest.mark.parametrize("text", [
    "la suma de $ 1.234.567 más IVA", "expediente 2041-5110-98-000123", "Res. 4873/26/5110", "padrón 123456",
    "padrón Nº 1234567", "Licitación Pública Nº 123456/1", "RUT 219999990018", "art. 33 del Decreto 37.912", "U$S 12.345.678,90",
])
def test_masking_leaves_other_numbers(text):
    assert privacy.mask_ci(text) == text


def test_known_numbers_are_masked_in_every_spelling():
    known = frozenset({CI, CI6})
    for text in (f"x {CI}", f"x {CI_DV}", f"x {DOTTED}", f"x {DOTTED}-{CI_DV[-1]}", f"x {CI[0]}.{CI[1:]} y", f"x {CI[:4]}.{CI[4:]} y", f"x 4 111 222, y", f"(B{CI})",
                 f"9 {CI}", f"x 0{CI6}", f"x 0.611.333", f"({CI6} {privacy.check_digit(CI6)})",
                 f"{CI6} {privacy.check_digit(CI6)}.-", f"x {CI6}{privacy.check_digit(CI6)}", f"611.333-{privacy.check_digit(CI6)}"):
        assert privacy.MASK in privacy.mask_text(text, known) and "111" not in privacy.mask_text(text, known), text
    wrong = str((int(CI_DV[-1]) + 1) % 10)
    assert privacy.mask_text(f"x {CI} {wrong}.- Pase", known) == f"x ••• {wrong}.- Pase"       # the next clause
    assert privacy.mask_text("padrón 611333", known) == "padrón 611333"       # 6 digits alone: too many parcels
    assert privacy.mask_text(f"$ {DOTTED}", known) == f"$ {DOTTED}"


def test_result_masking_covers_numbers_and_sql_rows():
    known = frozenset({CI})
    out = privacy.mask_result({"columns": ["id", "tipo", "x"], "rows": [[7, "ci", "4111 222 9"], [8, "persona", "118170"]],
                               "n": int(CI), "f": float(CI_DV), "ok": True, "small": 12, "inf": float("inf")}, known)
    assert out["rows"] == [[7, "ci", privacy.MASK], [8, "persona", "118170"]]
    assert out["n"] == out["f"] == privacy.MASK and out["ok"] is True and out["small"] == 12
    assert privacy.mask_result({"entities": {"ci": [{"id": 3, "nombre": "C.I. 999.888"}]}})["entities"]["ci"][0]["nombre"] == "C.I. •••"


def test_result_masking_fails_closed(tmp_path, monkeypatch):
    """The set of known numbers used to become empty, for ten minutes, when it could not be read."""
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "nope.db")
    with pytest.raises(core.ToolError):
        privacy.known_ci_digits()
    monkeypatch.setitem(mcp_server.OPTIONS, "mask_ci", True)
    text, is_error = mcp_server.render_result("find_entities", {"text": "x"})
    assert is_error and json.loads(text)["error"]["type"] == "internal_error"


def test_the_http_server_never_opens_the_full_database(full, http, capsys):
    config = mcp_server.HttpConfig(str(full))
    for tool, arguments in (("sql_query", {"sql": "select 1"}), ("list_topics", {}), ("describe_schema", {})):
        error = refused(remote(config, tool, arguments), "no_database")
        assert str(full) not in json.dumps(error)
    assert "refused" in capsys.readouterr().err
    c = sqlite3.connect(http.db_path)
    c.execute("pragma user_version = 0")               # a copy made by other rules
    c.close()
    refused(sql(http, "select 1"), "no_database")
    missing = mcp_server.HttpConfig(str(full.parent / "missing.db"))
    assert "missing.db" not in json.dumps(refused(remote(missing, "list_topics", {}), "no_database"))


def test_publish_refuses_to_write_over_the_source_and_keeps_the_old_copy(full, served, monkeypatch):
    with pytest.raises(publish.PublishError):
        publish.build(full, full, b"k" * 32)
    before = served.read_bytes()
    monkeypatch.setattr(publish._Builder, "check", lambda self: (_ for _ in ()).throw(publish.PublishError("x")))
    with pytest.raises(publish.PublishError):
        publish.build(full, served, publish.load_key(), processes=1)
    assert served.read_bytes() == before and [p.name for p in served.parent.iterdir()] == [served.name]


def test_publish_key(full, monkeypatch):
    key = publish.load_key()
    path = settings.DATA_DIR / ".ci-key"
    assert key == publish.load_key() and len(key) == 64 and path.stat().st_mode & 0o777 == 0o600
    monkeypatch.setenv("RESO_CI_KEY", "short")
    with pytest.raises(publish.PublishError):
        publish.load_key()


# ------------------------------------------------------------------ 2. memory and size of a result

def test_finding_2_rows_are_not_collected_before_they_are_cut(http):
    """1,000 rows of 200 KB: 200 MB if they were fetched first."""
    import tracemalloc

    statement = (f"with t(v) as materialized (select {long_text('y', 200_000)}), c(x) as "
                 "(select 1 union all select x + 1 from c where x < 1000) select v || x from t, c")
    for access, rows in ((core.Access(), 1000), (core.Access(public=True, db_path=http.db_path, max_chars=3_000_000), 1000)):
        tracemalloc.start()
        with core.using(access):
            result = call_tool("sql_query", {"sql": statement, "max_rows": 2000})
        assert result.get("row_count") == rows and result["cells_truncated"], result
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert peak < 20_000_000


def test_a_result_just_over_the_cap_comes_back_partial(http):
    wide = "with recursive c(x) as (select 1 union all select x + 1 from c where x < {}) select x, printf('%500s', 'z') from c"
    small = sql(http, wide.format(50))
    assert small["row_count"] == 50 and small["truncated"] is False and "note" not in small
    over = sql(http, wide.format(190))                                        # about 100,000 characters
    assert over["truncated"] is True and 100 < over["row_count"] == len(over["rows"]) < 190
    assert "PARTIAL" in over["note"] and len(json.dumps(over, ensure_ascii=False)) <= 60_000
    far = refused(sql(http, wide.format(1900), max_rows=2000), "result_too_large")
    assert far["truncated"] is True and "max_rows" in far["hint"]


def test_finding_2_wide_rows_and_large_values(http):
    assert "too many columns" in refused(sql(http, "select " + ", ".join(["1"] * 201)), "sqlite_error")["message"]
    grow = "with recursive c(x) as (select 'x' union all select x || x from c) select max(length(x)) from c"
    assert "too big" in refused(sql(http, grow), "sqlite_error")["message"]


# ------------------------------------------------------------------ 3. time and concurrency

def test_finding_3_sqlite_limits(http):
    refused(sql(http, "select 1 where 'a' like '" + "%a" * 600 + "'"), "sqlite_error")
    refused(sql(http, "select " + "+".join(["1"] * 400)), "sqlite_error")
    refused(sql(http, " union all ".join(["select 1"] * 60)), "sqlite_error")
    refused(sql(http, "select '" + "a" * 60_000 + "'"), "sqlite_error")
    refused(sql(http, "select reso_norm(" + long_text("b", 450_000) + ")"), "sqlite_error")
    assert sql(http, "select reso_norm('Jardinería')")["rows"] == [["JARDINERIA"]]
    refused(remote(http, "count_resoluciones", {"query": "a " * 600}), "invalid_arguments")


def test_finding_3_every_tool_has_a_deadline(http, monkeypatch):
    monkeypatch.setattr(core, "PUBLIC_TIMEOUT_SECONDS", -1.0)
    monkeypatch.setattr(core, "_set_deadline", lambda conn, seconds: conn.set_progress_handler(lambda: int(seconds < 0), 1))
    refused(remote(http, "list_topics", {}), "timeout")
    refused(remote(http, "count_resoluciones", {"query": "visto"}), "timeout")


# A single call of trim() that runs for minutes: no progress handler is called meanwhile.
STUCK = f"select length(trim({long_text('z', 500_000)}, {long_text('y', 80_000)} || 'z'))"


@pytest.fixture
def pool(http, monkeypatch):
    monkeypatch.setattr(core, "SQL_TIMEOUT_SECONDS", 1.0)
    monkeypatch.setattr(sandbox, "GRACE_SECONDS", 1.0)
    pool = sandbox.Pool(http, 2)
    yield pool
    pool.close()


def test_finding_3_a_call_that_cannot_be_interrupted_is_killed(pool):
    assert json.loads(pool.run("sql_query", {"sql": "select 1"})[0])["rows"] == [[1]]
    started = time.monotonic()
    text, is_error = pool.run("sql_query", {"sql": STUCK})
    assert is_error and json.loads(text)["error"]["type"] == "timeout"
    assert time.monotonic() - started < 10
    assert json.loads(pool.run("sql_query", {"sql": "select 2"})[0])["rows"] == [[2]]       # another worker


def test_finding_3_a_worker_has_a_memory_limit(pool):
    hungry = ("with recursive c(x) as (select 1 union all select x + 1 from c where x < 100000) "
              f"select count(*) from (select x || v as t from c, (select {long_text('z', 500_000)} as v) order by t limit 90000)")
    text, is_error = pool.run("sql_query", {"sql": hungry})
    assert is_error and json.loads(text)["error"]["type"] in ("result_too_large", "timeout"), text
    assert json.loads(pool.run("sql_query", {"sql": "select 2"})[0])["rows"] == [[2]]


def test_finding_3_semantic_calls_run_in_the_workers(pool, monkeypatch):
    """The model stays in the server: a worker asks for the vector and does the search itself."""
    for mode in ("hybrid", "semantic"):
        found = json.loads(pool.run("search_resoluciones", {"query": "licitación de bancos", "mode": mode})[0])
        assert found["count"] > 0, found
    counted = json.loads(pool.run("count_resoluciones", {"query": "licitación", "mode": "semantic", "min_similarity": 0.0})[0])
    assert counted["count_kind"] == "approximate"

    class Broken:
        def embed(self, texts):
            raise RuntimeError("no model")

    monkeypatch.setattr(embedder_mod, "get_embedder", lambda: Broken())
    assert "error" in json.loads(pool.run("search_resoluciones", {"query": "bancos", "mode": "semantic"})[0])
    assert json.loads(pool.run("sql_query", {"sql": "select 1"})[0])["rows"] == [[1]]


def test_finding_3_concurrent_queries_are_bounded(pool, monkeypatch):
    monkeypatch.setattr(sandbox, "QUEUE_SECONDS", 0.3)
    pool.warm()
    answers = []
    threads = [threading.Thread(target=lambda: answers.append(json.loads(pool.run("sql_query", {"sql": STUCK})[0])))
               for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(a["error"]["type"] for a in answers) == ["busy"] * 3 + ["timeout"] * 2


# ------------------------------------------------------------------ 4. what the caller's SQL may name

@pytest.mark.parametrize("name", [
    "sqlite_master", "sqlite_schema", "main.sqlite_master", "sqlite_temp_master", "SQLITE_MASTER",
    "resoluciones_fts_data", "resoluciones_fts_idx", "resoluciones_fts_docsize", "resoluciones_fts_config",
    "entities_fts_data", "entities_fts_idx", "chunks_vec_chunks", "chunks_vec_rowids", "chunks_vec_vector_chunks00",
    "dbstat", "pragma_table_info('resoluciones')", "pragma_database_list", "pragma_function_list",
    "json_each('[1]')", "json_tree('[1]')", "vec_each('[1.0]')", "fts5vocab", "sqlite_dbpage", "sqlite_stmt", "bytecode",
])
def test_finding_4_tables_outside_the_allowlist_are_refused(http, name):
    for statement in (f"select * from {name}", f"select count(*) from {name}", f"with q as (select * from {name}) select 1 from q",
                      f"select 1 where exists (select 1 from {name})", f"explain select * from {name}",
                      f"explain query plan select * from {name}", f"/* x */ explain select count(*) from {name}",
                      f"select (select count(*) from {name})", f"select 1 union all select count(*) from {name}"):
        error = sql(http, statement).get("error")
        assert error and (error["type"] == "not_allowed" or "no such table" in error["message"]
                          or "no such module" in error["message"]), (statement, error)


def test_finding_4_private_tables_are_not_in_the_copy(http, served):
    for name in public.PRIVATE_TABLES:
        assert "no such table" in sql(http, f"select count(*) from {name}")["error"]["message"]
    schema = remote(http, "describe_schema", {})
    assert set(schema["tables"]) <= {*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL}
    assert sql(http, "select count(*) from entities where tipo like '\\_%' escape '\\'")["rows"] == [[0]]


def test_finding_4_the_allowlist_holds_even_if_the_file_has_more(served, http):
    c = sqlite3.connect(served)
    c.execute("create table secreto (x)")
    c.execute("insert into secreto values (1)")
    c.execute("create view otra as select x from secreto")
    c.execute("create view v_puente as select x from secreto")
    c.commit()
    c.close()
    for statement in ("select x from secreto", "select count(*) from secreto", "select * from otra", "select * from v_puente",
                      "select count(*) from otra", "with secreto(x) as (select 2) select 1 from main.secreto"):
        refused(sql(http, statement))
    hint = json.dumps(sql(http, "select nada from resoluciones, secreto"))
    assert "secreto has" not in hint and "secreto" not in json.dumps(remote(http, "describe_schema", {}))


def test_plates_and_parcels_are_copied_as_they_are(full):
    """Identifiers of a plate or a parcel, even with the digits of a C.I. of the same resolution."""
    with sqlite3.connect(full) as c:
        c.execute("insert into multas_matriculas (matricula, n_multas, n_resoluciones, n_sin_monto, puesto) values (?, 3, 1, 0, 1)", (f"S{CI6}",))
        c.execute("insert into acto_expropiacion (resolucion_id, tramite, padrones, destino) values (2, 'designacion', ?, ?)",
                  (CI6, f"cartera de tierras, C.I. {DOTTED}"))
    target = public.serve_db_path()
    publish.build(full, target, publish.load_key(), processes=1)
    with sqlite3.connect(target) as c:
        assert c.execute("select matricula, n_multas from v_multas_top_matriculas").fetchall() == [(f"S{CI6}", 3)]
        padrones, destino = c.execute("select padrones, destino from acto_expropiacion").fetchone()
    assert padrones == CI6 and destino.startswith("cartera de tierras") and DOTTED not in destino


def test_only_the_ruts_of_natural_persons_are_masked(full):
    """The number of a company stays in the texts; one of a flagged party that nothing proves is masked."""
    persona, socia, empresa, dudosa, mixta = (f"2199990{n}0011" for n in range(1, 6))
    texts = {persona: "a la empresa Fulana Inventada, C.I. 4.111.222-0, RUT ", socia: "a la Sra. Zutana Rarísima, RUT Nº ",
             empresa: "a la empresa Hilados Ficticios SA, RUT ", dudosa: "al proveedor Solares del Campo, RUT ",
             mixta: "a la empresa Fulana Inventada Textiles S.R.L., RUT "}
    with sqlite3.connect(full) as c:
        for n, (rut, texto) in enumerate(texts.items(), start=1):
            c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, posible_persona_fisica, nombre_ranking) values (?, 'empresa', ?, ?, ?, ?, 'x')",
                      (900 + n, "x", "FULANA INVENTADA" if rut in (persona, mixta) else "SOLARES DEL CAMPO" if rut == dudosa else "HILADOS FICTICIOS SA"
                       if rut == empresa else "ZUTANA RARISIMA", rut, int(rut != empresa)))
            c.execute("insert into entities (id, tipo, valor_norm, nombre) values (?, 'rut', ?, ?)", (900 + n, rut, f"RUT {rut}"))
        c.execute("update resoluciones set resumen = resumen || ? where id = 1", ("; ".join(f"{t}{r}" for r, t in texts.items()),))
        c.execute("update resoluciones set texto = texto || ? where id = 1", (f" RUT {persona[:2]} {persona[2:8]} {persona[8:]} y otros",))
        c.execute("update actos set beneficiario_rut = ? where resolucion_id = 1", (persona,))
        c.execute("update actos set beneficiario_rut = ? where resolucion_id = 2", (empresa,))
        assert publish.ruts_de_personas(c, "main") == {persona, socia, dudosa}
    target = public.serve_db_path()
    metrics = publish.build(full, target, publish.load_key(), processes=1)
    assert metrics["ruts_de_personas"] == 3
    with sqlite3.connect(target) as c:
        resumen, texto = c.execute("select resumen, texto from resoluciones where id = 1").fetchone()
        assert all(r not in resumen for r in (persona, socia, dudosa)) and all(r in resumen for r in (empresa, mixta))
        assert persona[2:8] not in texto
        assert dict(c.execute("select actor_id, rut from actores where actor_id > 900")) == {901: None, 902: None, 903: empresa, 904: None, 905: None}
        assert c.execute("select beneficiario_rut from actos where resolucion_id in (1, 2) order by 1").fetchall() == [(None,), (empresa,)]
        values = dict(c.execute("select id, valor_norm || nombre from entities where id > 900"))
        assert values[901].startswith("RUT:") and not any(ch.isdigit() for ch in values[901] + values[902]) and empresa in values[903]


def test_only_a_sign_of_a_company_keeps_the_rut_of_a_flagged_party(full):
    persona, lexico, rara, santa, registrada, unipersonal, suelta = (f"2199980{n}0011" for n in range(1, 8))
    with sqlite3.connect(full) as c:
        for n in range(3):
            c.execute("insert into entities (id, tipo, valor_norm, nombre) values (?, 'persona', ?, 'x')", (700 + n, f"MENGANA SUPUESTA {'ABC'[n]}FICTICIA"))
        for n, (rut, tipo, nombre) in enumerate([
                (persona, "persona_fisica", "X Y"), (lexico, "empresa", "INVENTADA FULANA"), (rara, "empresa", "MENGANA SUPUESTA RARISIMA"),
                (santa, "organizacion", "SANTA MENGANA SUPUESTA RARISIMA"), (registrada, "empresa", "FULANA INVENTADA"), (suelta, "empresa", "OTRA COSA")]):
            c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, rut, posible_persona_fisica, nombre_ranking) values (?, ?, 'x', ?, ?, 1, 'x')",
                      (800 + n, tipo, nombre, rut))
        c.execute("insert into actores (actor_id, tipo, nombre, nombre_norm, posible_persona_fisica, nombre_ranking) values (850, 'empresa', 'x', 'TALLER RARO', 1, 'x')")
        c.execute("insert into entities (id, tipo, valor_norm, nombre) values (850, 'organizacion', 'TALLER RARO', 'x')")
        c.execute("insert into actor_entities values (850, 850, 'x')")
        c.execute("update actos set beneficiario_rut = ?, beneficiario_entity_id = 850 where resolucion_id = 1", (unipersonal,))
        c.execute("update resoluciones set resumen = ? where id = 1", (f"la empresa unipersonal Taller Raro, RUT {unipersonal}",))
        c.execute("create table if not exists rut_registro (rut text primary key, nombre text, estado text, nombre_norm text)")
        c.execute("insert into rut_registro values (?, 'x', 'ACTIVO', 'x')", (registrada,))
        assert publish.ruts_de_personas(c, "main") == {persona, lexico, rara, santa, suelta, unipersonal}


@pytest.mark.parametrize("text", ["RUT 219999910011", "RUT 21 999991 0011", "RUT 219.999.910.011", "RUT 21-999991-001-1", "Nº 12 219999910011"])
def test_a_rut_is_masked_in_every_spelling(text):
    assert "9999" not in privacy.mask_ruts(text, frozenset({"219999910011"}))
    assert privacy.mask_ruts(text, frozenset({"219999920018"})) == text


def test_every_table_of_the_schema_is_public_or_private(full):
    c = sqlite3.connect(full)
    names = {row[0] for row in c.execute("select name from sqlite_master where type = 'table'")}
    c.close()
    virtual = tuple(f"{name}_" for name in public.PUBLIC_VIRTUAL)
    names = {name for name in names if not name.startswith((*virtual, "sqlite_"))}
    assert names <= {*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL, *public.PRIVATE_TABLES}
    assert not {*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL} & {*public.PRIVATE_TABLES}


@pytest.mark.parametrize("expression", [
    "load_extension('x')", "fts3_tokenizer('x')", "sqlite_version()", "sqlite_source_id()", "sqlite_compileoption_get(1)",
    "randomblob(10)", "zeroblob(10)", "vec_to_json(x'00000000')", "vec_debug()", "matchinfo('x')", "last_insert_rowid()",
])
def test_finding_4_functions_outside_the_allowlist_are_refused(http, expression):
    refused(sql(http, f"select {expression}"))


def test_allowed_names_in_the_shapes_models_write(http):
    for statement in (
        "with x as (select id from resoluciones) select count(*) from x",
        "with recursive c(n) as (select 1 union all select n + 1 from c where n < 5) select count(*) from c",
        "select count(*) from (select id from resoluciones) q", "select count(*) from RESOLUCIONES r",
        "select count(*) from v_actos", "values (1)", "explain query plan select * from resoluciones where id = 1",
        "-- a comment\nselect 1", "select r.id from resoluciones_fts f join resoluciones r on r.id = f.rowid where resoluciones_fts match 'visto' order by rank",
        "select c.id from chunks_vec v join chunks c on c.id = v.rowid where v.embedding match (select embedding from chunks_vec limit 1) and k = 2",
        "select row_number() over (order by fecha), strftime('%Y', fecha), json_object('a', 1) ->> 'a' from resoluciones",
    ):
        assert sql(http, statement).get("rows"), (statement, sql(http, statement))


def test_finding_6_no_pragma_for_remote_callers(http):
    for statement in ("pragma database_list", "pragma table_info(resoluciones)", "pragma compile_options", "pragma data_version",
                      "pragma function_list", "pragma page_count"):
        refused(sql(http, statement))


# ------------------------------------------------------------------ 5. http_app on its own

def test_finding_5_http_app_needs_a_token_by_itself(http):
    for host in ("0.0.0.0", "10.0.0.5", "::", ""):
        with pytest.raises(ValueError):
            mcp_server.http_app(host)
        with pytest.raises(ValueError):
            mcp_server.http_app(host, token="short")
    with pytest.raises(ValueError):
        mcp_server.http_app("127.0.0.1", token="short")


HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
TOKEN = "t" * 32


def post(client, name, arguments, **headers):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}}
    return client.post("/mcp", json=body, headers={**HEADERS, **headers})


def test_finding_5_masks_cap_and_copy_do_not_depend_on_run(http, monkeypatch):
    from starlette.testclient import TestClient

    monkeypatch.setenv("RESO_MASK_CI", "0")                  # there is no way to turn it off over HTTP
    app = mcp_server.http_app("0.0.0.0", token=TOKEN)
    try:
        with TestClient(app, base_url="http://127.0.0.1:8765") as client:
            auth = {"Authorization": f"Bearer {TOKEN}"}
            assert post(client, "sql_query", {"sql": "select 1"}).status_code == 401
            answer = post(client, "sql_query", {"sql": "select 'C.I. 1.234.567-8', (select count(*) from entities)"}, **auth).json()
            row = json.loads(answer["result"]["content"][0]["text"])["rows"][0]
            assert row == ["C.I. •••", 9]
            answer = post(client, "describe_schema", {}, **auth).json()["result"]["content"][0]["text"]
            assert json.loads(answer)["database"] == "resoluciones.db" and str(settings.DATA_DIR) not in answer
            assert app.pool.config.max_chars == mcp_server.HTTP_MAX_RESULT_CHARS
            big = client.post("/mcp", content=b"x" * (mcp_server.MAX_BODY_BYTES + 1), headers={**HEADERS, **auth})
            assert big.status_code == 413
    finally:
        app.pool.close()


def test_without_a_token_only_direct_local_requests(http, capsys):
    from starlette.testclient import TestClient

    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    app = mcp_server.http_app("127.0.0.1")
    with TestClient(app, base_url="http://127.0.0.1:1", client=("127.0.0.1", 5)) as client:
        assert client.post("/mcp", json=listing, headers=HEADERS).status_code == 200
        # a tunnel or a proxy on this machine
        assert client.post("/mcp", json=listing, headers={**HEADERS, "X-Forwarded-For": "203.0.113.9"}).status_code == 401
    app = mcp_server.http_app("127.0.0.1")
    with TestClient(app, base_url="http://127.0.0.1:1", client=("192.0.2.7", 5)) as client:
        assert client.post("/mcp", json=listing, headers=HEADERS).status_code == 401


# ------------------------------------------------------------------ 6. what errors and logs say

def test_finding_6_errors_do_not_describe_the_server(http, monkeypatch, capsys):
    def broken(**_):
        raise RuntimeError(f"cannot read {http.db_path}")

    monkeypatch.setitem(core.TOOLS_BY_NAME, "list_topics", core.Tool("list_topics", "", core._obj({}), broken))
    error = refused(remote(http, "list_topics", {}), "internal_error")
    assert "RuntimeError" not in json.dumps(error) and http.db_path not in json.dumps(error)
    log = capsys.readouterr().err
    assert "RuntimeError" in log and "test_security.py" in log and http.db_path not in log
    assert "cannot read" in json.dumps(call_tool("list_topics", {}))              # the shell still sees it


def test_finding_6_rejected_requests_are_logged_without_the_token(capsys):
    from starlette.testclient import TestClient

    app = mcp_server.http_app("0.0.0.0", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:1") as client:
        for _ in range(3):
            client.post("/mcp", headers={"Authorization": "Bearer guess-123", "X-Forwarded-For": "203.0.113.9\x1b[31m"})
    log = capsys.readouterr().err
    assert "401 wrong token" in log and "203.0.113.9" in log and "\x1b" not in log
    assert "guess" not in log and TOKEN not in log and log.count("401") == 1       # one line a second


# ------------------------------------------------------------------ compatibility

def documented_sql():
    """Every statement in the bot's instructions, as written: inline or fenced code that starts with select / with."""
    text = (ROOT / "docs" / "catalog" / "bot-instructions.md").read_text(encoding="utf-8")
    found = re.findall(r"```(?:sql)?\n(.*?)```", text, re.S) + re.findall(r"(?<!`)`([^`]+)`(?!`)", text)
    return [" ".join(s.split()) for s in found if re.match(r"\s*(select|with)\s", s, re.I) and re.search(r"\bfrom\b", s, re.I)]


def test_documented_sql_runs_over_http(http):
    statements = documented_sql()
    assert len(statements) >= 12
    for statement in statements:
        statement = statement.replace("between ...", "between '2041-01-01' and '2041-12-31'")
        assert "error" not in sql(http, statement), (statement, sql(http, statement))


def test_catalog_sql_runs_over_http(http):
    cases = json.loads((ROOT / "docs" / "catalog" / "cases.json").read_text(encoding="utf-8"))["cases"]
    found = []

    def collect(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if "sql" in key and isinstance(value, (str, list)):
                    # a list is a statement cut in lines, or several statements
                    several = isinstance(value, list) and all(re.match(r"select|with", v, re.I) for v in value)
                    found.extend(value if several else [value if isinstance(value, str) else " ".join(value)])
                else:
                    collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)

    collect(cases)
    statements = [s for s in found if re.match(r"\s*(select|with)\b", s, re.I)]
    assert len(statements) >= 25
    for statement in statements:
        result = sql(http, statement, params={name: "1" for name in re.findall(r"(?<!:):([a-z_]\w*)", statement)})
        assert "error" not in result, (statement, result)


def test_the_ten_tools_answer_over_http(http):
    calls = {
        "describe_schema": {}, "sql_query": {"sql": "select 1"}, "search_resoluciones": {"query": "licitación"},
        "count_resoluciones": {"query": "licitación"}, "get_resolucion": {"numero_or_id": "4/41"},
        "find_entities": {"text": "fulana"}, "entity_resolutions": {"entity_id": 1}, "related_entities": {"entity_id": 1},
        "related_resolutions": {"numero_or_id": "1/41"}, "list_topics": {},
    }
    assert list(calls) == [tool.name for tool in TOOLS]
    for name, arguments in calls.items():
        ours, local = remote(http, name, arguments), call_tool(name, arguments)
        assert "error" not in ours, (name, ours)
        assert ours.keys() - {"datos_ocultos"} == local.keys(), name      # that key: only where something was hidden
