"""`reso entities`: extract entity mentions from parsed resolutions (extractor 'rules-v1').

`entity_extractions` records every resolution the extractor has processed, with how many
mentions it found (0 included) and the payload_hash of the document at that moment. A
resolution is pending while it has no such row, or when resoluciones.payload_hash no longer
matches it; in the second case its old mentions are replaced.

Databases written before that table existed marked a resolution without mentions with a link
to a marker entity (tipo '_meta'); `migrate_extractions` turns those databases into the new
form on the first run and removes the marker.
"""
from __future__ import annotations

from collections import Counter

from pipeline import db
from pipeline.transforms.entity_extractor import EXTRACTOR, Mention, extract_entities
from pipeline.transforms.normalize import norm

# Legacy marker of "processed, nothing found". Only read by the migration.
MARKER_TIPO = "_meta"
MARKER_ROL = "_sin_entidades"
BATCH = 200


def _entity_id(conn, tipo: str, valor_norm: str, nombre: str) -> int:
    """Upsert on (tipo, valor_norm), keeping the first-seen nombre."""
    conn.execute(
        "insert into entities (tipo, valor_norm, nombre, nombre_norm) values (?, ?, ?, ?) "
        "on conflict (tipo, valor_norm) do nothing",
        (tipo, valor_norm, nombre, norm(nombre)),
    )
    row = conn.execute(
        "select id from entities where tipo = ? and valor_norm = ?", (tipo, valor_norm)
    ).fetchone()
    return row["id"]


def store_mentions(conn, resolucion_id: int, mentions: list[Mention],
                   payload_hash: str | None = None) -> int:
    """Replace one resolution's mentions from this extractor and record the extraction.

    Returns how many links were written. Entities left without any link by the replacement
    are removed.
    """
    old_ids = [
        row[0] for row in conn.execute(
            "select distinct entity_id from resolucion_entities where resolucion_id = ? and extractor = ?",
            (resolucion_id, EXTRACTOR),
        )
    ]
    if old_ids:
        conn.execute(
            "delete from resolucion_entities where resolucion_id = ? and extractor = ?",
            (resolucion_id, EXTRACTOR),
        )
    written = 0
    for mention in mentions:
        entity_id = _entity_id(conn, mention.tipo, mention.valor_norm, mention.nombre)
        cur = conn.execute(
            "insert or ignore into resolucion_entities (resolucion_id, entity_id, rol, contexto, extractor) "
            "values (?, ?, ?, ?, ?)",
            (resolucion_id, entity_id, mention.rol, mention.contexto, EXTRACTOR),
        )
        written += cur.rowcount
    for start in range(0, len(old_ids), 500):
        part = old_ids[start:start + 500]
        conn.execute(
            f"delete from entities where id in ({','.join('?' * len(part))}) "
            "and not exists (select 1 from resolucion_entities re where re.entity_id = entities.id)",
            part,
        )
    conn.execute(
        "insert into entity_extractions (resolucion_id, extractor, extracted_at, mentions, payload_hash) "
        "values (?, ?, datetime('now'), ?, ?) "
        "on conflict (resolucion_id, extractor) do update set extracted_at = excluded.extracted_at, "
        "mentions = excluded.mentions, payload_hash = excluded.payload_hash",
        (resolucion_id, EXTRACTOR, written, payload_hash),
    )
    return written


def migrate_extractions(conn, batch: int = 500) -> dict:
    """Move a database from the '_meta' marker to entity_extractions. Idempotent.

    Every resolution that already has links from an extractor gets its tracking row (in
    batches, so other jobs keep writing), then the marker links and the marker entity go.
    The bulk step only runs while the table is empty: afterwards the jobs maintain it. If it
    is interrupted, the resolutions it did not reach are simply extracted again.
    """
    out = {"tracked": 0, "marker_links_removed": 0}
    has_rows = conn.execute("select exists(select 1 from entity_extractions)").fetchone()[0]
    has_links = conn.execute("select exists(select 1 from resolucion_entities)").fetchone()[0]
    if not has_rows and has_links:
        top = conn.execute("select coalesce(max(id), 0) from resoluciones").fetchone()[0]
        for low in range(0, top, batch):
            cur = conn.execute(
                "insert or ignore into entity_extractions "
                "(resolucion_id, extractor, extracted_at, mentions, payload_hash) "
                "select re.resolucion_id, re.extractor, datetime('now'), "
                "sum(re.rol <> ?), r.payload_hash "
                "from resolucion_entities re join resoluciones r on r.id = re.resolucion_id "
                "where re.resolucion_id > ? and re.resolucion_id <= ? "
                "group by re.resolucion_id, re.extractor",
                (MARKER_ROL, low, low + batch),
            )
            out["tracked"] += cur.rowcount
            conn.commit()
    while True:
        cur = conn.execute(
            "delete from resolucion_entities where rowid in ("
            "select rowid from resolucion_entities where rol = ? limit ?)",
            (MARKER_ROL, batch),
        )
        conn.commit()
        out["marker_links_removed"] += cur.rowcount
        if cur.rowcount < batch:
            break
    conn.execute(
        "delete from entities where tipo = ? "
        "and not exists (select 1 from resolucion_entities re where re.entity_id = entities.id)",
        (MARKER_TIPO,),
    )
    conn.commit()
    return out


