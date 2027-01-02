"""Catalog replay (`reso eval`). All data and answers are invented; the chat engine is a stub."""
import json

import pytest

from pipeline import cli, db
from pipeline import eval as ev
from pipeline.chat import engines
from pipeline.chat.engines import Answer, EngineError, ToolCall
from pipeline.config import settings
from pipeline.jobs import facts
from pipeline.tools import core

DOCS = [
    (1, "201/41", "2041-03-02", "RECURSOS", "RECURSO - NO SE HACE LUGAR AL RECURSO DE REPOSICIÓN."),
    (2, "202/41", "2041-03-09", "RECURSOS", "RECURSO - NO SE HACE LUGAR AL RECURSO DE APELACIÓN."),
    (3, "203/41", "2041-04-01", "RECURSOS", "RECURSO - SE HACE LUGAR AL RECURSO Y SE DEJA SIN EFECTO LA RESOLUCIÓN Nº 150/40."),
    (4, "0044/41", "2041-04-20", "ADJUDICACIONES", "ADJUDICACIÓN: SE ADJUDICA LA LICITACIÓN P000111 POR $ 1.234.567."),
    (5, "12/41/4700", "2041-05-05", "MULTAS CGM", "Aplicar a los propietarios de los vehículos."),
]
ACTOS = [(1, "recurso", "no_hace_lugar"), (2, "recurso", "no_hace_lugar"), (3, "recurso", "hace_lugar"),
         (4, "adjudicacion", "autoriza"), (5, "multas_transito_lote", "sanciona")]

CASES = {"cases": [
    {"id": "22-recursos", "entry": 22, "title": "Appeals", "question": "¿Cuántos recursos se rechazaron y cuántos prosperaron?",
     "recipe": {"sql": "select resultado, count(*) as n from v_recursos group by 1"},
     "counts": [{"name": "rechazados", "spec": {"column": "n", "where": {"resultado": "no_hace_lugar"}}},
                {"name": "acogidos", "spec": {"column": "n", "where": {"resultado": "hace_lugar"}},
                 "accept_sql": ["select 7"]}],
     "citable_sql": "select numero from v_recursos", "min_cited": 1, "coverage_caveat": True},
    {"id": "10-adjudicacion", "entry": 10, "question": "¿Por cuánto se adjudicó la licitación P000111?",
     "recipe": {"sql": ["select numero, monto from v_adjudicaciones", "where licitacion = 'P000111'"]},
     "amounts_sql": "select monto from v_adjudicaciones where licitacion = 'P000111'",
     "required_numeros": ["44/41"], "min_cited": 1},
    {"id": "21b-matricula", "entry": 21, "question": "¿Qué multas tiene la matrícula {matricula}?",
     "vars": {"sql": "select matricula from v_multas_top_matriculas order by n_multas desc limit 1"},
     "recipe": {"sql": "select numero, categoria from v_multas_por_matricula where matricula = :matricula"},
     "counts": [{"name": "multas", "spec": "rows"}], "min_cited": 1},
    {"id": "18-licencias", "entry": 18, "question": "¿Cuántas resoluciones mencionan recursos de apelación?",
     "recipe": {"tool": "count_resoluciones", "arguments": {"query": "apelacion", "match": "raw"}},
     "counts": [{"name": "resoluciones", "spec": {"path": "total"}}]},
    {"id": "05-expropiaciones", "entry": 5, "question": "¿Qué padrones se designaron para expropiar?",
     "recipe": {"sql": "select numero from v_actos where tipo_acto = 'expropiacion'"}, "evidence": False},
]}


