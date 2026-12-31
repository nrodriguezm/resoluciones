"""`reso classify`: one "kind of act" label per resolution, fully local.

Combines three signals (pipeline/transforms/knn_classifier.py, measured in
docs/classification/report.md):

1. the rule-based `actos.tipo_acto` written by `reso facts`, when that table exists;
2. the source's own departamento / tema, normalized and mapped to the label set;
3. the labelled neighbours of the resolution's chunk-0 embedding (kNN over `cls_seeds`).

Rules decide, tema fills in where the rules say 'otros', neighbours fill in where both do.
The neighbours' main job is to confirm: `method` 'rules+knn' rows were 99% right on the
gold set, plain 'rules' rows about 70%, so `method` tells how far a count can be trusted and
which rows deserve a look (or an LLM pass).

Seeds are (numero, label) pairs kept in docs/classification/*.csv: gold.csv and
gold_boost.csv were labelled by hand and are written as they are (method 'gold');
seeds_llm.csv came from an LLM pass and only votes. Changing the seed files changes
`version`, and the next run relabels everything; otherwise a run only touches resolutions
that have no label yet (or whose rules row appeared since). Resolutions that are not
embedded yet are skipped until `reso embed` has run.
"""
from __future__ import annotations

import csv
import hashlib
import os
from collections import Counter
from pathlib import Path

import numpy as np

from pipeline import db
from pipeline.transforms import knn_classifier as kc

ROOT = Path(__file__).resolve().parents[2]
DDL_PATH = ROOT / "pipeline" / "sql" / "classify.sql"
SEED_FILES = (          # later files win when a numero is in several
    ("seeds_llm.csv", "llm"),
    ("gold_boost.csv", "gold_boost"),
    ("gold.csv", "gold"),
)
HAND_SOURCES = ("gold", "gold_boost")
BATCH = 200


def seeds_dir_default() -> Path:
    return Path(os.getenv("RESO_SEEDS_DIR", str(ROOT / "docs" / "classification")))


def apply_ddl(conn) -> None:
    conn.executescript(DDL_PATH.read_text())
    conn.commit()


def read_seed_files(seeds_dir: Path) -> dict[str, tuple[str, str]]:
    """numero -> (label, source) from the CSV files that exist. Unknown labels are an error."""
    seeds: dict[str, tuple[str, str]] = {}
    for name, source in SEED_FILES:
        path = seeds_dir / name
        if not path.exists():
            continue
        with path.open(newline="", encoding="utf-8") as fh:
            for row in csv.DictReader(fh):
                numero, label = (row.get("numero") or "").strip(), (row.get("label") or "").strip()
                if not numero:
                    continue
                if label not in kc.LABELS:
                    raise ValueError(f"{path}: unknown label {label!r} for {numero}")
                seeds[numero] = (label, source)
    return seeds


def sync_seeds(conn, seeds_dir: Path) -> tuple[int, str]:
    """Make cls_seeds mirror the seed files. Returns (seed rows in the DB, fingerprint).

    The fingerprint covers the seeds that matched a local resolution, so labels are redone
    when the files change and also when the crawl brings in a resolution the files name.
    """
    wanted = read_seed_files(seeds_dir)
    rows: list[tuple[int, str, str, str]] = []
    for numero, (label, source) in sorted(wanted.items()):
        for (rid,) in conn.execute("select id from resoluciones where numero = ?", (numero,)).fetchall():
            rows.append((rid, numero, label, source))
    current = {tuple(r) for r in conn.execute("select resolucion_id, numero, label, source from cls_seeds")}
    if current != set(rows):
        conn.execute("delete from cls_seeds")
        for start in range(0, len(rows), BATCH):
            conn.executemany(
                "insert or replace into cls_seeds (resolucion_id, numero, label, source) values (?, ?, ?, ?)",
                rows[start:start + BATCH],
            )
        conn.commit()
    digest = hashlib.sha1(repr(sorted((r[1], r[2], r[3]) for r in rows)).encode()).hexdigest()[:8]
    return len(rows), digest


def _vectors(conn, ids: list[int]) -> dict[int, np.ndarray]:
    """Chunk-0 embedding of each id that has one."""
    out: dict[int, np.ndarray] = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        marks = ",".join("?" * len(part))
        for rid, blob in conn.execute(
            "select c.resolucion_id, v.embedding from chunks c join chunks_vec v on v.rowid = c.id "
            f"where c.seq = 0 and c.embedding_model is not null and c.resolucion_id in ({marks})", part,
        ):
            out[rid] = np.frombuffer(blob, dtype=np.float32)
    return out


def _has_table(conn, name: str) -> bool:
    return conn.execute(
        "select 1 from sqlite_master where type = 'table' and name = ?", (name,)
    ).fetchone() is not None


