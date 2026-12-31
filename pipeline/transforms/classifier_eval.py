"""Evaluation harness for "what kind of act is this" (docs/classification/report.md).

Not part of the pipeline: it compares ways of labelling resolutions on a hand-labelled
gold set and writes only to its own tables (prefix cls_, see pipeline/sql/classify.sql).

    uv run python -m pipeline.transforms.classifier_eval gold            # CSVs -> cls_gold
    uv run python -m pipeline.transforms.classifier_eval llm --budget 400   # approach D
    uv run python -m pipeline.transforms.classifier_eval score           # A, B, C2, C3, D
    uv run --with scikit-learn python -m pipeline.transforms.classifier_eval cluster   # C1

Approaches (same label set, pipeline/transforms/knn_classifier.py):
  A   source taxonomy: normalized departamento / tema mapped by hand to a label
  B   rule-based `actos.tipo_acto` written by `reso facts` (read-only, if the table exists)
  C1  unsupervised clusters of the chunk-0 vectors (scikit-learn, evaluation only)
  C2  nearest labelled neighbours / nearest centroid among the chunk-0 vectors
  C3  zero-shot: cosine between the chunk-0 vector and embedded label descriptions
  D   an LLM (`claude` CLI, headless, no tools) reading resumen + the first 1,500 characters

The LLM pass sends resolution text to the Claude API through the logged-in CLI. The texts
are public records, but that is a deliberate, budgeted evaluation step, never a pipeline one.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import random
import re
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

from pipeline import db
from pipeline.transforms import knn_classifier as kc

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs" / "classification"
DDL_PATH = ROOT / "pipeline" / "sql" / "classify.sql"
SEED = 20261231
LLM_BATCH = 20
LLM_CHARS = 1500

def apply_ddl(conn) -> None:
    conn.executescript(DDL_PATH.read_text())
    conn.commit()


# --- data ----------------------------------------------------------------------------

def load_rows(conn, max_id: int | None = None) -> list[dict]:
    sql = "select id, numero, departamento, tema, resumen, texto from resoluciones"
    params: list = []
    if max_id:
        sql += " where id <= ?"
        params.append(max_id)
    return [dict(r) for r in conn.execute(sql + " order by id", params)]


def load_vectors(conn, ids: list[int] | None = None) -> tuple[list[int], np.ndarray]:
    """Chunk-0 vector of each resolution: (resolucion ids, (n, dim) float32 unit vectors)."""
    out_ids: list[int] = []
    blobs: list[bytes] = []
    wanted = set(ids) if ids is not None else None
    for rid, blob in conn.execute(
        "select c.resolucion_id, v.embedding from chunks c join chunks_vec v on v.rowid = c.id "
        "where c.seq = 0 and c.embedding_model is not null order by c.resolucion_id"
    ):
        if wanted is None or rid in wanted:
            out_ids.append(rid)
            blobs.append(blob)
    if not blobs:
        return [], np.zeros((0, 0), dtype=np.float32)
    return out_ids, np.frombuffer(b"".join(blobs), dtype=np.float32).reshape(len(blobs), -1)


def read_label_csv(path: Path) -> list[tuple[str, str]]:
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        return [(row["numero"], row["label"]) for row in csv.DictReader(fh)]


def write_label_csv(path: Path, pairs: list[tuple[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh, lineterminator="\n")
        writer.writerow(["numero", "label"])
        writer.writerows(pairs)


def load_gold_tables(conn) -> dict:
    """docs/classification/gold.csv and gold_boost.csv -> cls_gold. Returns counts."""
    apply_ddl(conn)
    counts = {}
    for split, name in (("stratified", "gold.csv"), ("boost", "gold_boost.csv")):
        n = 0
        for numero, label in read_label_csv(DOCS / name):
            if label not in kc.LABELS:
                raise ValueError(f"{name}: unknown label {label!r}")
            for (rid,) in conn.execute("select id from resoluciones where numero = ?", (numero,)).fetchall():
                conn.execute(
                    "insert into cls_gold (resolucion_id, numero, label, split) values (?, ?, ?, ?) "
                    "on conflict (resolucion_id) do update set label = excluded.label, split = excluded.split",
                    (rid, numero, label, split),
                )
                n += 1
        conn.commit()
        counts[split] = n
    return counts


def stratified_sample(rows: list[dict], n: int, exclude: set[int], seed: int = SEED) -> list[int]:
    """n ids spread over (departamento, tema) strata with weight sqrt(stratum size)."""
    strata: dict[tuple[str, str], list[int]] = defaultdict(list)
    for row in rows:
        if row["id"] not in exclude:
            strata[(kc.norm(row["departamento"]), kc.norm(row["tema"]))].append(row["id"])
    weights = {key: math.sqrt(len(ids)) for key, ids in strata.items()}
    total = sum(weights.values())
    quota = {key: weights[key] * n / total for key in strata}
    alloc = {key: min(int(quota[key]), len(strata[key])) for key in strata}
    for key in sorted(quota, key=lambda k: (-(quota[k] - int(quota[k])), k)):
        if sum(alloc.values()) >= n:
            break
        if alloc[key] < len(strata[key]):
            alloc[key] += 1
    rnd = random.Random(seed)
    picked: list[int] = []
    for key in sorted(strata):
        picked += rnd.sample(sorted(strata[key]), alloc[key])
    return sorted(picked)


# --- metrics -------------------------------------------------------------------------

def score(gold: dict[int, str], pred: dict[int, str]) -> dict:
    """Accuracy, macro-F1 over the labels present in gold, coverage, per-label P/R/F1."""
    ids = [i for i in gold if i in pred]
    if not ids:
        return {"n": 0}
    hits = sum(gold[i] == pred[i] for i in ids)
    per: dict[str, dict] = {}
    for label in sorted(set(gold[i] for i in ids) | set(pred[i] for i in ids)):
        tp = sum(gold[i] == label and pred[i] == label for i in ids)
        fp = sum(gold[i] != label and pred[i] == label for i in ids)
        fn = sum(gold[i] == label and pred[i] != label for i in ids)
        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        f1 = 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else 0.0
        per[label] = {"p": precision, "r": recall, "f1": f1, "support": tp + fn, "predicted": tp + fp}
    in_gold = [label for label, m in per.items() if m["support"]]
    return {
        "n": len(ids),
        "accuracy": hits / len(ids),
        "macro_f1": sum(per[label]["f1"] for label in in_gold) / len(in_gold),
        "coverage": sum(pred[i] != kc.OTROS for i in ids) / len(ids),
        "accuracy_when_labelled": (
            sum(gold[i] == pred[i] for i in ids if pred[i] != kc.OTROS)
            / max(1, sum(pred[i] != kc.OTROS for i in ids))
        ),
        "per_label": per,
    }


def confusions(gold: dict[int, str], pred: dict[int, str], top: int = 12) -> list[tuple[str, str, int]]:
    pairs = Counter((gold[i], pred[i]) for i in gold if i in pred and gold[i] != pred[i])
    return [(g, p, n) for (g, p), n in pairs.most_common(top)]


# --- approach D: LLM -----------------------------------------------------------------

def llm_prompt(items: list[dict]) -> str:
    labels = "\n".join(f"- {name}: {text}" for name, text in kc.LABELS.items())
    docs = []
    for n, row in enumerate(items, 1):
        resumen = re.sub(r"\s+", " ", row["resumen"] or "")
        cuerpo = re.sub(r"\s+", " ", row["texto"] or "")[:LLM_CHARS]
        docs.append(f"### {n}\nRESUMEN: {resumen}\nTEXTO: {cuerpo}")
    return (
        "Clasificá resoluciones de la Intendencia de Montevideo según el tipo de acto.\n"
        "Etiquetas permitidas (usá exactamente estos nombres):\n" + labels + "\n\n"
        "Reglas:\n"
        "1. La etiqueta dice de qué trata el acto, no en qué etapa está: un proyecto de decreto "
        "o una promulgación que exonera un tributo es 'exoneracion'; que autoriza exceder la "
        "altura o una implantación urbana es 'excepcion_urbanistica'; que aplica una multa es "
        "'multa'. Usá 'proyecto_decreto' o 'promulgacion' solo si ninguna otra etiqueta aplica.\n"
        "2. Una resolución que modifica, amplía, corrige o deja sin efecto otra lleva la "
        "etiqueta del asunto de la resolución original.\n"
        "3. Reiterar un gasto es siempre 'reiteracion_gasto', sea cual sea el gasto.\n"
        "4. Si ninguna etiqueta describe el acto, 'otros'.\n\n"
        f"Hay {len(items)} resoluciones. Respondé SOLO con un arreglo JSON, un objeto por "
        'resolución, en orden: [{"n": 1, "label": "..."}, ...]. Sin texto adicional.\n\n'
        + "\n\n".join(docs)
    )


def llm_call(prompt: str, model: str = "haiku", timeout: int = 300) -> dict:
    """One headless `claude` call: no tools, no settings, empty working directory."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE" and not k.startswith("CLAUDE_CODE_")}
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run(
            ["claude", "-p", "--tools", "", "--setting-sources", "", "--model", model,
             "--output-format", "json"],
            input=prompt, capture_output=True, text=True, cwd=empty, env=env, timeout=timeout,
        )
    if proc.returncode != 0:
        raise RuntimeError(f"claude exited {proc.returncode}: {proc.stderr[:300]}")
    return json.loads(proc.stdout)


