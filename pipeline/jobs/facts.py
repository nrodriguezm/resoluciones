"""`reso facts`: structured facts per resolution (what the act is, its stage, outcome, amount,
beneficiary, case key), the building-parameter details and the traffic-fine rows.

Writes only its own tables (pipeline/sql/facts.sql): organos, actos, acto_urbanismo, acto_motivos,
multas_transito, multas_transito_docs, multas_matriculas, acto_partes, facts_meta. A resolution is pending while it has no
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
from pipeline.transforms import actores as act
from pipeline.transforms import multas_parser as mp
from pipeline.transforms.entity_extractor import norm_org

FACTS_SQL = db.SCHEMA_PATH.parent / "facts.sql"
VERSION = f"{ac.EXTRACTOR}+{mp.PARSER}"
BATCH = 100
_VIEW_RE = re.compile(r"create view if not exists (\w+)", re.I)
# Columns added to this tier's tables after their first release (additive; facts.sql has them for a new file).
_ADDED_COLUMNS = [
    ("acto_urbanismo", "regimen_altura", "text"),
    ("acto_urbanismo", "a_pagar_pct", "real"),
    ("acto_urbanismo", "a_pagar_ui", "real"),
    ("acto_urbanismo", "precio_compensatorio_2", "real"),
    ("acto_urbanismo", "a_pagar_pct_2", "real"),
    ("multas_transito", "regimen", "text"),
    ("multas_transito", "dudosa", "integer not null default 0"),
    ("actos", "accion", "text"),
    ("actos", "motivo", "text"),
    ("actos", "duplicado_de", "integer"),
    ("actos", "n_multas", "integer"),
    ("actos", "reaplica", "integer"),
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
    conn.execute("delete from acto_expropiacion where resolucion_id = ?", (resolucion_id,))
    conn.execute("delete from acto_motivos where resolucion_id = ?", (resolucion_id,))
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
        "n_personas, caso_clave, confianza, reglas, extractor, payload_hash, sin_entidades, accion, motivo, n_multas, reaplica) "
        "values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (rid, acto.organo_emisor, acto.tipo_acto, acto.subtipo, acto.etapa, acto.resultado, acto.decreto_numero,
         acto.resolucion_origen, acto.monto, acto.moneda, entity_id, acto.beneficiario_nombre, acto.beneficiario_rut,
         acto.licitacion, n_personas, acto.caso_clave, acto.confianza, ";".join(acto.reglas), VERSION,
         row["payload_hash"], 0 if has_entities else 1, acto.accion, acto.motivo, acto.n_multas,
         None if acto.reaplica is None else int(acto.reaplica)),
    )
    if acto.motivos:
        conn.executemany("insert or ignore into acto_motivos (resolucion_id, motivo) values (?, ?)",
                         [(rid, motivo) for motivo in acto.motivos])
    conn.execute(
        "insert or ignore into organos (codigo, nombre, fuente) values (?, ?, 'datos')",
        (acto.organo_emisor, (row["departamento"] or acto.organo_emisor).title()),
    )
    u = acto.urbanismo
    if u is not None:
        conn.execute(
            "insert into acto_urbanismo (resolucion_id, tipo_modificacion, altura_reglamentaria_m, altura_propuesta_m, "
            "niveles, supera_altura, padrones, precio_compensatorio, exoneracion_pct, notes, regimen_altura, "
            "a_pagar_pct, a_pagar_ui, precio_compensatorio_2, a_pagar_pct_2) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, u.tipo_modificacion, u.altura_reglamentaria_m, u.altura_propuesta_m, u.niveles,
             int(u.supera_altura), u.padrones, u.precio_compensatorio, u.exoneracion_pct, u.notes, u.regimen_altura,
             u.a_pagar_pct, u.a_pagar_ui, u.precio_compensatorio_2, u.a_pagar_pct_2),
        )
    e = acto.expropiacion
    if e is not None:
        conn.execute("insert into acto_expropiacion (resolucion_id, tramite, padrones, destino) values (?,?,?,?)",
                     (rid, e.tramite, e.padrones, e.destino))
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
    # The lifting or amendment of a closure states no reason: it takes the one of the closure it names.
    conn.execute(
        "update actos set motivo = (select c.motivo from actos c join resoluciones cr on cr.id = c.resolucion_id "
        "  where c.tipo_acto = 'clausura' and c.accion = 'clausura' and ltrim(cr.numero, '0') = actos.resolucion_origen "
        "  order by cr.id desc limit 1) "
        "where tipo_acto = 'clausura' and accion <> 'clausura' and motivo is null and resolucion_origen is not null"
    )
    # Exact copies under another document id (same numero, date, summary and text): the lowest id counts, the views
    # leave the others out. A number the source gave to two different resolutions is not a copy.
    copias = conn.execute(
        "select b.id, min(r.id) from resoluciones r join resoluciones b on b.numero = r.numero and b.id > r.id "
        "and b.fecha is r.fecha and b.resumen is r.resumen and b.texto = r.texto group by b.id").fetchall()
    actuales = dict(conn.execute("select resolucion_id, duplicado_de from actos where duplicado_de is not null"))
    nuevos = {row[0]: row[1] for row in copias}
    for rid in actuales.keys() | nuevos.keys():
        if actuales.get(rid) != nuevos.get(rid):
            conn.execute("update actos set duplicado_de = ? where resolucion_id = ?", (nuevos.get(rid), rid))
    # Acts classified before `reso entities` had seen the resolution: reprocess them on the next run.
    cur = conn.execute(
        "update actos set extractor = extractor || '?' where sin_entidades = 1 "
        "and exists (select 1 from resolucion_entities re where re.resolucion_id = actos.resolucion_id)"
    )
    conn.commit()
    return {"casos_unidos": casos, "reintentar_entidades": cur.rowcount, "duplicados": len(nuevos)}


_MATRICULAS_FIRMA_SQL = """
select m.resolucion_id, m.filas, m.extractor, r.fecha, r.payload_hash, a.duplicado_de
from multas_transito_docs m join resoluciones r on r.id = m.resolucion_id
left join actos a on a.resolucion_id = m.resolucion_id order by 1
"""
_MATRICULAS_SQL = """
insert into multas_matriculas (matricula, n_multas, n_resoluciones, total_ur, n_sin_monto, primera_fecha, ultima_fecha,
                               categorias, puesto)
