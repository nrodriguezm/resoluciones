"""`reso search | topics | entity | related | stats`: read-only views over the local DB."""
import datetime as dt
import json
import sys

from pipeline import db
from pipeline.search import query as q


def _dump(data) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2))


def _line(r: dict) -> str:
    topic = " / ".join(part for part in (r.get("departamento"), r.get("tema")) if part)
    return f"{r.get('numero') or '-'}  {r.get('fecha') or '-'}  {topic}  (id {r['id']})"


def _cmd_search(args) -> int:
    conn = db.connect()
    try:
        results = q.search(
            conn, args.query, departamento=args.depto, tema=args.tema, entity=args.entity,
            date_from=args.date_from, date_to=args.date_to, limit=args.limit, mode=args.mode,
        )
    finally:
        conn.close()
    if args.json:
        _dump([r.to_dict() for r in results])
        return 0
    if not results:
        print("sin resultados")
        return 0
    for i, r in enumerate(results, start=1):
        d = r.to_dict()
        via = "+".join(r.matched)
        print(f"{i:>2}. {_line(d)}  score {r.score:.4f} [{via}]")
        if r.resumen:
            print(f"    {q._trim(r.resumen, 200)}")
        print(f"    > {r.snippet}")
        if r.source_url:
            print(f"    {r.source_url}")
    return 0


def _cmd_topics(args) -> int:
    conn = db.connect()
    try:
        rows = q.topics(conn, departamento=args.depto)
    finally:
        conn.close()
    if args.json:
        _dump(rows)
        return 0
    current = object()
    for row in rows:
        if row["departamento"] != current:
            current = row["departamento"]
            total = sum(r["resoluciones"] for r in rows if r["departamento"] == current)
            print(f"{current or '(sin departamento)'}  [{total}]")
        print(f"  {row['resoluciones']:>6}  {row['tema'] or '(sin tema)'}")
    if not rows:
        print("sin resultados")
    return 0


def _cmd_entity(args) -> int:
    if args.id is None and not args.text:
        print("entity: give TEXT or --id N", file=sys.stderr)
        return 2
    conn = db.connect()
    try:
        matches = []
        if args.id is None:
            matches = q.find_entities(conn, args.text, tipo=args.tipo, limit=args.limit)
        entity_id = args.id if args.id is not None else (matches[0]["id"] if len(matches) == 1 else None)
        detail = None
        if entity_id is not None:
            entity = q.get_entity(conn, entity_id)
            if entity is None:
                print(f"entity: no entity with id {entity_id}", file=sys.stderr)
                return 1
            detail = {
                "entity": entity,
                "resoluciones": q.entity_resolutions(conn, entity_id, limit=args.limit),
                "relacionadas": q.related_entities(conn, entity_id, limit=args.limit),
            }
    finally:
        conn.close()
    if args.json:
        _dump(detail if detail is not None else matches)
        return 0
    if detail is None:
        if not matches:
            print("sin resultados")
        for m in matches:
            print(f"{m['id']:>7}  {m['tipo']:<13} {m['nombre']}  [{m['resoluciones']} resoluciones]")
        if len(matches) > 1:
            print("(varias coincidencias: usar --id N para ver una)")
        return 0
    e = detail["entity"]
    print(f"{e['tipo']}: {e['nombre']}  (id {e['id']}, {e['resoluciones']} resoluciones)")
    if e.get("variantes"):
        print("También como: " + "; ".join(f"{v['nombre']} (id {v['id']}, {v['metodo']})" for v in e["variantes"]))
    print("Resoluciones:")
    for r in detail["resoluciones"]:
        print(f"  {_line(r)}  rol: {r['rol'] or '-'}")
        if r.get("resumen"):
            print(f"      {q._trim(r['resumen'], 200)}")
        if r.get("contexto"):
            print(f"      > {r['contexto']}")
    print("Entidades relacionadas:")
    for rel in detail["relacionadas"]:
        print(f"  {rel['compartidas']:>4}/{rel['resoluciones']:<5} x{rel['lift']:<7g} {rel['tipo']:<13} {rel['nombre']}  (id {rel['id']})")
    if not detail["relacionadas"]:
        print("  (ninguna)")
    return 0


def _cmd_related(args) -> int:
    conn = db.connect()
    try:
        source = q.find_resolucion(conn, args.target)
        if source is None:
            print(f"related: no resolution with numero or id {args.target!r}", file=sys.stderr)
            return 1
        results = q.related_resolutions(conn, source["id"], limit=args.limit)
    finally:
        conn.close()
    if args.json:
        _dump({"resolucion": source, "relacionadas": results})
        return 0
    print(f"Relacionadas con {_line(source)}")
    if source.get("resumen"):
        print(f"    {q._trim(source['resumen'], 200)}")
    for i, r in enumerate(results, start=1):
        print(f"{i:>2}. {_line(r)}  score {r['score']:.3f}")
        if r.get("resumen"):
            print(f"    {q._trim(r['resumen'], 200)}")
        reasons = [f"{e['tipo']} {e['nombre']} ({e['vinculo']})" for e in r["why"]["shared_entities"][:6]]
        if r["why"]["similarity"] is not None:
            reasons.append(f"similitud {r['why']['similarity']:.2f}")
        print(f"    por: {'; '.join(reasons)}")
    if not results:
        print("sin resultados")
    return 0


def _cmd_stats(args) -> int:
    conn = db.connect()
    try:
        data = q.stats(conn)
    finally:
        conn.close()
    if args.json:
        _dump(data)
        return 0
    for table, count in data["tables"].items():
        print(f"{table:<22}{count:>10}")
    print(f"fechas: {data['fecha_desde'] or '-'} a {data['fecha_hasta'] or '-'}")
    if data["entities_por_tipo"]:
        print("entidades: " + ", ".join(f"{t} {n}" for t, n in data["entities_por_tipo"].items()))
    print("últimas corridas:")
    for run in data["pipeline_runs"]:
        metrics = (run["metrics"] or "")[:110]
        print(f"  {run['started_at']}  {run['job_name']:<10} {run['status'] or 'en curso':<6} {metrics}")
    return 0


def _iso_date(value: str) -> str:
    return dt.date.fromisoformat(value).isoformat()


def register(subparsers) -> None:
    p = subparsers.add_parser("search", help="search resolutions by topic (semantic + keyword)")
    p.add_argument("query")
    p.add_argument("--depto", help="departamento (exact, or part of the name)")
    p.add_argument("--tema", help="tema (exact, or part of the name)")
    p.add_argument("--entity", help="only resolutions mentioning an entity matching this text")
    p.add_argument("--from", dest="date_from", type=_iso_date, metavar="YYYY-MM-DD")
    p.add_argument("--to", dest="date_to", type=_iso_date, metavar="YYYY-MM-DD")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--mode", choices=q.MODES, default="hybrid")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_search)

    p = subparsers.add_parser("topics", help="resolution counts per departamento / tema")
    p.add_argument("--depto")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_topics)

    p = subparsers.add_parser("entity", help="find an entity; show its resolutions and related entities")
    p.add_argument("text", nargs="?")
    p.add_argument("--tipo", help="persona, organizacion, unidad, expediente, resolucion, norma, ...")
    p.add_argument("--id", type=int, help="show this entity id")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_entity)

    p = subparsers.add_parser("related", help="resolutions related to one, with the reasons")
    p.add_argument("target", metavar="NUMERO_OR_ID")
    p.add_argument("--limit", type=int, default=10)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_related)

    p = subparsers.add_parser("stats", help="row counts, date range and latest pipeline runs")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_stats)
