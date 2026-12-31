"""Classification tests. Every name, number and text is invented; no model, no network."""
import hashlib

import numpy as np
import pytest

from pipeline import cli, db
from pipeline.config import settings
from pipeline.jobs import classify as classify_job
from pipeline.jobs import embed as embed_job
from pipeline.transforms import classifier_eval as ce
from pipeline.transforms import embedder as embedder_mod
from pipeline.transforms import knn_classifier as kc


class FakeEmbedder:
    """Deterministic bag of words hashed into EMBEDDING_DIM dims."""

    def embed(self, texts, batch_size=64):
        out = np.zeros((len(texts), settings.EMBEDDING_DIM), dtype=np.float32)
        for i, text in enumerate(texts):
            for word in kc.norm(text).split():
                if len(word) >= 4:
                    out[i, int(hashlib.md5(word.encode()).hexdigest(), 16) % settings.EMBEDDING_DIM] += 1.0
        return embedder_mod.normalize(out)


# (numero, departamento, tema, resumen)
DOCS = [
    ("1/30", "SECRETARIA GENERAL", "MULTAS", "Se aplica una multa de UR 20 a la empresa Lapacho Azul SA por residuos."),
    ("2/30", "SECRETARÍA GENERAL", "MULTAS", "Se aplica una multa de UR 35 a la empresa Ceibal Rojo SRL por ruidos."),
    ("3/30", "SECRETARIA GENERAL", "VARIOS", "Se aplica una multa de UR 50 a la empresa Lapacho Azul SA por residuos."),
    ("4/30", "RECURSOS FINANCIEROS", "EXONERACIONES", "Se exonera del pago de la contribución inmobiliaria al Club Arazá del padrón 999001."),
    ("5/30", "RECURSOS FINANCIEROS", "EXONERACIONES", "Se exonera del pago de la contribución inmobiliaria a la Fundación Guayabo del padrón 999002."),
    ("6/30", "SECRETARIA GENERAL", "PROMULGACIONES DE DECRETO", "Se promulga el decreto y se exonera del pago de la contribución inmobiliaria al Club Pitanga del padrón 999003."),
    ("7/30", "GESTION HUMANA Y RECURSOS MATERIALES", "REITERACION DE GASTO", "Se reitera el gasto observado por el Tribunal de Cuentas a favor de Butiá Servicios SA."),
    ("8/30", "GESTIÓN HUMANA Y RECURSOS MATERIALES", "REITERACIONES PAGO/GASTOS", "Se reitera el gasto observado por el Tribunal de Cuentas a favor de Anacahuita Limpieza SRL."),
    ("9/30", "PLANIFICACION", "VARIOS", "Se dispone el archivo de las actuaciones sobre el relevamiento de luminarias."),
    ("10/30", "SECRETARIA GENERAL", "VARIOS", "Se reitera el gasto observado por el Tribunal de Cuentas a favor de Butiá Servicios SA."),
]
SEEDS = {"gold.csv": [("1/30", "multa"), ("4/30", "exoneracion")],
         "seeds_llm.csv": [("2/30", "multa"), ("5/30", "exoneracion"), ("7/30", "reiteracion_gasto"),
                           ("8/30", "reiteracion_gasto")]}


def _write_seeds(folder, seeds=SEEDS):
    folder.mkdir(exist_ok=True)
    for name, pairs in seeds.items():
        ce.write_label_csv(folder / name, pairs)
    return folder