def parse_llm_labels(text: str, n: int) -> list[str | None]:
    """Labels in item order; None where the answer is missing or not in the label set."""
    out: list[str | None] = [None] * n
    start, end = text.find("["), text.rfind("]")
    if start < 0 or end < start:
        return out
    try:
        data = json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return out
    for obj in data:
        if isinstance(obj, dict) and isinstance(obj.get("n"), int) and 1 <= obj["n"] <= n:
            label = str(obj.get("label", "")).strip()
            out[obj["n"] - 1] = label if label in kc.LABELS else None
    return out


def run_llm(conn, rows: list[dict], budget: int, model: str = "haiku", log_path: Path | None = None) -> dict:
    """Label up to `budget` resolutions not labelled yet: gold first, then a stratified sample."""
    apply_ddl(conn)
    done = {r[0] for r in conn.execute("select resolucion_id from cls_llm_labels")}
    gold = [r[0] for r in conn.execute(
        "select resolucion_id from cls_gold order by case split when 'stratified' then 0 else 1 end, resolucion_id")]
    remaining = budget - len(done)
    todo = [i for i in gold if i not in done][:max(0, remaining)]
    if len(todo) < remaining:
        todo += stratified_sample(rows, remaining - len(todo), exclude=done | set(gold))
    by_id = {row["id"]: row for row in rows}
    stats = {"calls": 0, "labelled": 0, "invalid": 0, "cost_usd": 0.0, "seconds": 0.0,
             "input_tokens": 0, "output_tokens": 0}
    with db.pipeline_run(conn, "classify_eval_llm") as metrics:
        for start in range(0, len(todo), LLM_BATCH):
            batch = [by_id[i] for i in todo[start:start + LLM_BATCH] if i in by_id]
            if not batch:
                continue
            t0 = time.monotonic()
            answer = llm_call(llm_prompt(batch), model=model)
            stats["seconds"] += time.monotonic() - t0
            stats["calls"] += 1
            stats["cost_usd"] += answer.get("total_cost_usd") or 0.0
            usage = answer.get("usage") or {}
            stats["input_tokens"] += (usage.get("input_tokens", 0) + usage.get("cache_creation_input_tokens", 0)
                                      + usage.get("cache_read_input_tokens", 0))
            stats["output_tokens"] += usage.get("output_tokens", 0)
            batch_no = conn.execute("select coalesce(max(batch), 0) + 1 from cls_llm_labels").fetchone()[0]
            for row, label in zip(batch, parse_llm_labels(answer.get("result") or "", len(batch))):
                if label is None:
                    stats["invalid"] += 1
                    continue
                conn.execute(
                    "insert or replace into cls_llm_labels (resolucion_id, label, model, batch) values (?, ?, ?, ?)",
                    (row["id"], label, model, batch_no),
                )
                stats["labelled"] += 1
            conn.commit()
            print(f"llm batch {stats['calls']}: {stats['labelled']} labelled, {stats['invalid']} invalid, "
                  f"${stats['cost_usd']:.3f}, {stats['seconds']:.0f}s", flush=True)
        metrics.update(stats, model=model)
    if log_path:
        previous = json.loads(log_path.read_text()) if log_path.exists() else []
        log_path.write_text(json.dumps(previous + [stats], indent=1))
    return stats