def run(conn, limit: int | None = None, rebuild: bool = False, seeds_dir: Path | None = None) -> dict:
    """Label pending resolutions. Returns the metrics stored in pipeline_runs."""
    apply_ddl(conn)
    with db.pipeline_run(conn, "classify") as metrics:
        n_seeds, digest = sync_seeds(conn, Path(seeds_dir) if seeds_dir else seeds_dir_default())
        version = f"{kc.VERSION}:{digest}"
        has_rules = _has_table(conn, "actos")
        if rebuild:
            conn.execute("delete from cls_labels")
            conn.commit()

        seeds = {r[0]: (r[1], r[2]) for r in conn.execute("select resolucion_id, label, source from cls_seeds")}
        seed_vecs = _vectors(conn, sorted(seeds))
        seed_ids = sorted(seed_vecs)
        seed_matrix = np.stack([seed_vecs[i] for i in seed_ids]) if seed_ids else np.zeros((0, 0), np.float32)
        seed_labels = [seeds[i][0] for i in seed_ids]

        # A row is pending while it has no label of this version; the version a row should
        # carry ends in '+rules' once `reso facts` has written its acto.
        rules_join = "left join actos a on a.resolucion_id = r.id" if has_rules else ""
        rules_cols = "a.tipo_acto, a.resolucion_id is not null" if has_rules else "null, 0"
        expected = "? || case when a.resolucion_id is null then '' else '+rules' end" if has_rules else "?"
        sql = (
            f"select r.id, r.departamento, r.tema, {rules_cols} from resoluciones r "
            "join chunks c on c.resolucion_id = r.id and c.seq = 0 and c.embedding_model is not null "
            f"left join cls_labels l on l.resolucion_id = r.id {rules_join} "
            f"where l.resolucion_id is null or l.version <> {expected} order by r.id"
        )
        params: list = [version]
        if limit is not None:
            sql += " limit ?"
            params.append(limit)
        pending = conn.execute(sql, params).fetchall()

        by_method: Counter = Counter()
        by_label: Counter = Counter()
        for start in range(0, len(pending), BATCH):
            batch = pending[start:start + BATCH]
            vectors = _vectors(conn, [row[0] for row in batch])
            out = []
            for rid, departamento, tema, tipo_acto, has_acto in batch:
                row_version = version + ("+rules" if has_acto else "")
                seed = seeds.get(rid)
                if seed and seed[1] in HAND_SOURCES:
                    label, method, score = seed[0], "gold", 1.0
                else:
                    shares, top = ({}, 0.0)
                    if rid in vectors and seed_labels:
                        # a seed must not vote for itself
                        shares, top = kc.knn_votes(
                            vectors[rid], seed_matrix, seed_labels, exclude_self=rid in seed_vecs)[0]
                    label, method, score = kc.combine(
                        kc.rules_label(tipo_acto) if has_acto else None,
                        kc.tema_label(departamento, tema), shares, top,
                    )
                out.append((rid, label, method, float(score), row_version))
                by_method[method] += 1
                by_label[label] += 1
            conn.executemany(
                "insert into cls_labels (resolucion_id, label, method, score, version) values (?, ?, ?, ?, ?) "
                "on conflict (resolucion_id) do update set label = excluded.label, method = excluded.method, "
                "score = excluded.score, version = excluded.version, created_at = datetime('now')",
                out,
            )
            conn.commit()

        without_vector = conn.execute(
            "select count(*) from resoluciones r where not exists (select 1 from chunks c "
            "where c.resolucion_id = r.id and c.seq = 0 and c.embedding_model is not null)"
        ).fetchone()[0]
        metrics.update(
            version=version, rebuild=rebuild, rules_available=has_rules, seeds=n_seeds,
            seeds_with_vector=len(seed_ids), resolutions=len(pending), without_vector=without_vector,
            por_metodo=dict(sorted(by_method.items())), por_label=dict(by_label.most_common()),
        )
    return dict(metrics)


def summary_line(m: dict) -> str:
    metodos = ", ".join(f"{name}={n}" for name, n in m["por_metodo"].items()) or "-"
    return (f"classify: {m['resolutions']} resolutions labelled [{metodos}], "
            f"{m['seeds_with_vector']} seeds, {m['without_vector']} waiting for embeddings, "
            f"rules {'on' if m['rules_available'] else 'off'}, version {m['version']}")


def _cmd(args) -> int:
    conn = db.connect()
    try:
        metrics = run(conn, limit=args.limit, rebuild=args.rebuild, seeds_dir=args.seeds_dir)
    finally:
        conn.close()
    print(summary_line(metrics))
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "classify", help="label each resolution with its kind of act (rules + tema + embedding neighbours)")
    p.add_argument("--limit", type=int, metavar="N", help="label at most N resolutions this run")
    p.add_argument("--rebuild", action="store_true", help="delete every label first and label everything again")
    p.add_argument("--seeds-dir", type=Path, metavar="DIR",
                   help="folder with gold.csv / gold_boost.csv / seeds_llm.csv (default docs/classification)")
    p.set_defaults(func=_cmd)