@pytest.fixture
def conn(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for n, (numero, departamento, tema, resumen) in enumerate(DOCS):
        unid = f"{n:032x}"
        conn.execute("insert into raw_documents (unid, source_url) values (?, 'u')", (unid,))
        conn.execute(
            "insert into resoluciones (unid, numero, departamento, tema, resumen, texto) values (?, ?, ?, ?, ?, ?)",
            (unid, numero, departamento, tema, resumen, "Montevideo. VISTO: lo actuado. RESUELVE: " + resumen),
        )
    conn.commit()
    embed_job.run(conn, embedder=FakeEmbedder())
    yield conn
    conn.close()


def _labels(conn):
    return {r["numero"]: (r["label"], r["method"]) for r in conn.execute(
        "select r.numero, l.label, l.method from cls_labels l join resoluciones r on r.id = l.resolucion_id")}


def _add_acto(conn, numero, tipo_acto):
    """Insert a rule-based row the way `reso facts` would, filling whatever is NOT NULL."""
    rid = conn.execute("select id from resoluciones where numero = ?", (numero,)).fetchone()[0]
    values = {"resolucion_id": rid, "tipo_acto": tipo_acto}
    for col in conn.execute("pragma table_info(actos)").fetchall():
        if col["notnull"] and col["dflt_value"] is None and col["name"] not in values:
            values[col["name"]] = 0 if "int" in (col["type"] or "").lower() else "x"
    conn.execute(
        f"insert into actos ({', '.join(values)}) values ({', '.join('?' * len(values))})", list(values.values()))
    conn.commit()


# --- pure functions ----------------------------------------------------------------------

def test_norm_and_tema_label_ignore_accents_and_spelling_variants():
    assert kc.norm("Asesoría  Jurídica") == "ASESORIA JURIDICA"
    assert kc.tema_label("SECRETARIA GENERAL", "REITERACIÓN DE GASTOS") == "reiteracion_gasto"
    assert kc.tema_label("GESTION HUMANA", "REITERACIONES PAGO/GASTOS") == "reiteracion_gasto"
    assert kc.tema_label("RECURSOS FINANCIEROS", "AUTORIZACIONES") == "pago"       # depends on the departamento
    assert kc.tema_label("DESARROLLO URBANO", "AUTORIZACIONES") == "permiso"
    assert kc.tema_label("CULTURA", "VARIOS") == kc.OTROS
    assert kc.tema_label(None, None) == kc.OTROS
    assert set(kc.TEMA_MAP.values()) <= set(kc.LABELS)
    assert set(kc.ACTOS_MAP.values()) <= set(kc.LABELS)
    assert set(kc.KEY_LABELS) <= set(kc.LABELS)


def test_knn_votes_nearest_seed_decides_and_shares_sum_to_one():
    seeds = embedder_mod.normalize(np.array([[1, 0, 0], [0.9, 0.1, 0], [0, 1, 0], [0, 0.9, 0.1]], dtype=np.float32))
    labels = ["multa", "multa", "pago", "pago"]
    (shares, top), = kc.knn_votes(np.array([1, 0.05, 0], dtype=np.float32), seeds, labels)
    assert next(iter(shares)) == "multa" and top > 0.99
    assert abs(sum(shares.values()) - 1.0) < 0.01
    # a far-away third neighbour barely counts with the default tau, and counts fully without it
    (sharp, _), = kc.knn_votes(np.array([0.7, 0.7, 0], dtype=np.float32), seeds, labels, k=3, tau=0.01)
    (flat, _), = kc.knn_votes(np.array([0.7, 0.7, 0], dtype=np.float32), seeds, labels, k=3, tau=1e9)
    assert max(sharp.values()) > max(flat.values())
    assert kc.knn_predict(np.array([[0, 1, 0]], dtype=np.float32), seeds, labels)[0][0] == "pago"


def test_knn_without_seeds_and_leave_one_out():
    assert kc.knn_predict(np.ones((2, 3), dtype=np.float32), np.zeros((0, 3), dtype=np.float32), []) == [
        (kc.OTROS, 0.0, 0.0), (kc.OTROS, 0.0, 0.0)]
    seeds = embedder_mod.normalize(np.array([[1, 0], [0, 1], [0.1, 1]], dtype=np.float32))
    labels = ["multa", "pago", "pago"]
    assert kc.knn_predict(seeds[:1], seeds, labels)[0][0] == "multa"
    # without itself, the 'multa' seed only has 'pago' neighbours
    assert kc.knn_predict(seeds[:1], seeds, labels, exclude_self=True)[0][0] == "pago"


def test_centroid_predict():
    seeds = embedder_mod.normalize(np.array([[1, 0], [0.8, 0.2], [0, 1]], dtype=np.float32))
    out = kc.centroid_predict(np.array([[0.9, 0.1], [0.1, 0.9]], dtype=np.float32), seeds, ["multa", "multa", "pago"])
    assert [label for label, _ in out] == ["multa", "pago"]


def test_combine_tiers():
    assert kc.combine("multa", "multa", {"multa": 0.9, "pago": 0.1}, 0.9) == ("multa", "rules+knn", 0.9)
    # neighbours disagree: rules still decide, flagged by the method and a low score
    assert kc.combine("multa", "promulgacion", {"exoneracion": 0.8, "multa": 0.2}, 0.9) == ("multa", "rules", 0.2)
    # rules say 'otros' (or there are none): tema decides
    assert kc.combine(kc.OTROS, "licencia", {"licencia": 1.0}, 0.9) == ("licencia", "tema+knn", 1.0)
    assert kc.combine(None, "licencia", {"pago": 1.0}, 0.9) == ("licencia", "tema", 0.0)
    # only the neighbours: a clear vote from a close seed, or nothing
    assert kc.combine(None, kc.OTROS, {"pago": 0.9, "multa": 0.1}, 0.9) == ("pago", "knn", 0.9)
    assert kc.combine(None, kc.OTROS, {"pago": 0.9}, 0.5) == (kc.OTROS, "none", 0.0)
    assert kc.combine(None, kc.OTROS, {"pago": 0.5, "multa": 0.5}, 0.95) == (kc.OTROS, "none", 0.0)
    assert kc.combine(None, kc.OTROS, {}, 0.0) == (kc.OTROS, "none", 0.0)


def test_rules_label_maps_the_rule_vocabulary():
    assert kc.rules_label("horas_extras") == "retribucion"
    assert kc.rules_label("multa") == "multa"
    assert kc.rules_label("algo_nuevo") == kc.OTROS
    assert kc.rules_label(None) == kc.OTROS


def test_score_and_confusions():
    gold = {1: "multa", 2: "multa", 3: "pago", 4: "otros"}
    pred = {1: "multa", 2: "pago", 3: "pago", 4: "multa"}
    s = ce.score(gold, pred)
    assert s["n"] == 4 and s["accuracy"] == 0.5 and s["coverage"] == 1.0
    assert s["per_label"]["multa"]["p"] == 0.5 and s["per_label"]["multa"]["r"] == 0.5
    assert s["per_label"]["pago"]["r"] == 1.0
    assert ("multa", "pago", 1) in ce.confusions(gold, pred)


def test_llm_prompt_and_answer_parsing():
    prompt = ce.llm_prompt([{"resumen": "Se aplica una multa a Lapacho Azul SA", "texto": "x" * 5000}])
    assert "reiteracion_gasto" in prompt and "### 1" in prompt and len(prompt) < 12000
    answer = 'Claro:\n[{"n": 1, "label": "multa"}, {"n": 2, "label": "inventada"}, {"n": 9, "label": "pago"}]'
    assert ce.parse_llm_labels(answer, 3) == ["multa", None, None]
    assert ce.parse_llm_labels("no json here", 2) == [None, None]


def test_stratified_sample_spreads_over_temas():
    rows = [{"id": i, "departamento": "A", "tema": "GRANDE"} for i in range(100)]
    rows += [{"id": 100 + i, "departamento": "A", "tema": f"CHICO {i}"} for i in range(5)]
    picked = ce.stratified_sample(rows, 10, exclude={0})
    assert len(picked) == 10 and 0 not in picked
    assert sum(1 for i in picked if i >= 100) >= 3


# --- the job -----------------------------------------------------------------------------

def test_classify_labels_everything_and_is_idempotent(conn, tmp_path):
    seeds = _write_seeds(tmp_path / "seeds")
    m = classify_job.run(conn, seeds_dir=seeds)
    assert m["resolutions"] == len(DOCS) and m["seeds"] == 6 and m["without_vector"] == 0
    labels = _labels(conn)
    assert labels["1/30"] == ("multa", "gold")                      # hand label, written as is
    assert labels["2/30"] == ("multa", "tema+knn")                  # LLM seed: tema + its neighbours
    assert labels["3/30"] == ("multa", "knn")                       # filed under VARIOS, found by neighbours
    assert labels["6/30"] == ("promulgacion", "tema")               # tema hides the exoneración; flagged
    assert labels["10/30"] == ("reiteracion_gasto", "knn")
    assert labels["9/30"] == (kc.OTROS, "none")
    score = conn.execute("select min(score), max(score) from cls_labels").fetchone()
    assert 0.0 <= score[0] and score[1] <= 1.0

    again = classify_job.run(conn, seeds_dir=seeds)
    assert again["resolutions"] == 0 and _labels(conn) == labels
    runs = conn.execute("select status, metrics from pipeline_runs where job_name = 'classify'").fetchall()
    assert len(runs) == 2 and all(r["status"] == "ok" for r in runs) and '"por_metodo"' in runs[0]["metrics"]


def test_classify_limit_then_rest_and_rebuild(conn, tmp_path):
    seeds = _write_seeds(tmp_path / "seeds")
    assert classify_job.run(conn, limit=4, seeds_dir=seeds)["resolutions"] == 4
    assert classify_job.run(conn, seeds_dir=seeds)["resolutions"] == len(DOCS) - 4
    before = _labels(conn)
    m = classify_job.run(conn, rebuild=True, seeds_dir=seeds)
    assert m["resolutions"] == len(DOCS) and _labels(conn) == before
    assert conn.execute("select count(*) from cls_labels").fetchone()[0] == len(DOCS)


def test_changing_the_seeds_relabels(conn, tmp_path):
    seeds = _write_seeds(tmp_path / "seeds")
    classify_job.run(conn, seeds_dir=seeds)
    assert _labels(conn)["9/30"] == (kc.OTROS, "none")
    changed = dict(SEEDS, **{"gold.csv": SEEDS["gold.csv"] + [("9/30", "reglamentacion")]})
    m = classify_job.run(conn, seeds_dir=_write_seeds(tmp_path / "seeds", changed))
    assert m["resolutions"] == len(DOCS) and m["seeds"] == 7
    assert _labels(conn)["9/30"] == ("reglamentacion", "gold")
    assert conn.execute("select count(distinct version) from cls_labels").fetchone()[0] == 1


def test_rules_decide_when_reso_facts_has_run(conn, tmp_path):
    seeds = _write_seeds(tmp_path / "seeds")
    classify_job.run(conn, seeds_dir=seeds)
    _add_acto(conn, "6/30", "exoneracion")      # rules read the substance behind the promulgación
    _add_acto(conn, "3/30", "multa")
    _add_acto(conn, "9/30", "personal_otros")   # no counterpart in the label set
    m = classify_job.run(conn, seeds_dir=seeds)
    assert m["resolutions"] == 3 and m["rules_available"]
    labels = _labels(conn)
    assert labels["6/30"] == ("exoneracion", "rules+knn")
    assert labels["3/30"] == ("multa", "rules+knn")
    assert labels["9/30"] == (kc.OTROS, "none")
    assert classify_job.run(conn, seeds_dir=seeds)["resolutions"] == 0


def test_resolutions_without_embedding_wait(conn, tmp_path):
    conn.execute("insert into raw_documents (unid, source_url) values ('ff', 'u')")
    conn.execute("insert into resoluciones (unid, numero, tema, resumen, texto) values ('ff', '11/30', 'MULTAS', 'r', 't')")
    conn.commit()
    m = classify_job.run(conn, seeds_dir=_write_seeds(tmp_path / "seeds"))
    assert m["resolutions"] == len(DOCS) and m["without_vector"] == 1
    assert "11/30" not in _labels(conn)


def test_no_seed_files_still_labels_by_tema(conn, tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    m = classify_job.run(conn, seeds_dir=empty)
    assert m["seeds"] == 0 and set(m["por_metodo"]) <= {"tema", "none"}
    assert _labels(conn)["7/30"] == ("reiteracion_gasto", "tema")


def test_unknown_seed_label_is_an_error(conn, tmp_path):
    seeds = _write_seeds(tmp_path / "seeds", {"gold.csv": [("1/30", "no_existe")]})
    with pytest.raises(ValueError):
        classify_job.run(conn, seeds_dir=seeds)
    assert conn.execute("select status from pipeline_runs where job_name = 'classify'").fetchone()[0] == "error"


def test_cli_registers_classify(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(settings, "DB_PATH", tmp_path / "cli.db")
    assert cli.main(["classify", "--seeds-dir", str(tmp_path)]) == 0
    assert "classify: 0 resolutions labelled" in capsys.readouterr().out
