"""`reso facts`: structured facts per resolution (what the act is, its stage, outcome, amount,
beneficiary, case key), the building-parameter details and the traffic-fine rows.

Writes only its own tables (pipeline/sql/facts.sql): organos, actos, acto_urbanismo,
multas_transito, multas_transito_docs, facts_meta. A resolution is pending while it has no
`actos` row written by the current extractor version from its current payload, so new
resolutions, re-parsed ones and a version bump are all picked up by the next run.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from collections import Counter

from pipeline import db
from pipeline.transforms import acto_classifier as ac
from pipeline.transforms import multas_parser as mp

FACTS_SQL = db.SCHEMA_PATH.parent / "facts.sql"
VERSION = f"{ac.EXTRACTOR}+{mp.PARSER}"
BATCH = 100
_VIEW_RE = re.compile(r"create view if not exists (\w+)", re.I)
# Columns added to this tier's tables after their first release (additive; facts.sql has them for a new file).
_ADDED_COLUMNS = [
    ("acto_urbanismo", "regimen_altura", "text"),
    ("multas_transito", "regimen", "text"),
    ("multas_transito", "dudosa", "integer not null default 0"),
]


def ensure_schema(conn) -> None:
    """Create the tables, seed the office lookup and (re)create the views when their SQL changed."""
    sql = FACTS_SQL.read_text()
    conn.executescript(sql)
    for table, column, decl in _ADDED_COLUMNS:          # before the views that read them are (re)created
        if column not in {row[1] for row in conn.execute(f"pragma table_info({table})")}:
            try:
                conn.execute(f"alter table {table} add column {column} {decl}")
            except sqlite3.OperationalError as exc:      # another process added it meanwhile
                if "duplicate column" not in str(exc).lower():
                    raise
    conn.executemany(
        "insert or ignore into organos (codigo, nombre, fuente) values (?, ?, 'catalogo')", ac.ORGANOS.items()
    )
    views = _VIEW_RE.findall(sql)
    digest = hashlib.sha256(sql[sql.index("create view"):].encode()).hexdigest()
    row = conn.execute("select value from facts_meta where key = 'views_sha'").fetchone()
    if row is None or row[0] != digest:
        script = "begin;\n" + "".join(f"drop view if exists {name};\n" for name in views)
        script += "\n".join(
            "create view" + part.split(";")[0] + ";" for part in sql.split("create view")[1:]
        )
        script += "\ninsert or replace into facts_meta (key, value) values ('views_sha', '%s');\ncommit;" % digest
        conn.executescript(script)
    conn.commit()


def _entity_id(conn, key) -> int | None:
    if not key:
        return None
    row = conn.execute("select id from entities where tipo = ? and valor_norm = ?", key).fetchone()
    return row[0] if row else None


def _delete(conn, resolucion_id: int) -> None:
    conn.execute("delete from multas_transito where resolucion_id = ?", (resolucion_id,))
    conn.execute("delete from multas_transito_docs where resolucion_id = ?", (resolucion_id,))
    conn.execute("delete from acto_urbanismo where resolucion_id = ?", (resolucion_id,))
    conn.execute("delete from actos where resolucion_id = ?", (resolucion_id,))


def store(conn, row, acto: ac.Acto, multas: mp.MultasDoc | None) -> None:
    """Replace everything this tier holds about one resolution."""
    rid = row["id"]
    _delete(conn, rid)
    has_entities = conn.execute(
        "select exists(select 1 from resolucion_entities where resolucion_id = ?)", (rid,)
    ).fetchone()[0]
    entity_id = _entity_id(conn, acto.beneficiario_key)
    n_personas = acto.n_personas
    if acto.tipo_acto in ac._STAFF_TIPOS and has_entities:
        nomina = conn.execute(
            "select count(distinct re.entity_id) from resolucion_entities re join entities e on e.id = re.entity_id "
            "where re.resolucion_id = ? and re.rol = 'nomina' and e.tipo = 'persona'", (rid,)
        ).fetchone()[0]
        if nomina:
            n_personas = max(nomina, n_personas or 0)
    conn.execute(
        "insert into actos (resolucion_id, organo_emisor, tipo_acto, subtipo, etapa, resultado, decreto_numero, "
        "resolucion_origen, monto, moneda, beneficiario_entity_id, beneficiario_nombre, beneficiario_rut, licitacion, "
        "n_personas, caso_clave, confianza, reglas, extractor, payload_hash, sin_entidades) "
        "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, acto.organo_emisor, acto.tipo_acto, acto.subtipo, acto.etapa, acto.resultado, acto.decreto_numero,
         acto.resolucion_origen, acto.monto, acto.moneda, entity_id, acto.beneficiario_nombre, acto.beneficiario_rut,
         acto.licitacion, n_personas, acto.caso_clave, acto.confianza, ";".join(acto.reglas), VERSION,
         row["payload_hash"], 0 if has_entities else 1),
    )
    conn.execute(
        "insert or ignore into organos (codigo, nombre, fuente) values (?, ?, 'datos')",
        (acto.organo_emisor, (row["departamento"] or acto.organo_emisor).title()),
    )
    u = acto.urbanismo
    if u is not None:
        conn.execute(
            "insert into acto_urbanismo (resolucion_id, tipo_modificacion, altura_reglamentaria_m, altura_propuesta_m, "
            "niveles, supera_altura, padrones, precio_compensatorio, exoneracion_pct, notes, regimen_altura) "
            "values (?,?,?,?,?,?,?,?,?,?,?)",
            (rid, u.tipo_modificacion, u.altura_reglamentaria_m, u.altura_propuesta_m, u.niveles,
             int(u.supera_altura), u.padrones, u.precio_compensatorio, u.exoneracion_pct, u.notes, u.regimen_altura),
        )
    if multas is not None:
        conn.executemany(
            "insert into multas_transito (resolucion_id, fila, matricula, matricula_raw, forma, articulo, descripcion, "
            "categoria, banda_velocidad, monto_ur, descargos, reparada, raw_line, regimen, dudosa) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [(rid, r.fila, r.matricula, r.matricula_raw, r.forma, r.articulo, r.descripcion, r.categoria,
              r.banda_velocidad, r.monto_ur, r.descargos, int(r.reparada), r.raw_line, r.regimen, int(r.dudosa))
             for r in multas.rows],
        )
        conn.execute(
            "insert into multas_transito_docs (resolucion_id, layout, lote, lineas_tabla, filas, fila_max, "
            "filas_duplicadas, lineas_no_fila, filas_reparadas, filas_dudosas, total_declarado, completo, extractor) "
            "values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, multas.layout, multas.lote, multas.lineas_tabla, multas.filas, multas.fila_max,
             multas.filas_duplicadas, multas.lineas_no_fila, multas.filas_reparadas, multas.filas_dudosas,
             multas.total_declarado, int(multas.completo), VERSION),
        )


def link(conn) -> dict:
    """Passes that need more than one resolution. Idempotent; touch only `actos`."""
    # A promulgation names the resolution that sent the project to the Junta. When both are here and
    # their expedientes differ, the promulgation joins the project's case so the case counts once.
    cur = conn.execute(
        "update actos set caso_clave = (select p.caso_clave from actos p join resoluciones pr on pr.id = p.resolucion_id "
        "  where p.etapa = 'proyecto_decreto' and ltrim(pr.numero, '0') = actos.resolucion_origen limit 1) "
        "where etapa = 'promulgacion' and resolucion_origen is not null and exists ("
        "  select 1 from actos p join resoluciones pr on pr.id = p.resolucion_id "
        "  where p.etapa = 'proyecto_decreto' and ltrim(pr.numero, '0') = actos.resolucion_origen "
        "    and p.caso_clave <> actos.caso_clave)"
    )
    casos = cur.rowcount
    # Acts classified before `reso entities` had seen the resolution: reprocess them on the next run.
    cur = conn.execute(
        "update actos set extractor = extractor || '?' where sin_entidades = 1 "
        "and exists (select 1 from resolucion_entities re where re.resolucion_id = actos.resolucion_id)"
    )
    conn.commit()
    return {"casos_unidos": casos, "reintentar_entidades": cur.rowcount}


def run_facts(conn, limit: int | None = None, rebuild: bool = False) -> dict:
    ensure_schema(conn)
    with db.pipeline_run(conn, "facts") as metrics:
        started = time.monotonic()
        if rebuild:
            for table in ("multas_transito", "multas_transito_docs", "acto_urbanismo", "actos"):
                conn.execute(f"delete from {table}")
            conn.commit()
        sql = (
            "select r.id from resoluciones r left join actos a on a.resolucion_id = r.id "
            "where a.resolucion_id is null or a.extractor <> ? or a.payload_hash is not r.payload_hash order by r.id"
        )
        params: list = [VERSION]
        if limit is not None:
            sql += " limit ?"
            params.append(limit)
        ids = [row[0] for row in conn.execute(sql, params)]
        per_tipo: Counter = Counter()
        fines = docs = incomplete = 0
        for n, rid in enumerate(ids, 1):
            row = conn.execute(
                "select id, numero, expediente, departamento, tema, resumen, texto, payload_hash "
                "from resoluciones where id = ?", (rid,)
            ).fetchone()
            if row is None:
                continue
            multas = mp.parse_multas(row["texto"], row["resumen"])
            acto = ac.classify(
                numero=row["numero"], resumen=row["resumen"], texto=row["texto"], tema=row["tema"],
                expediente=row["expediente"], has_fines_table=multas is not None and multas.filas > 0,
            )
            store(conn, row, acto, multas if multas is not None and multas.filas > 0 else None)
            per_tipo[acto.tipo_acto] += 1
            if multas is not None and multas.filas > 0:
                docs += 1
                fines += multas.filas
                incomplete += not multas.completo
            if n % BATCH == 0 or multas is not None:
                conn.commit()
        conn.commit()
        linked = link(conn)
        metrics.update(
            extractor=VERSION, rebuild=rebuild, resolutions=len(ids), por_tipo=dict(per_tipo.most_common()),
            multas_docs=docs, multas_filas=fines, multas_docs_incompletos=incomplete,
            seconds=round(time.monotonic() - started, 2), **linked,
        )
    return metrics


def summary_line(m: dict) -> str:
    tipos = ", ".join(f"{tipo}={n}" for tipo, n in list(m["por_tipo"].items())[:8]) or "-"
    return (f"facts: {m['resolutions']} resolutions in {m['seconds']}s [{tipos}], "
            f"{m['multas_filas']} traffic-fine rows in {m['multas_docs']} lists "
            f"({m['multas_docs_incompletos']} incomplete), {m['casos_unidos']} cases linked")


def _run(args) -> int:
    conn = db.connect()
    try:
        metrics = run_facts(conn, limit=args.limit, rebuild=args.rebuild)
    finally:
        conn.close()
    print(summary_line(metrics))
    return 0


def register(subparsers):
    parser = subparsers.add_parser("facts", help="classify each resolution and extract structured facts")
    parser.add_argument("--limit", type=int, metavar="N", help="process at most N resolutions this run")
    parser.add_argument("--rebuild", action="store_true",
                        help="delete this tier's rows first and extract everything again")
    parser.set_defaults(func=_run)