# --- scoring every approach ------------------------------------------------------------

def table_exists(conn, name: str) -> bool:
    return conn.execute("select 1 from sqlite_master where name = ?", (name,)).fetchone() is not None


def evaluate(conn, max_id: int | None = None, embedder=None) -> dict:
    rows = load_rows(conn, max_id)
    by_id = {row["id"]: row for row in rows}
    gold_rows = conn.execute("select resolucion_id, label, split from cls_gold").fetchall()
    gold = {r[0]: r[1] for r in gold_rows if r[2] == "stratified" and r[0] in by_id}
    boost = {r[0]: r[1] for r in gold_rows if r[2] == "boost" and r[0] in by_id}
    hand = {**gold, **boost}
    llm = {r[0]: r[1] for r in conn.execute("select resolucion_id, label from cls_llm_labels") if r[0] in by_id}
    silver = {i: lab for i, lab in llm.items() if i not in hand}
    ids, vectors = load_vectors(conn, list(by_id))
    pos = {rid: n for n, rid in enumerate(ids)}

    def vecs(some_ids):
        return vectors[[pos[i] for i in some_ids]]

    preds: dict[str, dict[int, str]] = {}
    speed: dict[str, float] = {}

    # A. source taxonomy
    t0 = time.perf_counter()
    preds["A_tema"] = {i: kc.tema_label(by_id[i]["departamento"], by_id[i]["tema"]) for i in by_id}
    speed["A_tema"] = (time.perf_counter() - t0) / len(by_id) * 1000

    # B. rules
    if table_exists(conn, "actos"):
        preds["B_rules"] = {
            r[0]: kc.rules_label(r[1])
            for r in conn.execute("select resolucion_id, tipo_acto from actos") if r[0] in by_id
        }

    # C2. kNN / centroid, cross-fitted: a row is never scored with its own label as a seed.
    def knn_cross(k: int, tau: float, use_silver: bool = True, use_hand: bool = True) -> dict[int, tuple]:
        out: dict[int, tuple] = {}
        for test, other in ((gold, boost), (boost, gold)):
            train = dict(silver) if use_silver else {}
            if use_hand:
                train.update(other)
            train = {i: lab for i, lab in train.items() if i in pos and i not in test}
            t_ids = [i for i in test if i in pos]
            if not train or not t_ids:
                continue
            result = kc.knn_votes(vecs(t_ids), vecs(list(train)), list(train.values()), k=k, tau=tau)
            out.update(dict(zip(t_ids, result)))
        return out

    def top_label(votes: dict[int, tuple]) -> dict[int, str]:
        return {i: next(iter(shares), kc.OTROS) for i, (shares, _top) in votes.items()}

    knn_default = knn_cross(kc.K_NEIGHBOURS, kc.TAU)
    preds["C2_knn_default"] = top_label(knn_default)
    for k, tau in ((1, kc.TAU), (5, kc.TAU), (5, 1e9), (9, 1e9)):
        preds[f"C2_knn_k{k}_{'flat' if tau > 1 else 'tau'}"] = top_label(knn_cross(k, tau))
    preds["C2_knn_llm_seeds_only"] = top_label(knn_cross(kc.K_NEIGHBOURS, kc.TAU, use_hand=False))
    preds["C2_knn_hand_seeds_only"] = top_label(knn_cross(kc.K_NEIGHBOURS, kc.TAU, use_silver=False))
    # few seeds per label: n per label drawn from silver (LLM) labels, 5 draws
    rnd = random.Random(SEED)
    by_label: dict[str, list[int]] = defaultdict(list)
    for i, lab in silver.items():
        if i in pos:
            by_label[lab].append(i)
    g_ids = [i for i in gold if i in pos]
    for n_seeds in (3, 5):
        draws = []
        for _ in range(5):
            few = {i: lab for lab, members in by_label.items()
                   for i in rnd.sample(sorted(members), min(n_seeds, len(members)))}
            cent = kc.centroid_predict(vecs(g_ids), vecs(list(few)), list(few.values()))
            draws.append({i: r[0] for i, r in zip(g_ids, cent)})
        preds[f"C2_centroid_{n_seeds}seeds"] = draws[0]
        preds[f"_draws_centroid_{n_seeds}"] = draws  # type: ignore[assignment]
    train = {i: lab for i, lab in silver.items() if i in pos}
    t_ids = [i for i in hand if i in pos]
    cent = kc.centroid_predict(vecs(t_ids), vecs(list(train)), list(train.values()))
    preds["C2_centroid_llm_seeds"] = {i: r[0] for i, r in zip(t_ids, cent)}
    t0 = time.perf_counter()
    kc.knn_votes(vectors, vecs(list(train)), list(train.values()))
    speed["C2_knn"] = (time.perf_counter() - t0) / len(ids) * 1000

    # C3. zero-shot
    if embedder is None:
        from pipeline.transforms.embedder import get_embedder
        embedder = get_embedder()
    names, texts = kc.zero_shot_texts()
    label_vecs = embedder.embed(texts)
    t0 = time.perf_counter()
    best = (vectors @ label_vecs.T).argmax(axis=1)
    speed["C3_zero_shot"] = (time.perf_counter() - t0) / len(ids) * 1000
    preds["C3_zero_shot_chunk0"] = {rid: names[j] for rid, j in zip(ids, best)}
    # variant: embed only the (lowercased) resumen, which is where the act is named
    t0 = time.perf_counter()
    res_vecs = embedder.embed([(by_id[i]["resumen"] or "").lower()[:600] for i in t_ids])
    speed["embed_resumen"] = (time.perf_counter() - t0) / len(t_ids) * 1000
    best = (res_vecs @ label_vecs.T).argmax(axis=1)
    preds["C3_zero_shot_resumen"] = {rid: names[j] for rid, j in zip(t_ids, best)}

    # D. LLM
    preds["D_llm_haiku"] = dict(llm)

    # E. combined local design (knn_classifier.combine), same cross-fitted neighbours
    rules = preds.get("B_rules", {})
    combined = {
        i: kc.combine(rules.get(i), preds["A_tema"][i], *knn_default[i]) for i in knn_default
    }
    preds["E_combined_local"] = {i: c[0] for i, c in combined.items()}
    no_rules = {i: kc.combine(None, preds["A_tema"][i], *knn_default[i]) for i in knn_default}
    preds["E_combined_without_rules"] = {i: c[0] for i, c in no_rules.items()}
    # F. the same, with the LLM label wherever the local signals do not confirm each other
    preds["F_local+llm_unconfirmed"] = {
        i: (c[0] if c[1] in kc.CONFIRMED_METHODS or i not in llm else llm[i]) for i, c in combined.items()
    }
    narrow = {i for i, c in combined.items()
              if c[1] in ("tema", "knn", "none") or (c[1] == "rules" and preds["A_tema"][i] not in
                                                    (kc.OTROS, "proyecto_decreto", "promulgacion", c[0]))}
    preds["F_local+llm_narrow"] = {i: (llm.get(i, c[0]) if i in narrow else c[0]) for i, c in combined.items()}

    report: dict = {
        "n_resoluciones": len(rows), "n_gold": len(gold), "n_boost": len(boost),
        "n_llm": len(llm), "n_silver": len(silver), "speed_s_per_1000": speed, "approaches": {},
    }
    for name, pred in preds.items():
        if name.startswith("_"):
            continue
        entry = {"gold": score(gold, pred), "hand": score(hand, pred),
                 "confusions_hand": confusions(hand, pred)}
        report["approaches"][name] = entry
    for n_seeds in (3, 5):
        draws = preds[f"_draws_centroid_{n_seeds}"]
        accs = [score(gold, d)["accuracy"] for d in draws]  # type: ignore[arg-type]
        f1s = [score(gold, d)["macro_f1"] for d in draws]  # type: ignore[arg-type]
        report["approaches"][f"C2_centroid_{n_seeds}seeds"]["draws"] = {
            "accuracy_mean": float(np.mean(accs)), "accuracy_min": min(accs), "accuracy_max": max(accs),
            "macro_f1_mean": float(np.mean(f1s)),
        }

    # how much each method tier of the combined design can be trusted
    tiers: dict = {}
    for name, subset in (("gold", gold), ("hand", hand)):
        by_method: dict[str, list[bool]] = defaultdict(list)
        for i, (label, method, _score) in combined.items():
            if i in subset:
                by_method[method].append(label == subset[i])
        tiers[name] = {m: {"n": len(v), "share": len(v) / len(subset), "accuracy": sum(v) / len(v)}
                       for m, v in sorted(by_method.items())}
        tiers[name]["llm_calls_share_unconfirmed"] = sum(
            1 for i, c in combined.items() if i in subset and c[1] not in kc.CONFIRMED_METHODS) / len(subset)
        tiers[name]["llm_calls_share_narrow"] = sum(1 for i in narrow if i in subset) / len(subset)
        if rules:
            wrong = [i for i in subset if rules.get(i) != subset[i]]
            tiers[name]["rules_errors"] = len(wrong)
            tiers[name]["rules_errors_flagged_unconfirmed"] = sum(
                1 for i in wrong if combined[i][1] not in kc.CONFIRMED_METHODS)
            tiers[name]["rules_errors_flagged_narrow"] = sum(1 for i in wrong if i in narrow)
    report["combined_tiers"] = tiers
    # tema: how often is a resolution filed under a tema that points at another act?
    a = preds["A_tema"]
    report["tema_on_gold"] = {
        name: {
            "catch_all_or_unmapped": sum(1 for i in subset if a[i] == kc.OTROS and subset[i] != kc.OTROS) / len(subset),
            "stage_only": sum(1 for i in subset if a[i] in ("proyecto_decreto", "promulgacion") and subset[i] != a[i]) / len(subset),
            "other_act": sum(1 for i in subset if a[i] not in (kc.OTROS, "proyecto_decreto", "promulgacion", subset[i])) / len(subset),
            "other_act_examples": [by_id[i]["numero"] for i in subset
                                   if a[i] not in (kc.OTROS, "proyecto_decreto", "promulgacion", subset[i])],
        } for name, subset in (("gold", gold), ("hand", hand))
    }
    report["_preds"] = {k: v for k, v in preds.items() if not k.startswith("_")}
    report["_gold"], report["_hand"], report["_silver"] = gold, hand, silver
    return report