def pending_ids(conn, limit: int | None = None) -> list[int]:
    """Resolutions never processed by this extractor, or changed since (payload_hash)."""
    sql = (
        "select r.id from resoluciones r "
        "left join entity_extractions x on x.resolucion_id = r.id and x.extractor = ? "
        "where x.resolucion_id is null or x.payload_hash is not r.payload_hash order by r.id"
    )
    params: list = [EXTRACTOR]
    if limit is not None:
        sql += " limit ?"
        params.append(limit)
    return [row[0] for row in conn.execute(sql, params)]


def changed_ids(conn) -> list[int]:
    """Resolutions whose stored mentions differ from what the extractor finds now (after a rule fix).

    Reads and extracts everything, writes nothing: the caller re-stores only these, so the entities
    of every other resolution keep their ids (and their aliases, actors and act parties).
    """
    stored: dict[int, set] = {}
    for rid, tipo, valor, rol in conn.execute(
            "select re.resolucion_id, e.tipo, e.valor_norm, re.rol from resolucion_entities re "
            "join entities e on e.id = re.entity_id where re.extractor = ?", (EXTRACTOR,)):
        stored.setdefault(rid, set()).add((tipo, valor, rol))
    ids = [row[0] for row in conn.execute(
        "select resolucion_id from entity_extractions where extractor = ? order by 1", (EXTRACTOR,))]
    changed = []
    for rid in ids:
        row = conn.execute(
            "select texto, resumen, firmante, expediente, numero from resoluciones where id = ?", (rid,)).fetchone()
        if row is None:
            continue
        mentions = extract_entities(row["texto"], resumen=row["resumen"], firmante=row["firmante"],
                                    expediente=row["expediente"], numero=row["numero"])
        if {(m.tipo, m.valor_norm, m.rol) for m in mentions} != stored.get(rid, set()):
            changed.append(rid)
    return changed


def run_entities(conn, limit: int | None = None, rebuild: bool = False, recheck: bool = False) -> dict:
    with db.pipeline_run(conn, "entities") as metrics:
        migrated = migrate_extractions(conn)
        refreshed = db.refresh_derived(conn)
        rechecked = None
        if recheck and not rebuild:
            rechecked = changed_ids(conn)
            for start in range(0, len(rechecked), BATCH):      # pending again: the loop below re-extracts them
                part = rechecked[start:start + BATCH]
                conn.execute(
                    f"update entity_extractions set payload_hash = 'recheck' where extractor = ? "
                    f"and resolucion_id in ({','.join('?' * len(part))})", (EXTRACTOR, *part))
                conn.commit()
        if rebuild:
            conn.execute("delete from resolucion_entities where extractor = ?", (EXTRACTOR,))
            conn.execute("delete from entity_extractions where extractor = ?", (EXTRACTOR,))
            conn.execute("delete from entities where id not in (select entity_id from resolucion_entities)")
            conn.commit()
        per_tipo: Counter = Counter()
        resolutions = mentions_total = empty = reprocessed = 0
        for resolucion_id in pending_ids(conn, limit):
            row = conn.execute(
                "select r.id, r.numero, r.expediente, r.resumen, r.texto, r.firmante, r.payload_hash, "
                "exists(select 1 from entity_extractions x where x.resolucion_id = r.id "
                "       and x.extractor = ?) as seen "
                "from resoluciones r where r.id = ?",
                (EXTRACTOR, resolucion_id),
            ).fetchone()
            if row is None:
                continue
            mentions = extract_entities(
                row["texto"], resumen=row["resumen"], firmante=row["firmante"],
                expediente=row["expediente"], numero=row["numero"],
            )
            store_mentions(conn, row["id"], mentions, row["payload_hash"])
            resolutions += 1
            reprocessed += row["seen"]
            mentions_total += len(mentions)
            empty += not mentions
            per_tipo.update(m.tipo for m in mentions)
            if resolutions % BATCH == 0:
                conn.commit()
        conn.commit()
        metrics.update(
            extractor=EXTRACTOR, rebuild=rebuild, resolutions=resolutions, mentions=mentions_total,
            without_mentions=empty, reprocessed=reprocessed, por_tipo=dict(sorted(per_tipo.items())),
        )
        if rechecked is not None:
            metrics["rechecked_changed"] = len(rechecked)
        if any(migrated.values()):
            metrics["migrated"] = migrated
        if any(refreshed.values()):
            metrics["refreshed"] = refreshed
    return metrics


def summary_line(m: dict) -> str:
    tipos = ", ".join(f"{tipo}={n}" for tipo, n in m["por_tipo"].items()) or "-"
    return (f"entities: {m['resolutions']} resolutions, {m['mentions']} mentions "
            f"({m['without_mentions']} without any) [{tipos}]")


def _run(args) -> int:
    conn = db.connect()
    try:
        metrics = run_entities(conn, limit=args.limit, rebuild=args.rebuild, recheck=args.recheck)
    finally:
        conn.close()
    print(summary_line(metrics))
    return 0


def register(subparsers):
    parser = subparsers.add_parser("entities", help="extract entity mentions from parsed resolutions")
    parser.add_argument("--limit", type=int, metavar="N", help="process at most N resolutions this run")
    parser.add_argument("--rebuild", action="store_true",
                        help=f"delete the '{EXTRACTOR}' mentions first and extract everything again")
    parser.add_argument("--recheck", action="store_true",
                        help="after a rule fix: extract everything again in memory and re-store only the "
                             "resolutions whose mentions changed (entity ids of the rest are kept)")
    parser.set_defaults(func=_run)
