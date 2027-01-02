"""`reso parse`: raw HTML payloads -> rows in `resoluciones`.

Picks up every raw_documents row that has a payload and is either not parsed yet or was parsed
from a different payload (hash changed). Existing rows are UPDATEd in place so their id stays
stable for chunks/entities and the FTS triggers keep the index in sync.

departamento_norm / tema_norm (canonical categories, pipeline/config/category_aliases.py) are
written with every row, and every run first brings the rows already stored in line with the
alias map (db.refresh_derived), so editing the map never needs a re-parse.

A re-parse only invalidates what depends on the fields that actually changed: chunks (and
their embeddings) when resumen, texto or tema differ, entity mentions when numero, expediente,
resumen, texto or firmante differ, the facts and the topic label when what they read differs. `--reparse` after a parser fix is therefore cheap for the
documents the fix does not touch.
"""
from __future__ import annotations

import sys

from pipeline import db
from pipeline.config import settings
from pipeline.config.category_aliases import canonical_departamento, canonical_tema
from pipeline.transforms.html_parser import parse_document

_PENDING_SQL = """
select d.unid, d.source_url, d.fecha_aprobacion, d.numero, d.departamento, d.tema, d.resumen,
       d.payload_path, d.payload_hash, r.id as resolucion_id
from raw_documents d
left join resoluciones r on r.unid = d.unid
where d.payload_path is not null
  {where_pending}
order by d.fecha_aprobacion, d.unid
"""
_ONLY_NEW_OR_CHANGED = "and (r.id is null or r.payload_hash is not d.payload_hash)"

_FIELDS = ("numero", "expediente", "departamento", "tema", "fecha", "resumen", "texto",
           "firmante", "source_url", "payload_hash", "departamento_norm", "tema_norm")
_CHUNK_INPUTS = ("resumen", "texto", "tema")                                  # see jobs/embed.py
_ENTITY_INPUTS = ("numero", "expediente", "resumen", "texto", "firmante")     # see jobs/entities.py
_FACT_INPUTS = ("numero", "expediente", "departamento", "tema", "resumen", "texto")     # see jobs/facts.py, jobs/classify.py


def _clean(value):
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


def _row_values(row, parsed) -> dict:
    """Parsed fields, falling back to what the daily index said about the document."""
    departamento = parsed.departamento or _clean(row["departamento"])
    tema = parsed.tema or _clean(row["tema"])
    return {
        "departamento_norm": canonical_departamento(departamento),
        "tema_norm": canonical_tema(tema),
        "numero": parsed.numero or _clean(row["numero"]),
        "expediente": parsed.expediente,
        "departamento": departamento,
        "tema": tema,
        "fecha": parsed.fecha or _clean(row["fecha_aprobacion"]),
        "resumen": parsed.resumen or _clean(row["resumen"]),
        "texto": parsed.texto,
        "firmante": parsed.firmante,
        "source_url": row["source_url"],
        "payload_hash": row["payload_hash"],
    }


def _invalidate_facts(conn, resolucion_id: int) -> None:
    """Make `reso facts` and `reso classify` pick the resolution up again. The page is the same file, so payload_hash
    does not tell them. The act keeps its row until then: the views are read meanwhile."""
    tables = {row[0] for row in conn.execute(
        "select name from sqlite_master where type = 'table' and name in ('actos', 'cls_labels')")}
    if "actos" in tables:
        conn.execute("update actos set extractor = extractor || '?' where resolucion_id = ? and extractor not like '%?'",
                     (resolucion_id,))
    if "cls_labels" in tables:
        conn.execute("delete from cls_labels where resolucion_id = ?", (resolucion_id,))