def tema_stats(rows: list[dict]) -> dict:
    """Consistency of the source taxonomy (approach A), before any mapping."""
    raw_d = Counter(r["departamento"] for r in rows)
    raw_t = Counter(r["tema"] for r in rows)
    norm_d = Counter(kc.norm(r["departamento"]) for r in rows)
    norm_t = Counter(kc.norm(r["tema"]) for r in rows)
    pairs = Counter((kc.norm(r["departamento"]), kc.norm(r["tema"])) for r in rows)
    catch = sum(n for t, n in norm_t.items() if t in kc.CATCH_ALL_TEMAS)
    unmapped = sorted(t for t in norm_t if t not in kc.TEMA_MAP and t not in kc.CATCH_ALL_TEMAS)
    return {
        "rows": len(rows),
        "departamentos_raw": len(raw_d), "departamentos_norm": len(norm_d),
        "temas_raw": len(raw_t), "temas_norm": len(norm_t), "depto_tema_pairs_norm": len(pairs),
        "temas_with_one_row": sum(1 for n in norm_t.values() if n == 1),
        "temas_with_under_5_rows": sum(1 for n in norm_t.values() if n < 5),
        "rows_in_catch_all_temas": catch,
        "catch_all_temas": {t: n for t, n in norm_t.items() if t in kc.CATCH_ALL_TEMAS},
        "labels_reachable_from_tema": len(set(kc.TEMA_MAP.values())),
        "temas_per_label": dict(Counter(kc.TEMA_MAP.values()).most_common()),
        "unmapped_temas": unmapped,
        "rows_in_unmapped_temas": sum(norm_t[t] for t in unmapped),
    }


