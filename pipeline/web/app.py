"""Local web explorer over the resolutions database (`reso web`).

Server-rendered FastAPI + Jinja2. Everything a page shows comes from pipeline.tools
(`call_tool`), i.e. the same read-only tools the CLI, the MCP server and the chatbot use; each
call is recorded in a Trace and printed in the page's "cómo se calculó" block.

No authentication, no external requests (no CDN, no fonts, no analytics): meant for loopback.
Privacy rules applied at render time: C.I. numbers are masked in every string that reaches a
template (Jinja `finalize`), entities of tipo 'ci' are never listed, and there is no browsable
index of persons.
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader, select_autoescape
from markupsafe import Markup, escape
from starlette.middleware.trustedhost import TrustedHostMiddleware

from pipeline.tools import core
from pipeline.web import charts

HERE = Path(__file__).parent
ENTITY_PAGE_LIMIT = 100
ENTITIES_PER_TIPO = 40
SEARCH_LIMIT = 30
TEXT_MAX_CHARS = 200_000
CACHE_SECONDS = 30

MODES = {"hybrid": "híbrido", "semantic": "semántico", "keyword": "texto"}
TIPO_LABELS = {
    "persona": "Personas", "organizacion": "Organizaciones", "unidad": "Unidades municipales",
    "expediente": "Expedientes", "resolucion": "Resoluciones citadas", "norma": "Normas",
    "rut": "RUT", "padron": "Padrones", "matricula": "Matrículas", "monto": "Montos",
    "licitacion": "Licitaciones",
}
ETAPAS = {"proyecto_decreto": "proyecto (en la Junta)", "promulgacion": "promulgación",
          "directa": "directa", "delegada": "delegada"}

# ---------------------------------------------------------------- privacy: C.I. masking

MASK = "•••"
_CI_LABELED = re.compile(
    # \[ \] : search snippets wrap matched words in brackets ("[cédula] de [identidad] N° ...")
    r"(?<![\w.])\[?(?:C\.[ ]?I\.?|CI|[Cc][eé]dula\]?(?:\s+\[?de\]?\s+\[?[Ii]dentidad)?)\]?(?![\w])"
    r"[\s:]*(?:(?:N(?:ro|[º°o])?\.?\s?[º°]?|n[uú]mero)\s*)?:?\s*\[?\d[\d.\s]{3,10}\d\]?(?:\s?-\s?\d)?(?!\d)"
)
_CI_DOTTED_DV = re.compile(r"(?<![\d.])\d\.\d{3}\.\d{3}\s?-\s?\d(?!\d)")
# Staff tables ("| 5248/25 1234567 | NOMBRE |", "| V 1234567 |"): a 7-8 digit number that closes a cell.
# or opens one ("| 1234567 3 | NOMBRE"). An integer amount alone in a table cell is masked too; that is
# the accepted cost.
_CI_TABLE = re.compile(r"(?<![\d./,])(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?=\s*\|)")
_CI_TABLE_START = re.compile(r"(?<=\|\s)((?:V\s)?(?:\d{1,5}/\d\d\s)?)(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?!\d|[.,]\d)")
_CI_CELL = re.compile(r"\d{6,8}")


def mask_ci(text: str) -> str:
    """Replace identity-card numbers with a mask. Over-masking is preferred to leaking."""
    if not text or not any(ch.isdigit() for ch in text):
        return text
    text = _CI_LABELED.sub(f"C.I. {MASK}", text)
    text = _CI_DOTTED_DV.sub(MASK, text)
    text = _CI_TABLE.sub(MASK, text)
    return _CI_TABLE_START.sub(lambda m: m.group(1) + MASK, text)


def mask_known(text: str, ci_values: list[str]) -> str:
    """Also mask the numbers the entity index knows to be a C.I. in this resolution."""
    for value in ci_values:
        digits = re.sub(r"\D", "", value or "")
        if len(digits) < 6:
            continue
        pattern = r"(?<!\d)" + r"[.\s]?".join(digits) + r"(?:\s?-\s?\d|\d)?(?!\d)"
        text = re.sub(pattern, MASK, text)
    return mask_ci(text)


def _finalize(value):
    """Every `{{ value }}` passes here: plain strings get masked; Markup was built by us."""
    if value is None:
        return ""
    if isinstance(value, str) and not isinstance(value, Markup):
        return mask_ci(value)
    return value


# ---------------------------------------------------------------- template helpers

_MARK = re.compile(r"\[([^\[\]\n]{1,120})\]")


def snippet_html(text) -> Markup:
    """Escape a search snippet, then turn its [term] marks into <mark>."""
    safe = str(escape(mask_ci(str(text or ""))))
    return Markup(_MARK.sub(r"<mark>\1</mark>", safe))


def qs(**params) -> str:
    return urlencode({k: v for k, v in params.items() if v not in (None, "", False)})


def reso_href(ref) -> str:
    return "/resolucion/" + quote(str(ref), safe="/")


def split_numeros(text) -> list[str]:
    return [n.strip() for n in str(text or "").split(",") if n.strip()]


env = Environment(
    loader=FileSystemLoader(HERE / "templates"),
    autoescape=select_autoescape(default=True, default_for_string=True),
    finalize=_finalize,
    trim_blocks=True, lstrip_blocks=True,
)
env.filters.update(num=charts.fmt_num, snippet=snippet_html, split_numeros=split_numeros)
env.globals.update(qs=qs, reso_href=reso_href, bars_h=charts.bars_h, bars_v=charts.bars_v,
                   TIPO_LABELS=TIPO_LABELS, ETAPAS=ETAPAS, MODES=MODES)


# ---------------------------------------------------------------- data access with a trace

_cache: dict = {}


class Trace:
    """Runs tools and remembers what was run, for the "cómo se calculó" block."""

    def __init__(self):
        self.steps: list[dict] = []
        self.errors: list[dict] = []
        self.started = time.perf_counter()

    def tool(self, title: str, name: str, arguments: dict | None = None, cache: bool = False) -> dict:
        arguments = {k: v for k, v in (arguments or {}).items() if v not in (None, "")}
        key = (str(core._db_path()), name, json.dumps(arguments, sort_keys=True, default=str))
        hit = _cache.get(key) if cache else None
        cached = bool(hit and time.monotonic() - hit[0] < CACHE_SECONDS)
        result = hit[1] if cached else core.call_tool(name, arguments)
        if cache and not cached and "error" not in result:
            if len(_cache) > 256:
                _cache.clear()
            _cache[key] = (time.monotonic(), result)
        step = {"title": title, "tool": name, "ms": result.get("elapsed_ms"), "cached": cached,
                "sql": arguments.get("sql") if name == "sql_query" else None,
                "params": arguments.get("params") if name == "sql_query" else None,
                "arguments": None if name == "sql_query" else json.dumps(arguments, ensure_ascii=False)}
        if "error" in result:
            step["error"] = result["error"]
            self.errors.append({"title": title, **result["error"]})
        elif name == "sql_query":
            step["rows"] = result["row_count"]
            step["truncated"] = result["truncated"]
        self.steps.append(step)
        return result

    def sql(self, title: str, sql: str, params: list | None = None, max_rows: int = 2000,
            cache: bool = False) -> list[dict]:
        args = {"sql": " ".join(sql.split()), "max_rows": max_rows}
        if params:
            args["params"] = list(params)
        result = self.tool(title, "sql_query", args, cache=cache)
        if "error" in result:
            return []
        return [dict(zip(result["columns"], row)) for row in result["rows"]]

    def one(self, title: str, sql: str, params: list | None = None, cache: bool = False) -> dict:
        rows = self.sql(title, sql, params, max_rows=1, cache=cache)
        return rows[0] if rows else {}

    @property
    def total_ms(self) -> float:
        return round((time.perf_counter() - self.started) * 1000, 1)


def mask_rows(t: Trace, rows: list[dict], fields: tuple[str, ...], id_key: str = "id") -> None:
    """Mask, in the given text fields, the numbers the entity index knows to be a C.I. of each row's
    resolution. Snippets cut the "C.I." label off, so the generic patterns alone are not enough."""
    ids = sorted({row[id_key] for row in rows if row.get(id_key) is not None})
    if not ids:
        return
    known: dict[int, list[str]] = {}
    unsafe: set[int] = set()
    for i in range(0, len(ids), 10):
        chunk = ids[i:i + 10]
        hits = t.sql("Cédulas a ocultar en los fragmentos mostrados (no se muestran)",
                     "select distinct re.resolucion_id as id, e.valor_norm as ci from resolucion_entities re "
                     "join entities e on e.id = re.entity_id where e.tipo = 'ci' "
                     f"and re.resolucion_id in ({','.join('?' * len(chunk))})", chunk, max_rows=2000)
        if len(hits) >= 2000 or t.steps[-1].get("error"):
            unsafe.update(chunk)          # list cut or failed: hide the fragments rather than risk a leak
        for hit in hits:
            known.setdefault(hit["id"], []).append(hit["ci"])
    for row in rows:
        if row.get(id_key) in unsafe:
            for field in fields:
                if field != "resumen" and isinstance(row.get(field), str):
                    row[field] = "(fragmento oculto)"
    for row in rows:
        values = known.get(row.get(id_key))
        if values:
            for field in fields:
                if isinstance(row.get(field), str):
                    row[field] = mask_known(row[field], values)


def render(name: str, trace: Trace | None = None, status: int = 200, **ctx) -> HTMLResponse:
    ctx.setdefault("trace", trace)
    ctx.setdefault("ask_enabled", ask_enabled())
    html = env.get_template(name).render(**ctx)
    return HTMLResponse(html, status_code=status)


def ask_enabled() -> bool:
    return os.getenv("RESO_WEB_ASK", "") == "1"


def _clean(value: str | None) -> str:
    return (value or "").strip()


# ---------------------------------------------------------------- shared SQL

MONTHS_SQL = """
select substr(d.fecha_aprobacion, 1, 7) as mes, count(*) as listadas,
       sum(d.fetched_at is not null) as descargadas, count(r.id) as parseadas,
       count(distinct d.fecha_aprobacion) as dias_con_resoluciones,
       min(d.fecha_aprobacion) as desde, max(d.fecha_aprobacion) as hasta