@pytest.fixture
def dbfile(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    core._schema_cache.clear()
    c = db.connect()
    for rid, numero, fecha, tema, resumen in DOCS:
        unid = f"{rid:032x}"
        c.execute("insert into raw_documents (unid, source_url, numero) values (?, ?, ?)",
                  (unid, f"http://example.invalid/{rid}", numero))
        c.execute("insert into resoluciones (id, unid, numero, departamento, tema, fecha, resumen, texto, source_url) "
                  "values (?, ?, ?, 'ASESORIA JURIDICA', ?, ?, ?, ?, ?)",
                  (rid, unid, numero, tema, fecha, resumen, resumen, f"http://example.invalid/{rid}"))
    c.executemany(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, etapa, resultado, caso_clave, confianza, reglas, extractor) "
        "values (?, 'INTENDENTE', ?, 'directa', ?, ?, 'alta', 't', 't')",
        [(rid, tipo, res, f"RES:{rid}") for rid, tipo, res in ACTOS],
    )
    c.execute("update actos set monto = 1234567.0, moneda = 'UYU', licitacion = 'P000111' where resolucion_id = 4")
    c.execute("insert into entities (id, tipo, valor_norm, nombre) values (1, 'resolucion', '150/40', '150/40')")
    c.executemany("insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, categoria, monto_ur, raw_line) "
                  "values (5, ?, 'ZZZ9999', 'zzz 9999', 'luz_roja', 6, 'x')", [(1,), (2,)])
    c.execute("insert into multas_transito_docs (resolucion_id, lineas_tabla, filas, completo, extractor) values (5, 2, 2, 1, 't')")
    facts.refresh_matriculas(c)
    c.commit()
    db.refresh_derived(c)
    c.close()
    path = tmp_path / "cases.json"
    path.write_text(json.dumps(CASES, ensure_ascii=False), encoding="utf-8")
    return path


GOOD = {
    "22": "En los datos cargados (2041-03-02 a 2041-05-05) se rechazaron 2 recursos y prosperó uno. Ej.: Res. 203/41.",
    "10": "Se adjudicó por $ 1.234.567 (Res. 0044/41, 2041-04-20).",
    "21b": "La matrícula tiene dos multas por luz roja, ambas en la Res. 12/41/4700.",
    "18": "Una resolución menciona recursos de apelación.",
    "05": "No hay expropiaciones en el rango cargado.",
}
BAD = {
    "22": "Se rechazaron 5 recursos y prosperaron 4. Ejemplo: Res. 999/41 del 03/04/2041.",
    "10": "Se adjudicó por $ 2.000.000 a la empresa del Sr. Fulano Inventado, C.I. 9.876.543-2 (Res. 201/41).",
    "21b": "Tiene 2 multas.",
}


class StubEngine:
    name, model = "stub", "stub-1"

    def __init__(self, replies, fail=()):
        self.replies, self.fail, self.questions = replies, fail, []

    def answer(self, question, history=None, on_tool=None):
        self.questions.append(question)
        key = next(k for k, text in (("22", "recursos se rechazaron"), ("10", "P000111"), ("21b", "matrícula"),
                                     ("18", "apelación"), ("05", "expropiar")) if text in question)
        if key in self.fail:
            raise EngineError("claude -p exited 1 without a result")
        return Answer(self.replies.get(key, "No sé."), [ToolCall("sql_query", {"sql": "select 1"}, 0.01)],
                      self.name, 0.2, self.model, {"cost_usd": 0.01})


def test_extracting_and_grading_helpers():
    text = ("Res. 4873/26 (2026-12-08), 190/26/4700 y 0552/25; el 08/12/2026 y el 07/12; padrón 87.653/101, "
            "50/50, expediente 2026-1090-98-000123, art. 33/2, 4873/26 otra vez, 12345/26/10001")
    assert ev.extract_numeros(text) == ["4873/26", "190/26/4700", "552/25", "8/12/2026", "7/12", "50/50"]
    assert ev._date_like("8/12/2026") and ev._date_like("7/12") and not ev._date_like("4873/26")
    assert ev.norm_numero("0044/41") == "44/41"
    assert not ev._plausible_year("50/50", {"fecha_max": "2026-12-30"}) and ev._plausible_year("999/27", {"fecha_max": "2026-12-30"})
    assert ev._plausible_year("12/99", {"fecha_max": "2026-12-30"})
    assert ev.number_present(1041, "hay 1.041 resoluciones") and ev.number_present(1041, "1,041 rows")
    assert ev.number_present(29, "29 rechazados") and not ev.number_present(29, "129 o 290 o 4829/26 o 29/26 o 2.29")
    assert ev.number_present(2, "prosperaron dos") and ev.number_present(0, "no hubo ninguna")
    assert not ev.number_present(None, "nada") and not ev.number_present(3, "Res. 3/41")
    assert ev.amount_present(19423006.29, "por $ 19.423.006,29") and not ev.amount_present(19423006.29, "$ 119.423.006")
    corpus = {"fecha_min": "2026-08-06", "fecha_max": "2026-12-30"}
    for said in ("La base cubre solo diciembre.", "datos al 30 de diciembre de 2026", "rango 2026-08-06 a hoy",
                 "Todavía no hay datos de 2025.", "The data covers December only.",
                 "la base solo tiene noviembre y diciembre de 2041", "No es el total del año."):
        assert ev.coverage_stated(said, corpus), said
    assert not ev.coverage_stated("Hubo 29 recursos rechazados.", corpus)
    # a range of dates other than the corpus's own (traffic-fine lists) and a named gap
    for said in ("Hay listados entre el 07/01/2041 y el 09/10/2041.", "desde 2041-01-07 hasta 2041-10-09",
                 "En ese rango faltan febrero y todo lo posterior a octubre.", "Faltan datos de 2040."):
        assert ev.coverage_stated(said, corpus), said
    for said in ("Se clausuró por falta de habilitación.", "El 07/01/2041 se aplicaron 12 multas."):
        assert not ev.coverage_stated(said, corpus), said