# --- approach C1: clustering (scikit-learn, evaluation only) ---------------------------

STOPWORDS = set("""
a al ante bajo con contra de del desde durante e el en entre hacia hasta la las lo los o para
por se sin sobre su sus un una uno unos unas y que como sr sra sres nro nros no n ci rut
fecha resolucion resoluciones esta este dicha dicho mismo misma siguiente siguientes a partir
dia dias mes ano anos uruguayos pesos suma iva incluido mas cual cuyo cuya le les si es son
enero febrero marzo abril mayo junio julio agosto setiembre septiembre octubre noviembre diciembre
intendencia montevideo departamento presente
""".split())


def cluster_terms(texts: list[str], labels: np.ndarray, top: int = 7) -> dict[int, list[str]]:
    """Top TF-IDF terms of the resumen per cluster (one document = one cluster)."""
    from sklearn.feature_extraction.text import TfidfVectorizer

    def clean(text: str) -> str:
        text = kc.norm(text).lower()
        return re.sub(r"\b\d[\d/]*\b", " ", text)

    clusters = sorted(set(int(c) for c in labels if c >= 0))
    docs = [" ".join(clean(t) for t, c in zip(texts, labels) if c == cluster) for cluster in clusters]
    vectorizer = TfidfVectorizer(stop_words=sorted(STOPWORDS), ngram_range=(1, 2), sublinear_tf=True,
                                 token_pattern=r"(?u)\b[a-z]{3,}\b", max_df=0.5 if len(docs) > 3 else 1.0)
    matrix = vectorizer.fit_transform(docs)
    vocab = np.array(vectorizer.get_feature_names_out())
    out = {}
    for row, cluster in enumerate(clusters):
        weights = matrix[row].toarray().ravel()
        out[cluster] = [str(t) for t in vocab[np.argsort(-weights)[:top]]]
    return out


