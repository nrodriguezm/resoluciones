"""`reso entities`: extract entity mentions from parsed resolutions (extractor 'rules-v1').

A resolution is pending while it has no resolucion_entities row from this extractor. One that
yields no mentions at all gets a single link to a marker entity (tipo '_meta'), so it is not
picked up again on every run; readers should skip tipos starting with '_'.
"""
from __future__ import annotations

from collections import Counter

from pipeline import db
from pipeline.transforms.entity_extractor import EXTRACTOR, Mention, extract_entities

MARKER_TIPO = "_meta"
MARKER_VALOR = f"SIN-ENTIDADES:{EXTRACTOR}"
MARKER_ROL = "_sin_entidades"


def _entity_id(conn, tipo: str, valor_norm: str, nombre: str) -> int:
    """Upsert on (tipo, valor_norm), keeping the first-seen nombre."""
    conn.execute(
        "insert into entities (tipo, valor_norm, nombre) values (?, ?, ?) "
        "on conflict (tipo, valor_norm) do nothing",
        (tipo, valor_norm, nombre),
    )
    row = conn.execute(
        "select id from entities where tipo = ? and valor_norm = ?", (tipo, valor_norm)
    ).fetchone()
    return row["id"]


def store_mentions(conn, resolucion_id: int, mentions: list[Mention]) -> int:
    """Link one resolution to its mentions. Returns how many links were written."""
    if not mentions:
        mentions = [Mention(MARKER_TIPO, MARKER_VALOR, "sin entidades", MARKER_ROL, "")]
    written = 0
    for mention in mentions:
        entity_id = _entity_id(conn, mention.tipo, mention.valor_norm, mention.nombre)
        cur = conn.execute(
            "insert or ignore into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
            "values (?, ?, ?, ?, ?)",
            (resolucion_id, entity_id, mention.rol, mention.contexto, EXTRACTOR),
        )
        written += cur.rowcount
    return written


def run_entities(conn, limit: int | None = None, rebuild: bool = False) -> dict:
    with db.pipeline_run(conn, "entities") as metrics:
        if rebuild:
            conn.execute("delete from resolucion_entities where extractor = ?", (EXTRACTOR,))
            conn.execute("delete from entities where id not in (select entity_id from resolucion_entities)")
            conn.commit()
        sql = (
            "select id, numero, expediente, resumen, texto, firmante from resoluciones r "
            "where not exists (select 1 from resolucion_entities re "
            "                  where re.resolucion_id = r.id and re.extractor = ?) order by id"
        )
        params: list = [EXTRACTOR]
        if limit is not None:
            sql += " limit ?"
            params.append(limit)
        rows = conn.execute(sql, params).fetchall()
        per_tipo: Counter = Counter()
        resolutions = mentions_total = empty = 0
        for row in rows:
            mentions = extract_entities(
                row["texto"], resumen=row["resumen"], firmante=row["firmante"],
                expediente=row["expediente"], numero=row["numero"],
            )
            store_mentions(conn, row["id"], mentions)
            resolutions += 1
            mentions_total += len(mentions)
            empty += not mentions
            per_tipo.update(m.tipo for m in mentions)
            if resolutions % 200 == 0:
                conn.commit()
        conn.commit()
        metrics.update(
            extractor=EXTRACTOR, rebuild=rebuild, resolutions=resolutions, mentions=mentions_total,
            without_mentions=empty, por_tipo=dict(sorted(per_tipo.items())),
        )
    return metrics


def summary_line(m: dict) -> str:
    tipos = ", ".join(f"{tipo}={n}" for tipo, n in m["por_tipo"].items()) or "-"
    return (f"entities: {m['resolutions']} resolutions, {m['mentions']} mentions "
            f"({m['without_mentions']} without any) [{tipos}]")


def _run(args) -> int:
    conn = db.connect()
    try:
        metrics = run_entities(conn, limit=args.limit, rebuild=args.rebuild)
    finally:
        conn.close()
    print(summary_line(metrics))
    return 0


def register(subparsers):
    parser = subparsers.add_parser("entities", help="extract entity mentions from parsed resolutions")
    parser.add_argument("--limit", type=int, metavar="N", help="process at most N resolutions this run")
    parser.add_argument("--rebuild", action="store_true",
                        help=f"delete the '{EXTRACTOR}' mentions first and extract everything again")
    parser.set_defaults(func=_run)