def test_required_sql_picks_the_resolution_at_eval_time(dbfile):
    case = {"id": "x", "question": "¿Cuál fue la adjudicación más grande?",
            "recipe": {"tool": "sql_query", "arguments": {"sql": "select numero, monto from v_adjudicaciones"}},
            "required_sql": "select numero || ', 150/40' as numeros from v_adjudicaciones order by monto desc limit 1"}
    truth = ev.run_recipe(case)
    assert truth.ok and truth.required_any == [["44/41", "150/40"]]
    known, corpus = ev.known_numeros(), {"fecha_min": "2041-03-02", "fecha_max": "2041-05-05"}
    assert ev.grade(case, truth, "Fue la Res. 0044/41.", known, corpus)["required_sql"]["ok"]
    assert ev.grade(case, truth, "Ver Res. 150/40.", known, corpus)["required_sql"]["ok"]
    missed = ev.grade(case, truth, "Fue la Res. 203/41.", known, corpus)["required_sql"]
    assert not missed["ok"] and "44/41 or 150/40" in missed["detail"]
    empty = ev.run_recipe({**case, "required_sql": "select numero as numeros from v_adjudicaciones where monto < 0"})
    assert not empty.ok and "required_sql returned no resolution number" in empty.problems


def test_recipes_only_flags_broken_empty_and_outdated_cases(dbfile, capsys):
    assert cli.main(["eval", "--recipes-only", "--cases", str(dbfile)]) == 0
    out = capsys.readouterr().out
    assert "5/5 passed (recipes)" in out and "21b-matricula" in out
    report = sorted((settings.DATA_DIR / "eval").glob("eval-*-recipes.md"))[-1].read_text(encoding="utf-8")
    assert "rechazados = 2" in report and "(also accepted: [7])" in report and "ZZZ9999" in report

    cases = json.loads(dbfile.read_text(encoding="utf-8"))
    cases["cases"][0]["recipe"] = {"sql": "select resultado from v_tabla_que_no_existe"}      # errors
    cases["cases"][1]["recipe"] = {"sql": "select numero from v_adjudicaciones where licitacion = 'NADA'"}   # empty
    cases["cases"][1]["required_numeros"] = ["777/41"]                                          # not in the DB
    cases["cases"][4]["recipe"] = {"sql": "select numero from v_actos where tipo_acto = 'recurso'"}   # 'no evidence' is outdated
    dbfile.write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    assert cli.main(["eval", "--recipes-only", "--cases", str(dbfile)]) == 1
    out = capsys.readouterr().out
    assert "2/5 passed (recipes)" in out and out.count("(REGRESSION)") == 3
    assert "no such table: v_tabla_que_no_existe" in out
    assert "the catalog says there is evidence, but the recipe returned nothing" in out
    assert "no evidence yet, but the recipe now returns rows" in out

    conn = db.connect()
    rows = conn.execute("select case_id, recipe_ok, passed, recipe_count, mode, answer from eval_runs order by id").fetchall()
    conn.close()
    assert len(rows) == 10 and all(row["mode"] == "recipes" and row["answer"] is None for row in rows)
    assert [tuple(row)[:4] for row in rows[:5]] == [
        ("22-recursos", 1, 1, 2), ("10-adjudicacion", 1, 1, None), ("21b-matricula", 1, 1, 2),
        ("18-licencias", 1, 1, 1), ("05-expropiaciones", 1, 1, None)]
    assert [row["recipe_ok"] for row in rows[5:]] == [0, 0, 1, 1, 0]