from raw_documents d left join resoluciones r on r.unid = d.unid
where d.fecha_aprobacion is not null group by 1 order by 1"""

# Legal ground read from the 330 characters after the first "observ..." (docs/insights/findings.md, 3).
GASTO_CTE = """
with g0 as (
  select a.resolucion_id as id, r.numero, r.fecha, substr(r.fecha, 1, 7) as mes,
         r.departamento_norm as departamento, r.resumen, r.expediente, r.source_url,
         a.monto, a.moneda, a.beneficiario_nombre, a.beneficiario_entity_id, a.resolucion_origen,
         e.tipo as ben_tipo, e.nombre as ben_nombre, r.texto like '%211%' as cita_211,
         {org} as ben_org,
         case when instr(lower(r.texto), 'observ') > 0 then substr(r.texto, instr(lower(r.texto), 'observ'), 330)
              when instr(lower(r.texto), 'oberv') > 0 then substr(r.texto, instr(lower(r.texto), 'oberv'), 330)
              else '' end as seg
  from actos a join resoluciones r on r.id = a.resolucion_id
  left join entities e on e.id = a.beneficiario_entity_id
  where a.tipo_acto = 'reiteracion_gasto' {where}
), g as (
  select g0.*,
    case when seg = '' then 'sin observación en el texto'
         when seg like '%20.451%' then 'Ley 20.451 art. 4'
         when seg like '%86 de la Constituci%' then 'Constitución art. 86'
         when seg like '%33%TOCAF%' or seg like '%33%Texto Ordenado%' or seg like '%artículo 33%' or seg like '%Art. 33%' then 'TOCAF art. 33'
         when seg like '%13º%' or seg like '%Art. 13%' or seg like '%artículo 13%' then 'TOCAF art. 13'
         when seg like '%15º%' or seg like '%Art. 15%' or seg like '%artículo 15%' then 'TOCAF art. 15'
         else 'motivo no reconocido' end as motivo
  from g0
)"""

# A payee is shown by name only when it reads as an organization: the entity index also files
# sole-proprietor firms under 'organizacion' ("la empresa Fulano Pérez Juan"), and those are a
# person's name. Rule: tipo organizacion AND (a legal-form / institution word, or a one-word name).
_ORG_WORDS = ("SA", "SRL", "SAS", "LTDA", "LIMITADA", "SOCIEDAD", "COOPERATIVA", "ASOCIACION", "FUNDACION",
              "CLUB", "SINDICATO", "FEDERACION", "COMPANIA", "CORPORACION", "CONSORCIO", "MINISTERIO", "BANCO",
              "INSTITUTO", "UNIVERSIDAD", "ADMINISTRACION", "AGENCIA", "JEFATURA", "INTENDENCIA", "COMISION",
              "EMPRESA", "SERVICIOS", "TRANSPORTES", "FIDEICOMISO", "UNION", "CENTRO", "ORGANIZACION", "GRUPO")
_ORG_NAME = "(' ' || replace(replace(e.nombre_norm, '.', ''), ',', ' ') || ' ')"
ORG_SQL = ("(e.tipo = 'organizacion' and (instr(trim(e.nombre), ' ') = 0 or "
           + " or ".join(f"{_ORG_NAME} like '% {w} %'" for w in _ORG_WORDS) + "))")
GASTO_CTE = GASTO_CTE.replace("{org}", ORG_SQL)

MOTIVO_NOTES = {
    "TOCAF art. 33": "procedimiento de contratación (compra sin el procedimiento competitivo que correspondía)",
    "TOCAF art. 13": "gasto imputado a un ejercicio que no corresponde (típicamente facturas tardías)",
    "TOCAF art. 15": "sin disponibilidad presupuestal",
    "Constitución art. 86": "creación de cargos o gastos de personal sin previsión presupuestal",
    "Ley 20.451 art. 4": "tope de contrataciones",
}

EXAMPLE_QUERIES = [
    ("Resoluciones por departamento",
     "select departamento_norm as departamento, count(*) as n\nfrom resoluciones group by 1 order by n desc limit 15"),
    ("Qué cubre la base (por año)",
     "select substr(fecha,1,4) as anio, count(*) as n, min(fecha) as desde, max(fecha) as hasta\nfrom resoluciones group by 1 order by 1"),
    ("Temas de un departamento",
     "select tema_norm as tema, count(*) as n from resoluciones\nwhere departamento_norm = 'SECRETARIA GENERAL'\ngroup by 1 order by n desc limit 15"),
    ("Conteo exacto por palabras (FTS5), por año",
     "select substr(r.fecha,1,4) as anio, count(*) as n\nfrom resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid\n"
     "where resoluciones_fts match 'altura* AND (excepcion* OR tolerancia* OR \"mayor altura\")'\ngroup by 1 order by 1"),
    ("Dónde aparece una frase (snippet)",
     "select r.numero, r.fecha, r.tema, snippet(resoluciones_fts, 3, '[', ']', ' … ', 12) as donde\n"
     "from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid\n"
     "where resoluciones_fts match 'NEAR(multa reincidencia, 12)'\norder by bm25(resoluciones_fts) limit 10"),
    ("Empresas proveedoras por departamento",
     "select r.departamento_norm as departamento, e.nombre as empresa, count(distinct r.id) as resoluciones\n"
     "from resolucion_entities re join entities e on e.id = re.entity_id\njoin resoluciones r on r.id = re.resolucion_id\n"
     "where e.tipo = 'organizacion' and re.rol = 'proveedor'\ngroup by 1, e.id order by resoluciones desc limit 20"),
    ("Normas más citadas",
     "select e.nombre as norma, count(distinct re.resolucion_id) as resoluciones\n"
     "from entities e join resolucion_entities re on re.entity_id = e.id\nwhere e.tipo = 'norma' group by e.id order by resoluciones desc limit 10"),
    ("Tipos de acto",
     "select tipo_acto, count(*) as n, count(distinct caso_clave) as casos\nfrom actos group by 1 order by n desc"),
    ("Excepciones de altura, un caso por fila",
     "select anio, etapa_alcanzada, resultado, altura_reglamentaria_m, altura_propuesta_m, padrones,\n"
     "       numero_proyecto, numero_promulgacion, numero_directa\nfrom v_excepciones_altura order by fecha_inicio"),
    ("Resultado de los recursos",
     "select tipo_recurso, resultado, count(*) as n from v_recursos group by 1, 2 order by n desc"),
    ("Adjudicaciones por empresa",
     "select empresa, count(*) as n, sum(monto) as total, moneda\nfrom v_adjudicaciones where resultado = 'autoriza'\ngroup by 1, 4 order by n desc limit 10"),
    ("Multas de tránsito por tipo",
     "select categoria, articulo, descripcion, n_multas, total_ur\nfrom v_multas_por_tipo order by n_multas desc limit 15"),
    ("Totales de multas de tránsito", "select * from v_multas_totales"),
]


# ---------------------------------------------------------------- pages

def page_home(q: str = ""):
    t = Trace()
    schema = t.tool("Cobertura y tablas", "describe_schema", {"top_n": 10}, cache=True)
    months = t.sql("Listadas, descargadas y parseadas por mes", MONTHS_SQL, cache=True)
    for m in months:
        m["completo"] = m["listadas"] == m["descargadas"] == m["parseadas"]
    tables = []
    if "error" not in schema:
        tables = [(name, info["rows"]) for name, info in schema["tables"].items()
                  if name in ("raw_documents", "resoluciones", "chunks", "entities", "resolucion_entities",
                              "actos", "acto_urbanismo", "multas_transito", "multas_transito_docs")]
    actos = t.sql("Actos por tipo (para los accesos)",
                  "select tipo_acto, count(*) as n from actos group by 1", cache=True)
    by_tipo = {row["tipo_acto"]: row["n"] for row in actos}
    return render("home.html", t, schema=schema, months=months, tables=tables, by_tipo=by_tipo,
                  chart=charts.bars_v([(m["mes"], m["parseadas"], not m["completo"]) for m in months],
                                      aria="Resoluciones parseadas por mes"))


def _category_sql(resolved: dict) -> tuple[list[str], list]:
    clauses, params = [], []
    for column in ("departamento", "tema"):
        values = resolved.get(column)
        if values:
            clauses.append(f"r.{column}_norm in ({','.join('?' * len(values))})")
            params += list(values)
    if resolved.get("date_from"):
        clauses.append("r.fecha >= ?")
        params.append(resolved["date_from"])
    if resolved.get("date_to"):
        clauses.append("r.fecha <= ?")
        params.append(resolved["date_to"])
    return clauses, params


def page_search(q: str = "", modo: str = "hybrid", departamento: str = "", tema: str = "",
                tipo_acto: str = "", entidad: str = "", desde: str = "", hasta: str = ""):
    t = Trace()
    q, departamento, tema, tipo_acto, entidad, desde, hasta = map(
        _clean, (q, departamento, tema, tipo_acto, entidad, desde, hasta))
    if modo not in MODES:
        modo = "hybrid"
    form = dict(q=q, modo=modo, departamento=departamento, tema=tema, tipo_acto=tipo_acto,
                entidad=entidad, desde=desde, hasta=hasta)
    filters = {"departamento": departamento, "tema": tema, "entity": entidad,
               "date_from": desde, "date_to": hasta}
    topics = t.tool("Departamentos (para el filtro)", "list_topics", {"limit": 1}, cache=True)
    tipos = t.sql("Tipos de acto (para el filtro)",
                  "select tipo_acto, count(*) as n from actos group by 1 order by 1", cache=True)
    active = bool(q or any(filters.values()) or tipo_acto)
    ctx = dict(form=form, departamentos=topics.get("departamentos", []), tipos=tipos, active=active,
               results=[], counts=[], notes=[], error=None)
    if not active:
        return render("search.html", t, **ctx)

    counts: list[dict] = []
    notes: list[str] = []
    results: list[dict] = []

    def add_count(result: dict, label: str):
        if "error" in result:
            return
        counts.append({"total": result["total"], "kind": result["count_kind"], "label": label,
                       "meaning": result.get("meaning"), "by_min_similarity": result.get("by_min_similarity"),
                       "min_similarity": result.get("min_similarity")})

    # The exact keyword count also resolves the filters and gives the FTS expression.
    exact = None
    if not q or modo in ("keyword", "hybrid"):
        exact = t.tool("Recuento exacto", "count_resoluciones",
                       {"query": q, "mode": "keyword", "match": "any", "top_n": 5, **filters})
    approx = None
    if q and modo in ("semantic", "hybrid"):
        approx = t.tool("Recuento aproximado (semántico)", "count_resoluciones",
                        {"query": q, "mode": "semantic", "top_n": 5, **filters})
    first_error = next((r["error"] for r in (exact, approx) if r and "error" in r), None)

    if tipo_acto:
        base = exact if exact and "error" not in exact else None
        if entidad or base is None or (q and modo == "semantic"):
            notes.append("No hay recuento exacto para esta combinación (tipo de acto con filtro de entidad o "
                         "con búsqueda semántica): la lista de abajo es el subconjunto de ese tipo entre los "
                         "50 mejores resultados.")
        else:
            clauses, params = _category_sql(base.get("filters", {}))
            clauses.insert(0, "a.tipo_acto = ?")
            params.insert(0, tipo_acto)
            if base.get("fts_match"):
                clauses.append("r.id in (select rowid from resoluciones_fts where resoluciones_fts match ?)")
                params.append(base["fts_match"])
            where = " and ".join(clauses)
            n = t.one("Recuento exacto con tipo de acto",
                      f"select count(*) as n from resoluciones r join actos a on a.resolucion_id = r.id where {where}",
                      params)
            what = "contienen alguna de las palabras y " if q else ""
            counts.append({"total": n.get("n", 0), "kind": "exact",
                           "label": f"resoluciones que {what}están clasificadas como «{tipo_acto}» con los filtros dados",
                           "meaning": "Recuento por SQL sobre la clasificación por reglas (tabla actos); "
                                      "ver la consulta en «cómo se calculó»."})
            if not q:
                results = t.sql(
                    "Resoluciones del tipo de acto, más nuevas primero",
                    "select r.id, r.numero, r.fecha, r.departamento, r.tema, r.resumen, r.source_url "
                    f"from resoluciones r join actos a on a.resolucion_id = r.id where {where} "
                    "order by r.fecha desc, r.id desc limit ?", [*params, SEARCH_LIMIT])
    else:
        if exact is not None:
            add_count(exact, "resoluciones que contienen alguna de las palabras buscadas, con los filtros dados"
                      if q else "resoluciones que cumplen los filtros")
        if approx is not None:
            add_count(approx, "resoluciones con un pasaje de significado similar a la consulta")

    if not results and not (tipo_acto and not q and counts):
        found = t.tool("Resultados", "search_resoluciones",
                       {"query": q, "mode": modo, "limit": 50 if tipo_acto else SEARCH_LIMIT, **filters})
        if "error" in found:
            first_error = first_error or found["error"]
        else:
            results = found["results"]
            notes += [n for n in found.get("notes", []) if "embedded" in n]
    if results:
        mask_rows(t, results, ("snippet", "resumen"))
        ids = [r["id"] for r in results]
        actos = t.sql("Tipo de acto y resultado de los resultados",
                      f"select resolucion_id, tipo_acto, resultado from actos where resolucion_id in ({','.join('?' * len(ids))})",
                      ids)
        by_id = {a["resolucion_id"]: a for a in actos}
        for r in results:
            r["acto"] = by_id.get(r["id"])
        if tipo_acto:
            results = [r for r in results if r["acto"] and r["acto"]["tipo_acto"] == tipo_acto]
    ctx.update(results=results, counts=counts, notes=notes, error=first_error, limit=SEARCH_LIMIT)
    return render("search.html", t, **ctx)


def page_resolucion(ref: str):
    t = Trace()
    reso = t.tool("La resolución", "get_resolucion", {"numero_or_id": ref, "max_chars": TEXT_MAX_CHARS})
    if "error" in reso:
        err = reso["error"]
        status = 404 if err["type"] == "not_found" else 200
        t.errors.clear()          # the message below already says it
        return render("message.html", t, status=status, title="Resolución no encontrada" if status == 404 else "Varias resoluciones",
                      message=err["message"], candidates=err.get("candidates", []))
    rid = reso["id"]
    entities = dict(reso.get("entities") or {})
    ci_values = [e["nombre"] for e in entities.pop("ci", [])]
    groups = []
    for tipo in TIPO_LABELS:
        items = [e for e in entities.get(tipo, []) if tipo != "resolucion" or "propio" not in e["roles"]]
        if items:
            groups.append({"tipo": tipo, "label": TIPO_LABELS[tipo], "total": len(items),
                           "items": items[:ENTITIES_PER_TIPO]})
    acto = t.one("Hechos estructurados (acto)", "select * from v_actos where resolucion_id = ?", [rid])
    urb = t.one("Hechos estructurados (urbanismo)", "select * from acto_urbanismo where resolucion_id = ?", [rid]) \
        if acto.get("tipo_acto") in ("excepcion_urbanistica", "promulgacion", "proyecto_decreto", "urbanismo_otros") else {}
    caso = []
    if acto.get("caso_clave"):
        caso = t.sql("Otras resoluciones del mismo caso",
                     "select resolucion_id as id, numero, fecha, tipo_acto, etapa, resultado from v_actos "
                     "where caso_clave = ? and resolucion_id <> ? order by fecha", [acto["caso_clave"], rid])
    multas = t.one("Filas de multas de tránsito en esta resolución",
                   "select count(*) as n from multas_transito where resolucion_id = ?", [rid])
    related = t.tool("Resoluciones relacionadas", "related_resolutions", {"numero_or_id": str(rid), "limit": 8})
    for item in related.get("related", []):
        item["why"]["shared_entities"] = [e for e in item["why"].get("shared_entities", []) if e["tipo"] != "ci"]
    texto = Markup(escape(mask_known(reso.get("texto") or "", ci_values)))
    return render("resolucion.html", t, r=reso, texto=texto, groups=groups, acto=acto, urb=urb, caso=caso,
                  n_multas=multas.get("n", 0), related=related.get("related", []), n_ci=len(ci_values))


def page_entidad(entity_id: int):
    t = Trace()
    found = t.tool("Resoluciones que la mencionan", "entity_resolutions",
                   {"entity_id": entity_id, "limit": ENTITY_PAGE_LIMIT})
    if "error" in found:
        t.errors.clear()
        return render("message.html", t, status=404, title="Entidad no encontrada", message=found["error"]["message"])
    entity = found["entity"]
    if entity["tipo"] != "ci":
        mask_rows(t, found["resoluciones"], ("contexto", "resumen"))
    if entity["tipo"] == "ci" or entity["tipo"].startswith("_"):
        return render("message.html", Trace(), status=404, title="No disponible",
                      message="Los números de cédula de identidad no se muestran en esta aplicación.")
    related = t.tool("Entidades relacionadas", "related_entities", {"entity_id": entity_id, "limit": 25})
    rel = [e for e in related.get("related", []) if e["tipo"] != "ci" and not e["tipo"].startswith("_")]
    roles: dict[str, int] = {}
    for row in found["resoluciones"]:
        for rol in row.get("roles") or ["(sin rol)"]:
            roles[rol] = roles.get(rol, 0) + 1
    variantes = [v for v in entity.get("variantes", [])]
    return render("entidad.html", t, e=entity, found=found, related=rel, variantes=variantes,
                  roles=sorted(roles.items(), key=lambda kv: -kv[1]))


def page_entidades(q: str = "", tipo: str = ""):
    t = Trace()
    q, tipo = _clean(q), _clean(tipo)
    if tipo not in TIPO_LABELS:
        tipo = ""
    entities, error = [], None
    if q:
        found = t.tool("Entidades por nombre", "find_entities", {"text": q, "tipo": tipo, "limit": 50})
        if "error" in found:
            error = found["error"]
        else:
            entities = [e for e in found["entities"] if e["tipo"] != "ci" and not e["tipo"].startswith("_")]
    return render("entidades.html", t, q=q, tipo=tipo, entities=entities, error=error)


def page_temas():
    t = Trace()
    topics = t.tool("Departamentos y temas", "list_topics", {"limit": 2000}, cache=True)
    tree: dict[str, list] = {}
    for row in topics.get("temas", []):
        tree.setdefault(row["departamento"], []).append(row)
    deptos = [{"departamento": d["departamento"], "resoluciones": d["resoluciones"],
               "temas": sorted(tree.get(d["departamento"], []), key=lambda r: -r["resoluciones"])}
              for d in topics.get("departamentos", [])]
    tipos = t.sql("Tipos de acto",
                  "select tipo_acto, count(*) as n, count(distinct caso_clave) as casos, "
                  "sum(confianza = 'alta') as confianza_alta from actos group by 1 order by n desc", cache=True)
    return render("temas.html", t, deptos=deptos, tipos=tipos, error=topics.get("error"),
                  chart_tipos=charts.bars_h([(r["tipo_acto"], r["n"], "/buscar?" + qs(tipo_acto=r["tipo_acto"]))
                                             for r in tipos], aria="Resoluciones por tipo de acto"),
                  chart_deptos=charts.bars_h([(d["departamento"], d["resoluciones"],
                                               "/buscar?" + qs(departamento=d["departamento"])) for d in deptos],
                                             aria="Resoluciones por departamento"))


def page_multas(matricula: str = ""):
    t = Trace()
    raw = _clean(matricula)
    plate = re.sub(r"[^A-Z0-9]", "", raw.upper())
    lookup = None
    if raw:
        lookup = t.sql("Multas de la matrícula",
                       "select numero, fecha_resolucion, articulo, descripcion, categoria, banda_velocidad, monto_ur, "
                       "descargos, fila, resolucion_id, source_url from v_multas_por_matricula "
                       "where matricula = ? order by fecha_resolucion desc, numero, fila", [plate]) if plate else []
    totales = t.sql("Totales", "select * from v_multas_totales", cache=True)
    total = next((r for r in totales if r["nivel"] == "total"), {})
    has_data = bool(total.get("n_multas"))
    ctx = dict(raw=raw, plate=plate, lookup=lookup, total=total, has_data=has_data)
    if has_data:
        cobertura = t.sql("Fechas con listados de multas",
                          "select r.fecha as fecha_resolucion, count(*) as listados, sum(d.filas) as filas, "
                          "sum(d.completo) as completos from multas_transito_docs d "
                          "join resoluciones r on r.id = d.resolucion_id group by 1 order by 1", cache=True)
        anual = t.sql("Ranking por año y categoría",
                      "select * from v_multas_ranking_anual order by anio_resolucion, puesto", cache=True)
        mensual = t.sql("Ranking por mes y categoría",
                        "select * from v_multas_ranking_mensual order by mes_resolucion, puesto", cache=True)
        tipos = t.sql("Por categoría y artículo (las categorías son la suma de estas filas)",
                      "select categoria, articulo, descripcion, banda_velocidad, n_multas, n_matriculas, total_ur, "
                      "ur_min, ur_max from v_multas_por_tipo order by n_multas desc, categoria, articulo", cache=True)
        by_cat: dict[str, dict] = {}
        for row in tipos:
            cat = by_cat.setdefault(row["categoria"], {"categoria": row["categoria"], "n_multas": 0,
                                                       "total_ur": 0.0, "articulos": 0})
            cat["n_multas"] += row["n_multas"]
            cat["total_ur"] = round(cat["total_ur"] + (row["total_ur"] or 0), 2)
            cat["articulos"] += 1
        categorias = sorted(by_cat.values(), key=lambda c: -c["n_multas"])
        articulos = tipos[:20]
        top = t.sql("Matrículas con más multas",
                    "select matricula, n_multas, n_resoluciones, total_ur, n_sin_monto, categorias, puesto "
                    "from v_multas_top_matriculas order by n_multas desc, matricula limit 20", cache=True)
        ctx.update(
            totales=totales, cobertura=cobertura, anual=anual, mensual=mensual, categorias=categorias,
            articulos=articulos, top=top,
            chart_anio=charts.bars_v([(r["periodo_resolucion"], r["n_multas"]) for r in totales if r["nivel"] == "anio"],
                                     aria="Multas por año de la resolución"),
            chart_mes=charts.bars_v([(r["periodo_resolucion"], r["n_multas"]) for r in totales if r["nivel"] == "mes"],
                                    aria="Multas por mes de la resolución"),
            chart_cat=charts.bars_h([(r["categoria"], r["n_multas"]) for r in categorias], aria="Multas por categoría"),
            chart_art=charts.bars_h([(f"{r['articulo'] or 's/art.'} · {r['descripcion'] or ''}", r["n_multas"])
                                     for r in articulos], label_chars=34, aria="Multas por artículo"),
            chart_top=charts.bars_h([(r["matricula"], r["n_multas"], "/multas?" + qs(matricula=r["matricula"]))
                                     for r in top], aria="Matrículas con más multas"),
        )
    return render("multas.html", t, **ctx)


def page_gasto(mes: str = ""):
    t = Trace()
    mes = _clean(mes)
    if not re.fullmatch(r"\d{4}-\d{2}", mes):
        mes = ""
    cte_all = GASTO_CTE.format(where="")
    cte = GASTO_CTE.format(where="and substr(r.fecha, 1, 7) = ?" if mes else "")
    p = [mes] if mes else []
    meses = t.sql("Por mes (exacto sobre la clasificación; monto del resumen oficial)",
                  cte_all + " select mes, count(*) as n, sum(moneda = 'UYU' and monto is not null) as con_monto_uyu, "
                  "round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu, "
                  "sum(monto is not null and moneda <> 'UYU') as otra_moneda, sum(monto is null) as sin_monto "
                  "from g group by 1 order by 1", cache=True)
    cobertura = {m["mes"]: m for m in t.sql("Cobertura por mes", MONTHS_SQL, cache=True)}
    for m in meses:
        cov = cobertura.get(m["mes"])
        m["completo"] = bool(cov and cov["listadas"] == cov["descargadas"] == cov["parseadas"])
    resumen = t.one("Totales del período",
                    cte + " select count(*) as n, round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu, "
                    "sum(moneda = 'UYU' and monto is not null) as con_monto_uyu, sum(cita_211) as citan_211, "
                    "sum(resolucion_origen is not null) as con_origen, min(fecha) as desde, max(fecha) as hasta from g",
                    p, cache=True)
    motivos = t.sql("Por motivo de la observación (texto: 330 caracteres tras «observ…»)",
                    cte + " select motivo, count(*) as n, round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu "
                    "from g group by 1 order by n desc", p, cache=True)
    deptos = t.sql("Por departamento",
                   cte + " select departamento, count(*) as n, round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu "
                   "from g group by 1 order by n desc", p, cache=True)
    payees = t.sql("Por beneficiario (solo organizaciones)",
                   cte + " select beneficiario_entity_id as entity_id, ben_nombre as nombre, count(*) as n, "
                   "round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu, count(distinct mes) as meses "
                   "from g where ben_org group by 1 order by total_uyu desc nulls last, n desc limit 40",
                   p, cache=True)
    otros = t.sql("Beneficiarios que no son organizaciones (solo agregado)",
                  cte + " select case when beneficiario_nombre is null then 'sin beneficiario en el resumen' "
                  "when ben_tipo is null then 'beneficiario sin entidad vinculada (nombre no mostrado)' "
                  "else 'personas físicas o empresas con nombre de persona (nombre no mostrado)' end as grupo, "
                  "count(*) as n, count(distinct beneficiario_entity_id) as beneficiarios, "
                  "round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu "
                  "from g where not ben_org group by 1 order by n desc", p, cache=True)
    series = t.sql("Series recurrentes: mismo beneficiario y misma oficina del expediente",
                   cte_all + " select case when ben_org then ben_nombre end as nombre, "
                   "case when ben_org then beneficiario_entity_id end as entity_id, "
                   "substr(expediente, 6, 4) as oficina, count(*) as n, count(distinct mes) as meses, "
                   "min(fecha) as desde, max(fecha) as hasta, "
                   "round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu, "
                   "group_concat(distinct motivo) as motivos, group_concat(numero, ', ') as numeros "
                   "from g where beneficiario_entity_id is not null and expediente is not null "
                   "group by beneficiario_entity_id, substr(expediente, 6, 4) having count(*) >= 2 "
                   "order by meses desc, n desc, total_uyu desc limit 60", cache=True)
    causas = t.sql("Causas declaradas, por frase exacta (FTS)",
                   "select c.causa, count(*) as n, count(distinct substr(r.fecha, 1, 7)) as meses "
                   "from (select 'licitación finalizada: «finalizaron su vínculo»' as causa, '\"finalizaron su vinculo\"' as expr "
                   "union all select 'factura tardía: «fuera de fecha»', '\"fuera de fecha\"' "
                   "union all select 'excepción de exclusividad: «exclusividad»', 'exclusividad') c "
                   "join resoluciones_fts f on f.resoluciones_fts match c.expr "
                   "join actos a on a.resolucion_id = f.rowid and a.tipo_acto = 'reiteracion_gasto' "
                   "join resoluciones r on r.id = f.rowid " + ("where substr(r.fecha, 1, 7) = ? " if mes else "")
                   + "group by 1 order by n desc", p, cache=True)
    lista = t.sql("Listado",
                  cte + " select id, numero, fecha, departamento, motivo, monto, moneda, resolucion_origen, resumen, "
                  "source_url, case when ben_org then ben_nombre end as organizacion, "
                  "case when ben_org then beneficiario_entity_id end as entity_id "
                  "from g order by fecha desc, id desc limit 500", p, cache=True)
    for row in motivos:
        row["nota"] = MOTIVO_NOTES.get(row["motivo"], "")
    return render(
        "gasto.html", t, mes=mes, meses=meses, resumen=resumen, motivos=motivos, deptos=deptos, payees=payees,
        otros=otros, series=series, causas=causas, lista=lista,
        chart_meses=charts.bars_v([(m["mes"], m["n"], not m["completo"]) for m in meses],
                                  aria="Reiteraciones de gasto por mes"),
        chart_total=charts.bars_v([(m["mes"], m["total_uyu"] or 0, not m["completo"]) for m in meses],
                                  aria="Monto reiterado por mes, en pesos"),
        chart_motivos=charts.bars_h([(r["motivo"], r["n"]) for r in motivos], aria="Reiteraciones por motivo"),
        chart_deptos=charts.bars_h([(r["departamento"] or "(sin departamento)", r["n"]) for r in deptos],
                                   aria="Reiteraciones por departamento"),
    )


def page_excepciones(solo_altura: str = ""):
    t = Trace()
    only = solo_altura == "1"
    view = "v_excepciones_altura" if only else "v_excepciones_urbanisticas"
    casos = t.sql("Casos, uno por fila", f"select * from {view} order by fecha_fin desc, caso_clave")
    resumen = t.sql("Casos por etapa alcanzada y resultado",
                    f"select etapa_alcanzada, resultado, count(*) as casos, sum(supera_altura) as superan_altura "
                    f"from {view} group by 1, 2 order by casos desc")
    numeros = sorted({n for c in casos for n in (c["numero_proyecto"], c["numero_promulgacion"], c["numero_directa"]) if n})
    return render("excepciones.html", t, casos=casos, resumen=resumen, only=only, numeros=numeros,
                  n_altura=sum(1 for c in casos if c["supera_altura"]))


ADJ_ORDER = {"monto_desc": "a.monto is null, a.monto desc", "monto_asc": "a.monto is null, a.monto asc",
             "fecha": "a.fecha desc, a.numero", "empresa": "a.empresa is null, a.empresa"}


def page_adjudicaciones(orden: str = "monto_desc"):
    t = Trace()
    if orden not in ADJ_ORDER:
        orden = "monto_desc"
    filas = t.sql("Adjudicaciones y ampliaciones, una por resolución",
                  "select a.numero, a.fecha, a.procedimiento, a.resultado, a.empresa, a.beneficiario_entity_id, "
                  "a.licitacion, a.monto, a.moneda, a.confianza, a.resumen, "
                  "(select r.departamento_norm from resoluciones r where r.numero = a.numero order by r.id desc limit 1) as departamento "
                  f"from v_adjudicaciones a order by {ADJ_ORDER[orden]} limit 1000")
    totales = t.sql("Totales por moneda (solo resultado = autoriza)",
                    "select moneda, count(*) as n, round(sum(monto), 2) as total, round(max(monto), 2) as mayor "
                    "from v_adjudicaciones where resultado = 'autoriza' and monto is not null group by 1 order by total desc")
    resumen = t.one("Cantidad y rango de fechas",
                    "select count(*) as n, sum(monto is null) as sin_monto, sum(empresa is null) as sin_empresa, "
                    "min(fecha) as desde, max(fecha) as hasta from v_adjudicaciones")
    procs = t.sql("Por procedimiento",
                  "select coalesce(procedimiento, '(sin dato)') as procedimiento, count(*) as n, "
                  "round(sum(case when moneda = 'UYU' then monto end), 2) as total_uyu "
                  "from v_adjudicaciones group by 1 order by n desc")
    return render("adjudicaciones.html", t, filas=filas, totales=totales, resumen=resumen, procs=procs, orden=orden)


def _schema_summary(t: Trace) -> tuple[list, list]:
    schema = t.tool("Esquema", "describe_schema", {"top_n": 5}, cache=True)
    tables = [{"name": name, "rows": info["rows"], "columns": info["columns"]}
              for name, info in schema.get("tables", {}).items()]
    views = t.sql("Vistas", "select name from sqlite_master where type = 'view' order by name", cache=True)
    return tables, [v["name"] for v in views]


def page_consulta(sql: str = "", max_rows: int = 200):
    t = Trace()
    sql = (sql or "").strip()
    tables, views = _schema_summary(t)
    result = error = None
    if sql:
        out = core.call_tool("sql_query", {"sql": sql, "max_rows": max(1, min(int(max_rows or 200), 2000))})
        if "error" in out:
            error = out["error"]
        else:
            rows = []
            for row in out["rows"]:
                is_ci = any(cell == "ci" for cell in row)
                rows.append([MASK if is_ci and isinstance(cell, (str, int)) and not isinstance(cell, bool)
                             and _CI_CELL.fullmatch(str(cell)) else cell for cell in row])
            result = {**out, "rows": rows}
    return render("consulta.html", t, sql=sql, result=result, error=error, tables=tables, views=views,
                  examples=EXAMPLE_QUERIES, max_rows=max_rows)


def page_preguntar():
    return render("preguntar.html", Trace())


# ---------------------------------------------------------------- app

SECURITY_HEADERS = {
    # Only this origin: no CDN, no fonts, no trackers, no inline script or style.
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",          # the official site never learns what was searched here
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def create_app(allowed_hosts: list[str] | None = None) -> FastAPI:
    app = FastAPI(title="Resoluciones IMM (local)", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = ["127.0.0.1", "localhost", "[::1]", "testserver", *(allowed_hosts or [])]
    if "*" not in hosts:
        # Rejects requests whose Host header is not ours (DNS-rebinding from a web page).
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)

    @app.middleware("http")
    async def headers(request: Request, call_next):
        started = time.perf_counter()
        response = await call_next(request)
        for key, value in SECURITY_HEADERS.items():
            response.headers.setdefault(key, value)
        response.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - started) * 1000:.1f}"
        return response

    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")

    app.get("/", response_class=HTMLResponse)(page_home)
    app.get("/buscar", response_class=HTMLResponse)(page_search)
    app.get("/resolucion/{ref:path}", response_class=HTMLResponse)(page_resolucion)
    app.get("/entidad/{entity_id}", response_class=HTMLResponse)(page_entidad)
    app.get("/entidades", response_class=HTMLResponse)(page_entidades)
    app.get("/temas", response_class=HTMLResponse)(page_temas)
    app.get("/multas", response_class=HTMLResponse)(page_multas)
    app.get("/gasto-observado", response_class=HTMLResponse)(page_gasto)
    app.get("/excepciones", response_class=HTMLResponse)(page_excepciones)
    app.get("/adjudicaciones", response_class=HTMLResponse)(page_adjudicaciones)
    app.get("/consulta", response_class=HTMLResponse)(page_consulta)
    app.get("/preguntar", response_class=HTMLResponse)(page_preguntar)

    @app.get("/api/tools")
    def api_tools():
        return {"tools": core.tool_specs("mcp")}

    @app.post("/api/tool/{name}")
    async def api_tool(name: str, request: Request):
        # JSON only: a cross-site HTML form cannot send this content type without a CORS preflight.
        if "application/json" not in request.headers.get("content-type", ""):
            return JSONResponse({"error": {"type": "invalid_request", "message": "send Content-Type: application/json"}},
                                status_code=415)
        try:
            arguments = json.loads(await request.body() or b"{}")
        except ValueError as exc:
            return JSONResponse({"error": {"type": "invalid_request", "message": f"body is not JSON: {exc}"}},
                                status_code=400)
        from starlette.concurrency import run_in_threadpool
        result = await run_in_threadpool(core.call_tool, name, arguments)
        status = 200
        if "error" in result:
            status = 404 if result["error"]["type"] == "unknown_tool" else 400
        return JSONResponse(result, status_code=status)

    @app.post("/api/ask")
    async def api_ask(request: Request):
        if not ask_enabled():
            return JSONResponse({"error": "desactivado: iniciar con RESO_WEB_ASK=1"}, status_code=403)
        if "application/json" not in request.headers.get("content-type", ""):
            return JSONResponse({"error": "send Content-Type: application/json"}, status_code=415)
        try:
            question = str(json.loads(await request.body()).get("question", "")).strip()
        except (ValueError, AttributeError):
            question = ""
        if not question:
            return JSONResponse({"error": "falta la pregunta"}, status_code=400)
        from starlette.concurrency import run_in_threadpool
        return JSONResponse(await run_in_threadpool(_ask, question[:2000]))

    return app


def _ask(question: str) -> dict:
    """One question to the chat engine (pipeline.chat.engines). Slow: 15 to 30 seconds."""
    from pipeline import chat
    from pipeline.chat.engines import EngineError, get_engine

    try:
        chat.load_dotenv()
        answer = get_engine(os.getenv("RESO_WEB_ASK_ENGINE") or None, None, channel="terminal").answer(question)
    except EngineError as exc:
        return {"error": str(exc)}
    return {"text": mask_ci(answer.text), "seconds": round(answer.seconds, 1), "engine": answer.engine,
            "model": answer.model,
            "tool_calls": [{"name": c.name, "arguments": c.arguments, "seconds": c.seconds, "error": bool(c.error)}
                           for c in answer.tool_calls]}
