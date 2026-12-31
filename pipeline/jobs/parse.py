"""`reso parse`: raw HTML payloads -> rows in `resoluciones`.

Picks up every raw_documents row that has a payload and is either not parsed yet or was parsed
from a different payload (hash changed). Existing rows are UPDATEd in place so their id stays
stable for chunks/entities and the FTS triggers keep the index in sync.
"""
from __future__ import annotations

import sys

from pipeline import db
from pipeline.config import settings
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
           "firmante", "source_url", "payload_hash")


def _clean(value):
    if value is None:
        return None
    value = " ".join(str(value).split())
    return value or None


def _row_values(row, parsed) -> dict:
    """Parsed fields, falling back to what the daily index said about the document."""
    return {
        "numero": parsed.numero or _clean(row["numero"]),
        "expediente": parsed.expediente,
        "departamento": parsed.departamento or _clean(row["departamento"]),
        "tema": parsed.tema or _clean(row["tema"]),
        "fecha": parsed.fecha or _clean(row["fecha_aprobacion"]),
        "resumen": parsed.resumen or _clean(row["resumen"]),
        "texto": parsed.texto,
        "firmante": parsed.firmante,
        "source_url": row["source_url"],
        "payload_hash": row["payload_hash"],
    }


def parse_pending(conn, limit: int | None = None, reparse: bool = False) -> dict:
    """Parse pending documents. Returns the metrics dict that is stored in pipeline_runs."""
    sql = _PENDING_SQL.format(where_pending="" if reparse else _ONLY_NEW_OR_CHANGED)
    params: tuple = ()
    if limit is not None:
        sql += " limit ?"
        params = (limit,)
    rows = conn.execute(sql, params).fetchall()

    with db.pipeline_run(conn, "parse") as metrics:
        metrics.update(candidates=len(rows), parsed=0, updated=0, failed=0,
                       null_expediente=0, null_firmante=0, index_fallbacks=0)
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
                    conn.execute(
                        f"update resoluciones set {', '.join(f + ' = ?' for f in _FIELDS)}, "
                        "parsed_at = datetime('now') where id = ?",
                        (*(values[f] for f in _FIELDS), row["resolucion_id"]),
                    )
                    # Derived rows are stale once the text changes: the entities and embed
                    # jobs pick the resolution up again when these are gone.
                    conn.execute("delete from chunks where resolucion_id = ?", (row["resolucion_id"],))
                    conn.execute(
                        "delete from resolucion_entities where resolucion_id = ?",
                        (row["resolucion_id"],),
                    )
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
        f"null firmante {m['null_firmante']}, index fallbacks {m['index_fallbacks']})"
    )
    return 0


def register(subparsers) -> None:
    parser = subparsers.add_parser("parse", help="parse fetched raw documents into resoluciones")
    parser.add_argument("--limit", type=int, default=None, metavar="N",
                        help="process at most N documents")
    parser.add_argument("--reparse", action="store_true",
                        help="parse every fetched document again, not only new/changed ones")
    parser.set_defaults(func=run)