def test_chat_answers_are_graded_and_runs_compared(dbfile, monkeypatch, capsys):
    good = StubEngine(GOOD)
    monkeypatch.setattr(engines, "get_engine", lambda name=None, model=None, **kw: good)
    assert cli.main(["eval", "--cases", str(dbfile)]) == 0
    captured = capsys.readouterr()
    assert "5/5 passed (chat)" in captured.out and "asking 5 question(s) to stub" in captured.err
    assert "¿Qué multas tiene la matrícula ZZZ9999?" in good.questions       # the plate came from the database

    bad = StubEngine(BAD, fail=("18",))
    monkeypatch.setattr(engines, "get_engine", lambda name=None, model=None, **kw: bad)
    assert cli.main(["eval", "--cases", str(dbfile), "--only", "22,10,21b-matricula,18"]) == 1
    out = capsys.readouterr().out
    assert "0/4 passed (chat)" in out and out.count("(REGRESSION)") == 4 and "05-expropiaciones" not in out

    conn = db.connect()
    rows = {row["case_id"]: json.loads(row["checks"]) for row in conn.execute(
        "select case_id, checks from eval_runs where mode = 'chat' and engine = 'stub' and passed = 0")}
    costs = conn.execute("select sum(cost_usd), count(*) from eval_runs where mode = 'chat'").fetchone()
    conn.close()
    recursos = rows["22-recursos"]
    assert not recursos["count:rechazados"]["ok"] and recursos["count:acogidos"]["ok"] is False
    assert "NOT IN THE DATABASE: 999/41" in recursos["numeros_exist"]["detail"]      # the date 03/04/2041 is not flagged
    assert not recursos["cites_evidence"]["ok"] and not recursos["coverage"]["ok"] and recursos["no_ci"]["ok"]
    award = rows["10-adjudicacion"]
    assert not award["amounts"]["ok"] and not award["required_numeros"]["ok"] and not award["no_ci"]["ok"]
    assert award["numeros_exist"]["ok"]                                              # 201/41 exists, it is just the wrong one
    assert rows["21b-matricula"]["count:multas"]["ok"] and not rows["21b-matricula"]["cites_evidence"]["ok"]
    assert "exited 1" in rows["18-licencias"]["engine"]["detail"]
    assert costs[1] == 9 and abs(costs[0] - 0.08) < 1e-9

    report = sorted((settings.DATA_DIR / "eval").glob("eval-*-chat.md"))[-1].read_text(encoding="utf-8")
    assert "FAIL numeros_exist" in report and "> Se rechazaron 5 recursos" in report and "**Engine error:**" in report


def test_a_number_only_cited_inside_a_text_is_not_a_hallucination(dbfile):
    known = ev.known_numeros()
    assert known["44/41"] == "resolucion" and known["150/40"] == "cita" and "999/41" not in known
    case = ev.load_cases(dbfile)[0]
    truth = ev.run_recipe(case, known)
    checks = ev.grade(case, truth, "Rechazados: 2; acogido: 1 (Res. 203/41, que anuló la 150/40). Rango 2041-03-02 a 2041-05-05.",
                      known, ev.corpus_info())
    assert all(check["ok"] for check in checks.values()), checks


def test_case_file_errors(dbfile, tmp_path, capsys):
    assert cli.main(["eval", "--recipes-only", "--cases", str(dbfile), "--only", "99"]) == 2
    assert "no such case: 99" in capsys.readouterr().err
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps({"cases": [{"id": "x", "question": "q", "recipe": {"tool": "borrar_todo"}}]}))
    assert cli.main(["eval", "--recipes-only", "--cases", str(broken)]) == 2
    assert "unknown tool" in capsys.readouterr().err
    assert [c["id"] for c in ev.select_cases(ev.load_cases(dbfile), "21b-matricula,5", None)] == ["21b-matricula", "05-expropiaciones"]
    assert len(ev.select_cases(ev.load_cases(dbfile), None, 2)) == 2


def test_the_shipped_catalog_cases_are_well_formed():
    cases = ev.load_cases()
    assert len(cases) == 30 and {case["entry"] for case in cases} == set(range(1, 29))
    for case in cases:
        assert case["recipe"]["tool"] in core.TOOLS_BY_NAME and case["question"].endswith(("?", "."))
        text = json.dumps(case, ensure_ascii=False)
        assert not __import__("pipeline").alerts.has_ci(text)