with lista as materialized (
  select r.id, r.fecha from multas_transito_docs d join resoluciones r on r.id = d.resolucion_id
  left join actos a on a.resolucion_id = d.resolucion_id where a.duplicado_de is null
), por_categoria as materialized (
  select matricula, categoria from multas_transito where resolucion_id in (select id from lista) group by 1, 2
), categorias as materialized (
  select matricula, group_concat(categoria) as categorias
  from (select matricula, categoria from por_categoria order by 1, 2) group by 1
), total as (
  select m.matricula, count(*) as n, count(distinct m.resolucion_id) as n_res, round(sum(m.monto_ur), 2) as ur,
         sum(m.monto_ur is null) as sin_monto, min(l.fecha) as primera, max(l.fecha) as ultima
  from multas_transito m join lista l on l.id = m.resolucion_id
  where m.matricula <> 'SINMATRICULA' group by 1
)
select t.matricula, t.n, t.n_res, t.ur, t.sin_monto, t.primera, t.ultima, c.categorias, rank() over (order by t.n desc)
from total t join categorias c on c.matricula = t.matricula
"""


def refresh_matriculas(conn, force: bool = False) -> int | None:
    """Count multas_matriculas again when the fine lists are not the ones it was counted from. -> rows, or None.

    The signature has every list with its rows, version, date, page and copy mark, so a list added, re-read, deleted or
    found to be a copy changes it. Table and signature are written in one transaction: a reader sees the old count or
    the new one, and a run that dies half way leaves the old signature."""
    conn.commit()
    conn.execute("begin immediate")          # the lists that are signed are the lists that are counted
    firma = hashlib.sha256(_MATRICULAS_SQL.encode())
    for row in conn.execute(_MATRICULAS_FIRMA_SQL):
        firma.update(repr(tuple(row)).encode())
    digest = firma.hexdigest()
    row = conn.execute("select value from facts_meta where key = 'matriculas_sha'").fetchone()
    if row is not None and row[0] == digest and not force:
        conn.rollback()
        return None
    try:
        conn.execute("delete from multas_matriculas")
        n = conn.execute(_MATRICULAS_SQL).rowcount
        conn.execute("insert or replace into facts_meta (key, value) values ('matriculas_sha', ?)", (digest,))
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return n


_PARTES_SQL = """
select a.resolucion_id, a.tipo_acto, a.subtipo, a.beneficiario_entity_id, a.beneficiario_rut, r.resumen,
       be.valor_norm
