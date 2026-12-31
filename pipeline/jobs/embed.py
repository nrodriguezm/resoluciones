"""`reso embed`: chunk resolutions and store their embeddings in chunks_vec.

A resolution is (re)embedded when it has no chunks, or when any of its chunks carries a
different embedding tag (model name + chunker version). Work is committed per batch of
resolutions, so an interrupted run resumes where it stopped.
"""
import time

import sqlite_vec

from pipeline import db
from pipeline.config import settings
from pipeline.transforms import chunker
from pipeline.transforms import embedder as embedder_mod

RESOLUTIONS_PER_BATCH = 32


# Bump when embedding_input() changes, so existing chunks get re-embedded.
INPUT_VERSION = "2"


def model_tag() -> str:
    """Value stored in chunks.embedding_model. Changes with the model, chunker or input form."""
    return (
        f"{settings.EMBEDDING_MODEL}#chunker-v{chunker.CHUNKER_VERSION}"
        f"-input-v{INPUT_VERSION}"
    )


def embedding_input(text: str, seq: int = 0, tema: str | None = None) -> str:
    """What the model actually reads for a chunk (chunks.texto keeps the original text).

    Lowercased, because many summaries are written in capitals and the model matches those
    worse against normally written questions; chunk 0 is prefixed with the tema, the
    source's own topic label. Measured on 45 real resolutions and 14 paraphrased questions:
    mean reciprocal rank of the first relevant result 0.75 -> 0.85.
    """
    if seq == 0 and tema:
        text = f"{tema}. {text}"
    return text.lower()


def delete_orphan_vectors(conn) -> int:
    """vec0 has no foreign keys: drop vectors whose chunk row is gone (e.g. cascade deletes)."""
    cur = conn.execute("delete from chunks_vec where rowid not in (select id from chunks)")
    return cur.rowcount


def _delete_chunks(conn, resolucion_ids: list[int]) -> None:
    marks = ",".join("?" * len(resolucion_ids))
    conn.execute(
        f"delete from chunks_vec where rowid in "
        f"(select id from chunks where resolucion_id in ({marks}))",
        resolucion_ids,
    )
    conn.execute(f"delete from chunks where resolucion_id in ({marks})", resolucion_ids)


def pending_ids(conn, tag: str, rebuild: bool = False, limit: int | None = None) -> list[int]:
    if rebuild:
        sql = "select id from resoluciones order by id"
        params: tuple = ()
    else:
        sql = (
            "select r.id from resoluciones r where "
            "not exists (select 1 from chunks c where c.resolucion_id = r.id) "
            "or exists (select 1 from chunks c where c.resolucion_id = r.id "
            "           and (c.embedding_model is null or c.embedding_model <> ?)) "
            "order by r.id"
        )
        params = (tag,)
    if limit:
        sql += f" limit {int(limit)}"
    return [row[0] for row in conn.execute(sql, params)]


def run(conn, limit: int | None = None, rebuild: bool = False, embedder=None) -> dict:
    """Embed pending resolutions. Returns the metrics stored in pipeline_runs."""
    tag = model_tag()
    with db.pipeline_run(conn, "embed") as metrics:
        started = time.monotonic()
        orphans = delete_orphan_vectors(conn)
        conn.commit()
        ids = pending_ids(conn, tag, rebuild=rebuild, limit=limit)
        metrics.update(
            model=tag, resolutions=0, chunks=0, empty=0, orphan_vectors_deleted=orphans,
            pending_at_start=len(ids), seconds=0.0, chunks_per_second=0.0,
        )
        embed_seconds = 0.0
        if ids and embedder is None:
            embedder = embedder_mod.get_embedder()
        for start in range(0, len(ids), RESOLUTIONS_PER_BATCH):
            batch_ids = ids[start:start + RESOLUTIONS_PER_BATCH]
            marks = ",".join("?" * len(batch_ids))
            rows = conn.execute(
                f"select id, resumen, texto, tema from resoluciones where id in ({marks}) order by id",
                batch_ids,
            ).fetchall()
            pieces: list[tuple[int, int, str]] = []
            inputs: list[str] = []
            for row in rows:
                texts = chunker.chunk_resolucion(row["resumen"], row["texto"])
                if not texts:
                    metrics["empty"] += 1
                for seq, text in enumerate(texts):
                    pieces.append((row["id"], seq, text))
                    inputs.append(embedding_input(text, seq, row["tema"]))
            t0 = time.monotonic()
            vectors = embedder.embed(inputs) if inputs else []
            embed_seconds += time.monotonic() - t0

            _delete_chunks(conn, batch_ids)
            for (resolucion_id, seq, text), vector in zip(pieces, vectors):
                cur = conn.execute(
                    "insert into chunks (resolucion_id, seq, texto, embedding_model) "
                    "values (?, ?, ?, ?)",
                    (resolucion_id, seq, text, tag),
                )
                conn.execute(
                    "insert into chunks_vec (rowid, embedding) values (?, ?)",
                    (cur.lastrowid, sqlite_vec.serialize_float32(vector.tolist())),
                )
            conn.commit()
            metrics["resolutions"] += len(rows)
            metrics["chunks"] += len(pieces)

        seconds = time.monotonic() - started
        metrics["seconds"] = round(seconds, 2)
        metrics["embed_seconds"] = round(embed_seconds, 2)
        metrics["chunks_per_second"] = (
            round(metrics["chunks"] / embed_seconds, 1) if embed_seconds > 0 else 0.0
        )
        return dict(metrics)


def _cmd(args) -> int:
    conn = db.connect()
    try:
        m = run(conn, limit=args.limit, rebuild=args.rebuild)
    finally:
        conn.close()
    print(
        f"embed: {m['resolutions']} resoluciones, {m['chunks']} chunks en {m['seconds']}s "
        f"({m['chunks_per_second']} chunks/s, modelo {m['model']})"
    )
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser("embed", help="chunk resolutions and store local embeddings")
    p.add_argument("--limit", type=int, default=None, help="max resolutions to embed in this run")
    p.add_argument("--rebuild", action="store_true", help="re-chunk and re-embed everything")
    p.set_defaults(func=_cmd)