def run_clustering(conn, max_id: int | None = None, persist: bool = True) -> dict:
    from sklearn.cluster import HDBSCAN, AgglomerativeClustering, KMeans
    from sklearn.metrics import adjusted_rand_score, homogeneity_completeness_v_measure, silhouette_score

    rows = load_rows(conn, max_id)
    by_id = {row["id"]: row for row in rows}
    ids, vectors = load_vectors(conn, list(by_id))
    pos = {rid: n for n, rid in enumerate(ids)}
    gold_rows = conn.execute("select resolucion_id, label, split from cls_gold").fetchall()
    gold = {r[0]: r[1] for r in gold_rows if r[2] == "stratified" and r[0] in pos}
    hand = {r[0]: r[1] for r in gold_rows if r[0] in pos}
    silver = {r[0]: r[1] for r in conn.execute("select resolucion_id, label from cls_llm_labels")
              if r[0] in pos and r[0] not in hand}
    temas = [kc.norm(by_id[i]["tema"]) for i in ids]
    resumen = [by_id[i]["resumen"] or "" for i in ids]

    runs: dict[str, np.ndarray] = {}
    for k in (15, 25, 40, 60):
        runs[f"kmeans-{k}"] = KMeans(n_clusters=k, n_init=10, random_state=SEED).fit_predict(vectors)
        runs[f"agglo-{k}"] = AgglomerativeClustering(n_clusters=k, metric="cosine", linkage="average").fit_predict(vectors)
    for mcs in (5, 8):
        runs[f"hdbscan-{mcs}"] = HDBSCAN(min_cluster_size=mcs, metric="cosine").fit_predict(vectors)

    out: dict = {"n": len(ids), "runs": {}}
    for name, assign in runs.items():
        h_ids = list(hand)
        h, c, v = homogeneity_completeness_v_measure([hand[i] for i in h_ids], [assign[pos[i]] for i in h_ids])
        clustered = assign >= 0
        # cluster -> majority label among the labelled rows that are NOT in the stratified
        # gold (silver + boost), then score the stratified gold with that mapping
        votes: dict[int, Counter] = defaultdict(Counter)
        for i, lab in {**silver, **{i: lab for i, lab in hand.items() if i not in gold}}.items():
            votes[int(assign[pos[i]])][lab] += 1
        mapping = {cl: cnt.most_common(1)[0][0] for cl, cnt in votes.items() if cl >= 0}
        pred = {i: mapping.get(int(assign[pos[i]]), kc.OTROS) for i in gold}
        s = score(gold, pred)
        sizes = Counter(int(c) for c in assign if c >= 0)
        out["runs"][name] = {
            "clusters": len(sizes), "noise": int((~clustered).sum()),
            "largest": max(sizes.values()), "singletons": sum(1 for n in sizes.values() if n == 1),
            "homogeneity": h, "completeness": c, "v_measure": v,
            "ari_vs_hand": adjusted_rand_score([hand[i] for i in h_ids], [assign[pos[i]] for i in h_ids]),
            "ari_vs_tema": adjusted_rand_score(temas, assign),
            "silhouette": float(silhouette_score(vectors[clustered], assign[clustered], metric="cosine"))
            if len(sizes) > 1 else None,
            "mapped_accuracy_gold": s["accuracy"], "mapped_macro_f1_gold": s["macro_f1"],
            "mapped_coverage_gold": s["coverage"],
        }
        if persist:
            conn.execute("delete from cls_clusters where run = ?", (name,))
            for start in range(0, len(ids), 400):
                conn.executemany(
                    "insert into cls_clusters (run, resolucion_id, cluster) values (?, ?, ?)",
                    [(name, rid, int(assign[pos[rid]])) for rid in ids[start:start + 400]],
                )
                conn.commit()

    def describe(name: str) -> list[dict]:
        assign = runs[name]
        terms = cluster_terms(resumen, assign)
        clusters = []
        for cluster in sorted(set(int(c) for c in assign if c >= 0)):
            members = [n for n, c in enumerate(assign) if c == cluster]
            centre = vectors[members].mean(axis=0)
            centre /= np.linalg.norm(centre) or 1.0
            sims = vectors[members] @ centre
            tema_counts = Counter(temas[n] for n in members)
            label_counts = Counter(
                {**silver, **hand}[ids[n]] for n in members if ids[n] in hand or ids[n] in silver)
            order = np.argsort(-sims)
            clusters.append({
                "cluster": cluster, "size": len(members), "coherence": float(sims.mean()),
                "terms": terms.get(cluster, []),
                "top_temas": tema_counts.most_common(3),
                "tema_purity": tema_counts.most_common(1)[0][1] / len(members),
                "n_temas": len(tema_counts),
                "n_deptos": len({kc.norm(by_id[ids[n]]["departamento"]) for n in members}),
                "labels": label_counts.most_common(3),
                "label_purity": (label_counts.most_common(1)[0][1] / sum(label_counts.values()))
                if label_counts else None,
                "examples": [by_id[ids[members[j]]]["numero"] for j in order[:4]],
            })
        return clusters

    out["detail"] = {name: describe(name) for name in ("kmeans-40", "kmeans-60", "hdbscan-5")}
    return out