from actos a join resoluciones r on r.id = a.resolucion_id
left join entities be on be.id = a.beneficiario_entity_id
where a.tipo_acto <> 'multas_transito_lote'
"""
# Organizations of the resolutions whose act has no usable beneficiary (for the 'resumen' rule).
_ORGS_SIN_PARTE_SQL = """
select a.resolucion_id, e.id, e.valor_norm
from actos a join resolucion_entities re on re.resolucion_id = a.resolucion_id
join entities e on e.id = re.entity_id and e.tipo = 'organizacion'
left join entities be on be.id = a.beneficiario_entity_id
where a.tipo_acto in ({tipos}) and (a.beneficiario_entity_id is null or be.valor_norm in ({solo}))
group by a.resolucion_id, e.id
"""
_CESIONARIOS_SQL = """
select a.resolucion_id, re.entity_id
from actos a join resolucion_entities re on re.resolucion_id = a.resolucion_id and re.rol = 'proveedor'
join entities e on e.id = re.entity_id and e.tipo = 'organizacion'
where a.tipo_acto = 'convenio' and a.subtipo = 'cesion_creditos'
group by a.resolucion_id, re.entity_id order by a.resolucion_id, re.entity_id
"""


def build_partes(conn) -> tuple[dict[tuple[int, int], tuple[str, str, int]], Counter]:
    """(resolucion_id, entity_id) -> (rol, fuente, principal) for every act, and how each was linked.

    The party of an act is, in this order: the beneficiary entity the classifier chose ('beneficiario'),
    unless it is the tax office and the summary does not name it; the RUT entity of beneficiario_rut when
    no name was linked ('rut'); the one organization of the resolution that the summary names ('resumen').
    The last two only for the kinds of act where they were measured to work (transforms/actores.py).
    A cesión de créditos also gets its assignee ('proveedor' role in the entities) as 'cesionario'.
    Traffic-fine lists are skipped: a plate is never linked to an actor.
    """
    actor_of = dict(conn.execute("select entity_id, actor_id from actor_entities"))
    rut_entity = dict(conn.execute("select valor_norm, id from entities where tipo = 'rut'"))
    orgs: dict[int, list[tuple[int, str]]] = {}
    sql = _ORGS_SIN_PARTE_SQL.format(tipos=",".join("?" * len(act.RESUMEN_TIPOS)),
                                     solo=",".join("?" * len(act.SOLO_SI_EN_RESUMEN)))
    for rid, entity_id, valor in conn.execute(sql, (*sorted(act.RESUMEN_TIPOS), *sorted(act.SOLO_SI_EN_RESUMEN))):
        orgs.setdefault(rid, []).append((entity_id, valor))
    wanted: dict[tuple[int, int], tuple[str, str, int]] = {}
    principal_actor: dict[int, int] = {}
    how: Counter = Counter()
    for rid, tipo, _subtipo, entity_id, rut, resumen, valor in conn.execute(_PARTES_SQL):
        rol = act.ROL_POR_TIPO.get(tipo, "interesado")
        fuente = None
        resumen_flat = None
        if entity_id is not None:
            if valor in act.SOLO_SI_EN_RESUMEN:
                resumen_flat = f" {norm_org(resumen or '')} "
                if not act.named_in(resumen_flat, valor):
                    entity_id = None
                    how["descartado_no_nombrado"] += 1
            if entity_id is not None:
                fuente = "beneficiario"
        if entity_id is None and tipo in act.RUT_UNICO_TIPOS and rut and rut in rut_entity:
            entity_id, fuente = rut_entity[rut], "rut"
        if entity_id is None and tipo in act.RESUMEN_TIPOS and rid in orgs:
            if resumen_flat is None:
                resumen_flat = f" {norm_org(resumen or '')} "
            named: dict[int, int] = {}           # actor -> one of its entities, for the organizations named
            for org_id, org_valor in orgs[rid]:
                if org_valor not in act.NO_PARTE and " " in org_valor and act.named_in(resumen_flat, org_valor):
                    named.setdefault(actor_of.get(org_id, org_id), org_id)
            if len(named) == 1:
                entity_id, fuente = next(iter(named.values())), "resumen"
        if entity_id is None:
            how["sin_parte"] += 1
            continue
        wanted[(rid, entity_id)] = (rol, fuente, 1)
        principal_actor[rid] = actor_of.get(entity_id, entity_id)
        how[fuente] += 1
    seen: set[tuple[int, int]] = set()
    for rid, entity_id in conn.execute(_CESIONARIOS_SQL):
        actor = actor_of.get(entity_id, entity_id)
        if principal_actor.get(rid) in (None, actor) or (rid, actor) in seen or (rid, entity_id) in wanted:
            continue
        seen.add((rid, actor))
        wanted[(rid, entity_id)] = ("cesionario", "proveedor", 0)
        how["cesionario"] += 1
    return wanted, how


def link_partes(conn) -> dict:
    """Bring acto_partes in line with build_partes. Idempotent; written as a diff in small batches."""
    wanted, how = build_partes(conn)
    current = {
        (row[0], row[1]): (row[2], row[3], row[4])
        for row in conn.execute("select resolucion_id, entity_id, rol, fuente, principal from acto_partes")
    }
    stale = [key for key in current if key not in wanted]
    changed = [(*key, *row) for key, row in wanted.items() if current.get(key) != row]
    for start in range(0, len(stale), BATCH):        # first: frees the one-principal-per-act slot
        conn.executemany("delete from acto_partes where resolucion_id = ? and entity_id = ?", stale[start:start + BATCH])
        conn.commit()
    for start in range(0, len(changed), BATCH):
        conn.executemany(
            "insert into acto_partes (resolucion_id, entity_id, rol, fuente, principal) values (?, ?, ?, ?, ?) "
            "on conflict (resolucion_id, entity_id) do update set rol = excluded.rol, fuente = excluded.fuente, "
            "principal = excluded.principal", changed[start:start + BATCH])
        conn.commit()
    return {"partes": len(wanted), "partes_escritas": len(changed), "partes_borradas": len(stale),
            "partes_por_fuente": dict(how.most_common())}


def run_facts(conn, limit: int | None = None, rebuild: bool = False) -> dict:
    ensure_schema(conn)
    refresh_matriculas(conn)        # before the long pass: a database that did not have the table yet fills it first
    with db.pipeline_run(conn, "facts") as metrics:
        started = time.monotonic()
        if rebuild:
            for table in ("multas_transito", "multas_transito_docs", "acto_urbanismo", "acto_expropiacion", "acto_motivos", "actos"):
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
        linked.update(link_partes(conn))
        linked["matriculas"] = refresh_matriculas(conn, force=rebuild)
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
            f"({m['multas_docs_incompletos']} incomplete), {m['casos_unidos']} cases linked, "
            f"{m['partes']} act parties ({m['partes_escritas']} written)")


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