def parse_pending(conn, limit: int | None = None, reparse: bool = False) -> dict:
    """Parse pending documents. Returns the metrics dict that is stored in pipeline_runs."""
    sql = _PENDING_SQL.format(where_pending="" if reparse else _ONLY_NEW_OR_CHANGED)
    params: tuple = ()
    if limit is not None:
        sql += " limit ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()

    with db.pipeline_run(conn, "parse") as metrics:
        refreshed = db.refresh_derived(conn)
        metrics.update(candidates=len(rows), parsed=0, updated=0, failed=0,
                       null_expediente=0, null_firmante=0, index_fallbacks=0,
                       text_changed=0)
        if any(refreshed.values()):
            metrics["refreshed"] = refreshed
        errors: list[str] = []
        for row in rows:
            try:
                raw = (settings.RAW_DATA_DIR / row["payload_path"]).read_bytes()
                parsed = parse_document(raw)
                values = _row_values(row, parsed)
                if row["resolucion_id"] is None:
                    conn.execute(
                        f"insert into resoluciones (unid, {', '.join(_FIELDS)}) "
                        f"values (?, {', '.join('?' for _ in _FIELDS)})",
                        (row["unid"], *(values[f] for f in _FIELDS)),
                    )
                    metrics["parsed"] += 1
                else:
                    inputs = sorted({*_CHUNK_INPUTS, *_ENTITY_INPUTS, *_FACT_INPUTS})
                    before = conn.execute(
                        f"select {', '.join(inputs)} from resoluciones where id = ?",
                        (row["resolucion_id"],),
                    ).fetchone()
                    conn.execute(
                        f"update resoluciones set {', '.join(f + ' = ?' for f in _FIELDS)}, "
                        "parsed_at = datetime('now') where id = ?",
                        (*(values[f] for f in _FIELDS), row["resolucion_id"]),
                    )
                    # Derived rows are stale once their input changes: the entities and embed
                    # jobs pick the resolution up again when these are gone.
                    changed = {f for f in inputs if before[f] != values[f]}
                    if changed & set(_CHUNK_INPUTS):
                        conn.execute("delete from chunks where resolucion_id = ?", (row["resolucion_id"],))
                    if changed & set(_ENTITY_INPUTS):
                        conn.execute(
                            "delete from resolucion_entities where resolucion_id = ?",
                            (row["resolucion_id"],),
                        )
                        conn.execute(
                            "delete from entity_extractions where resolucion_id = ?",
                            (row["resolucion_id"],),
                        )
                    if changed & set(_FACT_INPUTS):
                        _invalidate_facts(conn, row["resolucion_id"])
                    metrics["text_changed"] += bool(changed)
                    metrics["updated"] += 1
            except Exception as exc:  # one bad document must not stop the run
                conn.rollback()
                metrics["failed"] += 1
                if len(errors) < 20:
                    errors.append(f"{row['unid']}: {exc!r}")
                print(f"parse: failed {row['unid']}: {exc!r}", file=sys.stderr)
                continue
            conn.commit()
            metrics["null_expediente"] += values["expediente"] is None
            metrics["null_firmante"] += values["firmante"] is None
            metrics["index_fallbacks"] += any(
                getattr(parsed, f) is None and values[f] is not None
                for f in ("numero", "departamento", "tema", "fecha", "resumen")
            )
        if errors:
            metrics["errors"] = errors
    return metrics


def run(args) -> int:
    conn = db.connect()
    try:
        m = parse_pending(conn, limit=args.limit, reparse=args.reparse)
    finally:
        conn.close()
    print(
        f"parse: {m['parsed']} parsed, {m['updated']} updated, {m['failed']} failed "
        f"(of {m['candidates']} candidates; null expediente {m['null_expediente']}, "
        f"null firmante {m['null_firmante']}, index fallbacks {m['index_fallbacks']}, "
        f"changed text {m['text_changed']})"
    )
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("parse", help="parse fetched raw documents into resoluciones")
    parser.add_argument("--limit", type=int, default=None, metavar="N",
                        help="process at most N documents")
    parser.add_argument("--reparse", action="store_true",
                        help="parse every fetched document again, not only new/changed ones")
    parser.set_defaults(func=run)