# --- CLI -----------------------------------------------------------------------------

def _strip(report: dict) -> dict:
    return {k: v for k, v in report.items() if not k.startswith("_")}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gold")
    p = sub.add_parser("llm")
    p.add_argument("--budget", type=int, default=400, help="total resolutions labelled, including earlier runs")
    p.add_argument("--model", default="haiku")
    p.add_argument("--max-id", type=int)
    p.add_argument("--log", type=Path)
    for name in ("score", "cluster"):
        p = sub.add_parser(name)
        p.add_argument("--max-id", type=int)
        p.add_argument("--out", type=Path)
    args = parser.parse_args(argv)

    conn = db.connect()
    try:
        apply_ddl(conn)
        if args.cmd == "gold":
            print(load_gold_tables(conn))
        elif args.cmd == "llm":
            print(run_llm(conn, load_rows(conn, args.max_id), args.budget, args.model, args.log))
        elif args.cmd == "score":
            report = evaluate(conn, args.max_id)
            report["tema_stats"] = tema_stats(load_rows(conn, args.max_id))
            text = json.dumps(_strip(report), indent=1, ensure_ascii=False, default=str)
            if args.out:
                args.out.write_text(text)
            for name, entry in report["approaches"].items():
                g = entry["gold"]
                if g.get("n"):
                    print(f"{name:32s} n={g['n']:3d} acc={g['accuracy']:.3f} f1={g['macro_f1']:.3f} "
                          f"cov={g['coverage']:.3f} | hand acc={entry['hand']['accuracy']:.3f}")
        elif args.cmd == "cluster":
            report = run_clustering(conn, args.max_id)
            if args.out:
                args.out.write_text(json.dumps(report, indent=1, ensure_ascii=False, default=str))
            for name, m in report["runs"].items():
                print(f"{name:12s} k={m['clusters']:3d} noise={m['noise']:4d} V={m['v_measure']:.3f} "
                      f"ARI={m['ari_vs_hand']:.3f} sil={m['silhouette'] or 0:.3f} "
                      f"mapped acc={m['mapped_accuracy_gold']:.3f} f1={m['mapped_macro_f1_gold']:.3f}")
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
