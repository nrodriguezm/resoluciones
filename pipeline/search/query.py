"""Search library: topic (semantic + keyword) search and entity navigation over the local DB.

Everything here takes an open connection from pipeline.db.connect() and returns plain
dataclasses / dicts, so the CLI and a future web/API layer share it.

Filters and vector search. sqlite-vec KNN returns the k nearest chunks overall and caps k
(4096), so a filter cannot simply be applied afterwards. The strategy is:
- no filter: KNN with a growing k until `limit` distinct resolutions are found;
- filter matching few chunks (<= SCAN_MAX_CHUNKS): exact pre-filter, the distance is
  computed only for the chunks of the resolutions that pass the filter;
- filter matching many chunks: KNN with growing k and post-filter (exact whenever it
  fills `limit`), and if k hits the cap without filling it, the exact pre-filtered scan.
A narrow filter therefore always returns whatever exists.
"""
import math
import re
import sqlite3
from dataclasses import asdict, dataclass, field

import sqlite_vec

from pipeline.config.category_aliases import CANONICAL
from pipeline.transforms import embedder as embedder_mod
from pipeline.transforms.normalize import norm

MODES = ("hybrid", "semantic", "keyword")
RRF_K = 60
KNN_MAX_K = 4096            # sqlite-vec default upper bound for k
SCAN_MAX_CHUNKS = 20000     # below this, a filtered semantic search scans exactly
BM25_WEIGHTS = "6.0, 4.0, 3.0, 1.0"   # numero, resumen, tema, texto
SNIPPET_CHARS = 280
# Hybrid fusion weights. In hybrid the keyword side only counts documents containing every
# query word (exact numbers, names, precise terms), and those weigh a bit more than the
# semantic rank. Documents matching only some words are left out: measured on real
# resolutions, a paraphrased question matches long documents on one generic word and that
# noise pushed the right semantic hits out of the top 3.
W_SEMANTIC = 1.0
W_KEYWORD_ALL = 1.2

_STOPWORDS = frozenset(
    "a al con de del el en la las lo los o para por que se su sus un una y e u es son "
    "sobre como esta este".split()
)
_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_QUERY_PART = re.compile(r'"([^"]*)"|(\S+)')


@dataclass
class SearchResult:
    id: int
    numero: str | None
    fecha: str | None
    departamento: str | None
    tema: str | None
    resumen: str | None
    score: float
    snippet: str
    source_url: str | None
    matched: list[str] = field(default_factory=list)   # 'semantic' and/or 'keyword'
    similarity: float | None = None                    # cosine of the best chunk, if semantic

    def to_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------- text helpers

def _prepare(conn: sqlite3.Connection) -> None:
    conn.create_function("reso_norm", 1, norm, deterministic=True)


def _like(token: str) -> str:
    escaped = token.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def fts_terms(text: str) -> list[str]:
    """Safe FTS5 terms for free user text (empty when nothing is searchable).

    Only letters and digits survive, always inside double quotes, so quotes, hyphens,
    slashes, colons, parentheses or FTS keywords in the input cannot break the query.
    "Quoted text" and compound tokens such as 925/26 or 2026-0513-98-000166 become
    phrases. Plain words match as prefixes after dropping a plural ending, so 'multas' also
    finds 'multa' (the tokenizer has no stemmer). Stopwords are dropped unless nothing else
    is left.
    """
    terms: list[str] = []
    skipped: list[str] = []
    for match in _QUERY_PART.finditer(text or ""):
        quoted, bare = match.groups()
        tokens = _WORD.findall(quoted if quoted is not None else bare)
        if not tokens:
            continue
        if quoted is not None or len(tokens) > 1:
            term = '"' + " ".join(tokens) + '"'
        elif tokens[0].lower() in _STOPWORDS:
            skipped.append(f'"{tokens[0]}"')
            continue
        elif tokens[0].isalpha() and len(tokens[0]) >= 4:
            stem = tokens[0]
            if len(stem) >= 6 and stem.lower().endswith("es"):
                stem = stem[:-2]
            elif len(stem) >= 5 and stem.lower().endswith("s"):
                stem = stem[:-1]
            term = f'"{stem}"*'
        else:
            term = f'"{tokens[0]}"'
        if term not in terms:
            terms.append(term)
    return terms or skipped


def fts_query(text: str, strict: bool = False) -> str:
    """FTS5 MATCH expression for user text: any term (OR) by default, every term if strict."""
    return (" AND " if strict else " OR ").join(fts_terms(text))


def _trim(text: str, chars: int = SNIPPET_CHARS) -> str:
    text = " ".join((text or "").split())
    if len(text) <= chars:
        return text
    cut = text.rfind(" ", 0, chars)
    return text[: cut if cut > 0 else chars] + " …"


# ---------------------------------------------------------------- filters

def _resolve_category(conn, column: str, value: str) -> list[str]:
    """Canonical values (departamento_norm / tema_norm) matching user text.

    Case and accents are ignored and the reviewed aliases apply, so any spelling the source
    ever used finds its canonical category. Exact matches win; without one, substring matches
    are used ('taxi' -> 'PERMISOS DE TAXI'), also against the source spellings.
    """
    typed = norm(value)
    wanted = CANONICAL[column](value)
    if not typed or wanted is None:
        return []
    pairs = conn.execute(
        f"select distinct {column}, {column}_norm from resoluciones where {column}_norm is not null"
    ).fetchall()
    exact = sorted({canon for _raw, canon in pairs if canon == wanted})
    if exact:
        return exact
    return sorted({canon for raw, canon in pairs if typed in canon or typed in norm(raw)})


ENTITY_FTS_MIN_CHARS = 3    # the trigram index cannot match anything shorter


def _entity_condition(entity, alias: str = "e") -> tuple[str, list]:
    """SQL condition on the entities table for free text (every word must appear) or an id.

    A word may appear in the key (valor_norm) or in the display name (nombre_norm). Words of
    three or more characters go through the trigram index entities_fts in one MATCH; shorter
    ones cannot use it and fall back to LIKE over the two stored columns.
    """
    if isinstance(entity, int):
        return f"{alias}.id = ?", [entity]
    tokens = list(dict.fromkeys(_WORD.findall(norm(entity))))
    if not tokens:
        return "0", []
    parts, params = [], []
    indexed = [token for token in tokens if len(token) >= ENTITY_FTS_MIN_CHARS]
    if indexed:
        parts.append(f"{alias}.id in (select rowid from entities_fts where entities_fts match ?)")
        params.append(" AND ".join(f'"{token}"' for token in indexed))
    for token in tokens:
        if len(token) < ENTITY_FTS_MIN_CHARS:
            parts.append(
                f"({alias}.valor_norm like ? escape '\\' or {alias}.nombre_norm like ? escape '\\')"
            )
            params += [_like(token), _like(token)]
    return " and ".join(parts), params


def _entity_resolutions_sql(condition: str) -> str:
    """Subquery: ids of the resolutions mentioning an entity matching `condition` (alias e),
    or any other entity of the same alias group (entity_aliases)."""
    return (
        "select re.resolucion_id from resolucion_entities re where re.entity_id in ("
        "with canon(cid) as (select coalesce(a.canonical_id, e.id) from entities e "
        f"left join entity_aliases a on a.entity_id = e.id where {condition}) "
        "select cid from canon union "
        "select entity_id from entity_aliases where canonical_id in (select cid from canon))"
    )


def _filters(conn, departamento, tema, entity, date_from, date_to) -> tuple[str, list]:
    """WHERE fragment over alias r ('' when unfiltered) and its parameters."""
    clauses: list[str] = []
    params: list = []
    for column, value in (("departamento", departamento), ("tema", tema)):
        if value:
            matches = _resolve_category(conn, column, value)
            if not matches:
                return "0", []
            clauses.append(f"r.{column}_norm in ({','.join('?' * len(matches))})")
            params += matches
    if entity is not None and entity != "":
        condition, entity_params = _entity_condition(entity)
        clauses.append(f"r.id in ({_entity_resolutions_sql(condition)})")
        params += entity_params
    if date_from:
        clauses.append("r.fecha >= ?")
        params.append(str(date_from))
    if date_to:
        clauses.append("r.fecha <= ?")
        params.append(str(date_to))
    return " and ".join(clauses), params


# ---------------------------------------------------------------- rankers

def _keyword_hits(conn, query: str, where: str, params: list, n: int,
                  strict: bool = False) -> list[dict]:
    match = fts_query(query, strict=strict)
    if not match:
        return []
    sql = (
        f"select r.id as id, bm25(resoluciones_fts, {BM25_WEIGHTS}) as rank, "
        "snippet(resoluciones_fts, 3, '[', ']', ' … ', 32) as snip "
        "from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid "
        "where resoluciones_fts match ?"
        + (f" and {where}" if where else "")
        + " order by rank limit ?"
    )
    rows = conn.execute(sql, [match, *params, n]).fetchall()
    return [{"id": row["id"], "score": -row["rank"], "snippet": row["snip"]} for row in rows]


def _similarity(distance) -> float:
    """Cosine similarity from a cosine distance; a zero vector has no distance (NULL)."""
    return 0.0 if distance is None else 1.0 - distance


def _scan_hits(conn, blob: bytes, where: str, params: list, n: int) -> list[dict]:
    """Exact: distance computed only for chunks of resolutions passing the filter."""
    sql = (
        "select c.resolucion_id as id, c.texto as texto, "
        "min(vec_distance_cosine(v.embedding, ?)) as distance "
        "from chunks c join chunks_vec v on v.rowid = c.id "
        "join resoluciones r on r.id = c.resolucion_id "
        + (f"where {where} " if where else "")
        + "group by c.resolucion_id order by distance limit ?"
    )
    rows = conn.execute(sql, [blob, *params, n]).fetchall()
    return [
        {"id": row["id"], "score": _similarity(row["distance"]), "snippet": row["texto"]}
        for row in rows
    ]


def _knn_hits(conn, blob: bytes, where: str, params: list, n: int, total: int) -> list[dict] | None:
    """KNN with growing k, best chunk per resolution. None when k hit the cap unfilled."""
    sql = (
        "with knn as (select rowid, distance from chunks_vec where embedding match ? and k = ?) "
        "select c.resolucion_id as id, c.texto as texto, knn.distance as distance "
        "from knn join chunks c on c.id = knn.rowid "
        "join resoluciones r on r.id = c.resolucion_id "
        + (f"where {where} " if where else "")
        + "order by knn.distance"
    )
    k = max(n * 4, 64)
    while True:
        k = min(k, KNN_MAX_K, total)
        best: dict[int, dict] = {}
        for row in conn.execute(sql, [blob, k, *params]):
            if row["id"] not in best:
                best[row["id"]] = {
                    "id": row["id"], "score": _similarity(row["distance"]),
                    "snippet": row["texto"],
                }
        if len(best) >= n or k >= total:
            return list(best.values())[:n]
        if k >= KNN_MAX_K:
            return None
        k *= 4


def _semantic_hits(conn, query: str, where: str, params: list, n: int, embedder) -> list[dict]:
    total = conn.execute("select count(*) from chunks_vec").fetchone()[0]     # the passages that have a vector
    if not total or not query.strip():
        return []
    embedder = embedder or embedder_mod.get_embedder()
    # Lowercased like the chunks are when embedded (see jobs.embed.embedding_input).
    vector = embedder.embed([query.lower()])[0]
    if not vector.any():
        return []
    blob = sqlite_vec.serialize_float32(vector.tolist())
    if where:
        allowed = conn.execute(
            "select count(*) from chunks c join resoluciones r on r.id = c.resolucion_id "
            f"where {where}",
            params,
        ).fetchone()[0]
        if not allowed:
            return []
        if allowed <= SCAN_MAX_CHUNKS:
            return _scan_hits(conn, blob, where, params, n)
    hits = _knn_hits(conn, blob, where, params, n, total)
    if hits is None:
        hits = _scan_hits(conn, blob, where, params, n)
    return hits


def _resolution_rows(conn, ids: list[int]) -> dict[int, sqlite3.Row]:
    rows: dict[int, sqlite3.Row] = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for row in conn.execute(
            "select id, numero, fecha, departamento, tema, resumen, source_url, expediente "
            f"from resoluciones where id in ({','.join('?' * len(part))})",
            part,
        ):
            rows[row["id"]] = row
    return rows


# ---------------------------------------------------------------- public API

def search(
    conn,
    query: str,
    *,
    departamento: str | None = None,
    tema: str | None = None,
    entity=None,
    date_from: str | None = None,
    date_to: str | None = None,
    limit: int = 10,
    mode: str = "hybrid",
    embedder=None,
) -> list[SearchResult]:
    """Search resolutions by topic.

    mode: 'semantic' (vector KNN, best chunk per resolution), 'keyword' (FTS5 bm25) or
    'hybrid' (reciprocal rank fusion of both). `entity` is free text matched against entity
    names (or an entity id). Dates are ISO yyyy-mm-dd, inclusive. In hybrid the keyword
    side only counts documents containing every query word; keyword mode matches any
    word. `score` is cosine
    similarity for semantic, -bm25 for keyword and the RRF sum for hybrid.
    """
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}, got {mode!r}")
    _prepare(conn)
    limit = max(int(limit), 1)
    where, params = _filters(conn, departamento, tema, entity, date_from, date_to)
    if where == "0":
        return []
    depth = limit if mode != "hybrid" else max(limit * 4, 40)

    lists: list[tuple[str, float, list[dict]]] = []
    semantic: list[dict] = []
    if mode != "keyword":
        semantic = _semantic_hits(conn, query, where, params, depth, embedder)
        lists.append(("semantic", W_SEMANTIC, semantic))
    if mode == "keyword":
        lists.append(("keyword", 1.0, _keyword_hits(conn, query, where, params, depth)))
    elif mode == "hybrid":
        # Every word must match, unless nothing is embedded yet: then it is plain keyword search.
        hits = _keyword_hits(conn, query, where, params, depth, strict=bool(semantic))
        lists.append(("keyword", W_KEYWORD_ALL, hits))

    merged: dict[int, dict] = {}
    for name, weight, hits in lists:
        for rank, hit in enumerate(hits, start=1):
            entry = merged.setdefault(hit["id"], {"score": 0.0, "matched": [], "similarity": None})
            entry["matched"].append(name)
            entry["score"] += weight / (RRF_K + rank) if mode == "hybrid" else hit["score"]
            if name == "semantic":
                entry["similarity"] = round(hit["score"], 4)
            # Keyword runs after semantic: its snippet marks the matched words, so it wins.
            entry["snippet"] = _trim(hit["snippet"])
    ordered = sorted(merged.items(), key=lambda item: -item[1]["score"])[:limit]
    rows = _resolution_rows(conn, [rid for rid, _ in ordered])
    results = []
    for rid, entry in ordered:
        row = rows[rid]
        results.append(
            SearchResult(
                id=rid, numero=row["numero"], fecha=row["fecha"],
                departamento=row["departamento"], tema=row["tema"], resumen=row["resumen"],
                score=round(entry["score"], 6), snippet=entry["snippet"],
                source_url=row["source_url"], matched=entry["matched"],
                similarity=entry["similarity"],
            )
        )
    return results


def topics(conn, departamento: str | None = None) -> list[dict]:
    """Resolution counts per departamento / tema, on the canonical values.

    The source's spelling variants and the reviewed near-duplicates are already merged
    (pipeline/config/category_aliases.py); `variantes` counts the source spellings behind a row.
    """
    _prepare(conn)
    where, params = "", []
    if departamento:
        matches = _resolve_category(conn, "departamento", departamento)
        if not matches:
            return []
        where = f"where departamento_norm in ({','.join('?' * len(matches))})"
        params = matches
    rows = conn.execute(
        "select departamento_norm as departamento, tema_norm as tema, count(*) as resoluciones, "
        "min(fecha) as desde, max(fecha) as hasta, "
        "count(distinct coalesce(departamento, '') || '|' || coalesce(tema, '')) as variantes "
        f"from resoluciones {where} "
        "group by departamento_norm, tema_norm order by departamento_norm, resoluciones desc, tema_norm",
        params,
    )
    return [dict(row) for row in rows]


def category_variants(conn, column: str = "tema") -> list[dict]:
    """Canonical categories written in more than one way by the source, with each spelling."""
    if column not in CANONICAL:
        raise ValueError(f"column must be one of {tuple(CANONICAL)}")
    groups: dict[str, list[dict]] = {}
    for raw, canon, n in conn.execute(
        f"select {column}, {column}_norm, count(*) from resoluciones "
        f"where {column}_norm is not null group by 1, 2 order by 3 desc"
    ):
        groups.setdefault(canon, []).append({"valor": raw, "resoluciones": n})
    return [
        {"canonical": canon, "resoluciones": sum(v["resoluciones"] for v in variants),
         "variantes": variants}
        for canon, variants in sorted(groups.items()) if len(variants) > 1
    ]


# ---------------------------------------------------------------- entities

_VISIBLE = "{alias}.tipo not like '\\_%' escape '\\'"     # tipos starting with '_' are internal


def canonical_entity_id(conn, entity_id: int) -> int:
    """The entity that stands for `entity_id`'s alias group (itself when it has no alias row)."""
    row = conn.execute(
        "select canonical_id from entity_aliases where entity_id = ?", (entity_id,)
    ).fetchone()
    return row[0] if row else entity_id


def entity_group(conn, entity_id: int) -> list[int]:
    """Ids of every entity that stands for the same party as `entity_id`, the one shown first.

    With the actor layer (`reso aliases` fills actores / actor_entities) that is every name form of
    the actor plus the entity of its RUT; without it, the alias group, canonical first.
    """
    actor = actor_of(conn, entity_id)
    if actor is not None:
        members = actor_members(conn, actor["actor_id"])
        first = actor["entity_id"] if actor["entity_id"] in members else actor["actor_id"]
        if first in members:
            return [first, *(m for m in members if m != first)]
    canonical = canonical_entity_id(conn, entity_id)
    members = [
        row[0] for row in conn.execute(
            "select entity_id from entity_aliases where canonical_id = ? order by entity_id",
            (canonical,),
        )
    ]
    return [canonical, *members]


# ---------------------------------------------------------------- actors

ACTOR_COLUMNS = ("actor_id", "tipo", "nombre", "rut", "n_ruts", "n_variantes", "posible_persona_fisica",
                 "entity_id", "n_resoluciones")
# Where the RUT comes from and what the supplier register says about it. Returned only when not null.
RUT_COLUMNS = ("rut_fuente", "rut_valido", "rut_estado", "rut_nombre")
ACTOR_NOTE = ("resumen: one row per grupo, rol and moneda (never add different currencies; the row with "
              "moneda null counts the acts without amount; acts that amend or annul another one, modifica_a, are not added). Personnel acts are left out.")


def _rut_columns(conn) -> tuple[str, ...]:
    """RUT_COLUMNS, and the short name; none in a database `reso aliases` has not touched since they were added."""
    present = {row[1] for row in conn.execute("pragma table_info(actores)")}
    return (*RUT_COLUMNS, *(["sigla"] if "sigla" in present else [])) if present.issuperset(RUT_COLUMNS) else ()


def _actor_select(conn) -> str:
    return "select " + ", ".join(f"a.{c}" for c in (*ACTOR_COLUMNS, *_rut_columns(conn))) + " from actores a "


def _rut_info(values) -> dict:
    """The non-null RUT_COLUMNS; rut_valido only when the check digit is wrong."""
    info = {c: v for c, v in zip((*RUT_COLUMNS, "sigla"), values) if v is not None and (c != "rut_valido" or not v)}
    if "rut_valido" in info:
        info["rut_valido"] = False
    return info


def _actor_row(row) -> dict:
    actor = dict(zip(ACTOR_COLUMNS, row))
    actor["posible_persona_fisica"] = bool(actor["posible_persona_fisica"])
    actor.update(_rut_info(tuple(row)[len(ACTOR_COLUMNS):]))
    return actor


def actor_of(conn, entity_id: int) -> dict | None:
    """The actor an entity belongs to, or None (no actor layer yet, or an entity that is not a party)."""
    try:
        row = conn.execute(
            _actor_select(conn) + "join actor_entities ae on ae.actor_id = a.actor_id where ae.entity_id = ?",
            (entity_id,)).fetchone()
    except sqlite3.OperationalError:          # a database created before the actor layer
        return None
    return _actor_row(row) if row else None


def get_actor(conn, actor_id: int) -> dict | None:
    try:
        row = conn.execute(_actor_select(conn) + "where a.actor_id = ?", (actor_id,)).fetchone()
    except sqlite3.OperationalError:
        return None
    return _actor_row(row) if row else None


def actors_by_rut(conn, rut: str) -> list[dict]:
    """Actors whose RUT is `rut` (12 digits). More than one = two names claim it in the source."""
    try:
        rows = conn.execute(_actor_select(conn) + "where a.rut = ? order by a.n_resoluciones desc, a.actor_id",
                            (rut,)).fetchall()
    except sqlite3.OperationalError:
        return []
    return [_actor_row(row) for row in rows]


def actor_members(conn, actor_id: int) -> list[int]:
    return [row[0] for row in conn.execute(
        "select entity_id from actor_entities where actor_id = ? order by entity_id", (actor_id,))]


def actor_summary(conn, actor_id: int) -> list[dict]:
    """v_actor_resumen of one actor: acts per grupo, rol and currency. No personnel acts."""
    keys = ["grupo", "rol", "moneda", "n_actos", "n_con_monto", "total", "primera_fecha", "ultima_fecha"]
    out = []
    for row in map(dict, conn.execute(
            "select * from v_actor_resumen where actor_id = ? order by grupo, rol, moneda is null, moneda", (actor_id,))):
        applied = [k for k in ("n_sanciones_aplicadas", "total_sanciones_aplicadas") if k in row] \
            if row["grupo"] == "sanciones" else []
        out.append({k: row[k] for k in keys + applied})
    return out


def actor_by_year(conn, actor_id: int) -> list[dict]:
    rows = conn.execute(
        "select anio, grupo, sum(n_actos) as n_actos from v_actor_resumen_anual where actor_id = ? "
        "group by anio, grupo order by anio, grupo", (actor_id,))
    return [dict(row) for row in rows]


_ACTO_COLUMNS = ("grupo, rol, tipo_acto, subtipo, resultado, monto, moneda, fecha, numero, resolucion_id, "
                 "source_url")


def actor_actos(conn, actor_id: int, limit: int = 30, personal: bool = False) -> list[dict]:
    """The acts about one actor, newest first (v_actor_actos, or the personnel view). modifica_a, in the acts that have it: the
    award or payment whose money they state again."""
    view = "v_actor_actos_personal" if personal else "v_actor_actos"
    extra = ", modifica_a" if any(row[1] == "modifica_a" for row in conn.execute(f"pragma table_info({view})")) else ""
    rows = conn.execute(
        f"select {_ACTO_COLUMNS}{extra} from {view} where actor_id = ? order by fecha desc, resolucion_id desc limit ?",
        (actor_id, limit))
    return [{k: v for k, v in dict(row).items() if k != "modifica_a" or v} for row in rows]


MAYORES_GRUPOS = ("compras", "pagos", "gasto_observado")


def actor_largest(conn, actor_id: int, top: int = 5) -> list[dict]:
    """The largest acts of an actor by amount, per grupo and moneda: puesto 1 is the largest. Acts that state again the money of another
    are out, as in the totals."""
    try:
        rows = conn.execute(
            "select * from (select grupo, moneda, row_number() over (partition by grupo, moneda order by monto desc, fecha desc, resolucion_id) as puesto, "
            "monto, numero, fecha, licitacion, source_url from v_actor_actos where actor_id = ? and monto is not null and modifica_a is null "
            f"and grupo in ({_marks(MAYORES_GRUPOS)})) where puesto <= ? order by grupo, moneda, puesto", (actor_id, *MAYORES_GRUPOS, top))
        return [dict(row) for row in rows]
    except sqlite3.OperationalError as exc:          # views of an earlier version
        if "no such column" not in str(exc):
            raise
        return []


def actor_block(conn, actor: dict, actos_limit: int = 0, personal: bool = False) -> dict:
    """What a tool returns about an actor: identity, summary by group and, when asked, its acts.

    Personnel acts (designations, leave, disciplinary files...) are sensitive: without `personal`
    only their number is given (`personal_omitidos`), never their kind.
    """
    out = dict(actor)
    out.pop("entity_id", None)
    try:
        out["resumen"] = actor_summary(conn, actor["actor_id"])
        out["por_anio"] = actor_by_year(conn, actor["actor_id"])
        out["actos_total"] = sum(row["n_actos"] for row in out["resumen"])
        if actos_limit:
            out["actos"] = actor_actos(conn, actor["actor_id"], actos_limit)
            if mayores := actor_largest(conn, actor["actor_id"]):
                out["mayores"] = mayores
        if not conn.execute("select 1 from sqlite_master where name = 'v_actor_actos_personal'").fetchone():
            return {**out, "nota": ACTOR_NOTE}         # the sanitized copy has no personnel acts by person
        n_personal = conn.execute(
            "select count(*) from v_actor_actos_personal where actor_id = ?", (actor["actor_id"],)).fetchone()[0]
        if personal:
            out["personal"] = {
                "por_tipo": [dict(row) for row in conn.execute(
                    "select tipo_acto, count(*) as n_actos, min(fecha) as primera_fecha, max(fecha) as ultima_fecha "
                    "from v_actor_actos_personal where actor_id = ? group by 1 order by 2 desc", (actor["actor_id"],))],
                "actos": actor_actos(conn, actor["actor_id"], actos_limit or 30, personal=True),
            }
        elif n_personal:
            out["personal_omitidos"] = n_personal
    except sqlite3.OperationalError:          # the views are created by `reso facts`
        out.setdefault("resumen", [])
    out["nota"] = ACTOR_NOTE
    return out


def _attach_actor(conn, entities: list[dict]) -> None:
    """Add actor_id, actor_nombre, actor_tipo, rut and what is known about that RUT to the persona / organizacion / rut rows."""
    ids = [e["id"] for e in entities if e.get("tipo") in ("persona", "organizacion", "rut")]
    if not ids:
        return
    found: dict[int, tuple] = {}
    try:
        extra = "".join(f", a.{c}" for c in _rut_columns(conn))
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            for row in conn.execute(
                    f"select ae.entity_id, a.actor_id, a.nombre, a.tipo, a.rut{extra} from actor_entities ae "
                    f"join actores a on a.actor_id = ae.actor_id where ae.entity_id in ({_marks(part)})", part):
                found[row[0]] = tuple(row)[1:]
    except sqlite3.OperationalError:
        return
    for entity in entities:
        if entity["id"] in found:
            actor_id, nombre, tipo, rut, *info = found[entity["id"]]
            entity.update(actor_id=actor_id, actor_nombre=nombre, actor_tipo=tipo)
            about = _rut_info(info)
            if short := about.pop("sigla", None):
                entity["actor_sigla"] = short
            if rut:
                entity.update(rut=rut, **about)


def _marks(values) -> str:
    return ",".join("?" * len(values))


def _register_rut_sql(conn, text: str, tipo: str | None) -> tuple[str, list]:
    """A RUT taken from the supplier register may be in no text, hence in no entity: for a 12-digit `text`, the
    entity of the actor that has it."""
    rut = re.sub(r"[\s.-]", "", text)
    if not re.fullmatch(r"[0-9]{12}", rut) or not _rut_columns(conn):
        return "", []
    sql = (" union select a.entity_id from actores a join entities n on n.id = a.entity_id "
           "where a.rut = ? and a.rut_fuente = 'registro'")
    return (sql + " and n.tipo = ?", [rut, tipo.lower()]) if tipo else (sql, [rut])


def find_entities(conn, text: str, tipo: str | None = None, limit: int = 20) -> list[dict]:
    """Entities whose name contains every word of `text`, with how many resolutions mention each.

    Variants linked by `reso aliases` are folded into their canonical entity: a search for
    either form returns one row, counting the resolutions of the whole group, with the other
    forms listed in `variantes`.
    """
    _prepare(conn)
    condition, params = _entity_condition(text)
    condition += " and " + _VISIBLE.format(alias="e")
    if tipo:
        condition += " and e.tipo = ?"
        params.append(tipo.lower())
    order = "order by resoluciones desc, length(c.valor_norm), c.id limit ?"
    by_rut, rut_params = _register_rut_sql(conn, text, tipo)
    try:        # one row per actor: every name form of a party folds into the form the actor shows
        rows = conn.execute(
            "with canon(cid) as (select distinct case when e.tipo in ('persona', 'organizacion') "
            "then coalesce(ac.entity_id, a.canonical_id, e.id) else coalesce(a.canonical_id, e.id) end "
            "from entities e left join entity_aliases a on a.entity_id = e.id "
            "left join actor_entities ae on ae.entity_id = e.id "
            f"left join actores ac on ac.actor_id = ae.actor_id where {condition}{by_rut}) "
            "select c.id, c.tipo, c.nombre, c.valor_norm, "
            "(select count(distinct re.resolucion_id) from resolucion_entities re "
            " where re.entity_id = c.id or re.entity_id in "
            " (select entity_id from entity_aliases where canonical_id = c.id) or re.entity_id in "
            " (select m.entity_id from actor_entities mine join actor_entities m on m.actor_id = mine.actor_id "
            "  where mine.entity_id = c.id)) as resoluciones "
            "from canon join entities c on c.id = canon.cid " + order,
            [*params, *rut_params, limit],
        ).fetchall()
    except sqlite3.OperationalError:        # a database created before the actor layer
        rows = conn.execute(
            "with canon(cid) as (select distinct coalesce(a.canonical_id, e.id) from entities e "
            f"left join entity_aliases a on a.entity_id = e.id where {condition}) "
            "select c.id, c.tipo, c.nombre, c.valor_norm, "
            "(select count(distinct re.resolucion_id) from resolucion_entities re "
            " where re.entity_id = c.id or re.entity_id in "
            " (select entity_id from entity_aliases where canonical_id = c.id)) as resoluciones "
            "from canon join entities c on c.id = canon.cid " + order,
            [*params, limit],
        ).fetchall()
    out = [dict(row) for row in rows]
    _attach_variants(conn, out)
    _attach_persona_flag(conn, out)
    _attach_actor(conn, out)
    return out


PERSONA_FLAG = "posible_persona_fisica"


def _attach_persona_flag(conn, entities: list[dict]) -> None:
    """Add `posible_persona_fisica` (true / false) to the organizacion rows.

    true = the "company" may be a natural person trading under their own name (`reso aliases`
    computes it, see pipeline/transforms/persona_fisica.py). Rows of other tipos do not get
    the key, and nothing is added while the column does not exist (a database no job has
    migrated yet) or was not filled for that entity.
    """
    ids = [entity["id"] for entity in entities if entity.get("tipo") == "organizacion"]
    if not ids or PERSONA_FLAG not in {row[1] for row in conn.execute("pragma table_info(entities)")}:
        return
    flags: dict[int, int | None] = {}
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        flags.update(conn.execute(
            f"select id, {PERSONA_FLAG} from entities where id in ({_marks(part)})", part).fetchall())
    for entity in entities:
        if flags.get(entity["id"]) is not None:
            entity[PERSONA_FLAG] = bool(flags[entity["id"]])


def _attach_variants(conn, entities: list[dict]) -> None:
    """Add `variantes` (the other name forms of the party) to the entities that have any: the forms of
    the actor when the entity is the one its actor shows, else those of the alias group."""
    by_id = {entity["id"]: entity for entity in entities}
    ids = list(by_id)
    done: set[int] = set()
    try:
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            for row in conn.execute(
                "select ac.entity_id, e.id, e.nombre, ae.via from actores ac "
                "join actor_entities ae on ae.actor_id = ac.actor_id join entities e on e.id = ae.entity_id "
                f"where ac.entity_id in ({_marks(part)}) and e.id <> ac.entity_id "
                "and e.tipo in ('persona', 'organizacion') order by e.id",
                part,
            ):
                by_id[row[0]].setdefault("variantes", []).append(
                    {"id": row[1], "nombre": row[2], "metodo": row[3]}
                )
            done.update(row[0] for row in conn.execute(
                f"select entity_id from actores where entity_id in ({_marks(part)})", part))
    except sqlite3.OperationalError:          # a database created before the actor layer
        pass
    ids = [entity_id for entity_id in ids if entity_id not in done]
    for start in range(0, len(ids), 500):
        part = ids[start:start + 500]
        for row in conn.execute(
            "select a.canonical_id, e.id, e.nombre, a.method from entity_aliases a "
            f"join entities e on e.id = a.entity_id where a.canonical_id in ({_marks(part)}) "
            "order by e.id",
            part,
        ):
            by_id[row[0]].setdefault("variantes", []).append(
                {"id": row[1], "nombre": row[2], "metodo": row[3]}
            )


def get_entity(conn, entity_id: int) -> dict | None:
    """The entity shown for `entity_id`'s party (actor, else alias group), counting the resolutions of
    every form of it. `variantes` lists the other name forms (never a C.I.)."""
    group = entity_group(conn, entity_id)
    row = conn.execute(
        "select e.id, e.tipo, e.nombre, e.valor_norm, "
        "(select count(distinct resolucion_id) from resolucion_entities "
        f" where entity_id in ({_marks(group)})) as resoluciones from entities e where e.id = ?",
        (*group, group[0]),
    ).fetchone()
    if row is None:
        return None
    entity = dict(row)
    _attach_variants(conn, [entity])
    _attach_persona_flag(conn, [entity])
    _attach_actor(conn, [entity])
    return entity


def entity_resolutions(conn, entity_id: int, limit: int = 50) -> list[dict]:
    """Resolutions mentioning an entity (under any of its alias forms), newest first, with the
    roles and a context snippet."""
    group = entity_group(conn, entity_id)
    rows = conn.execute(
        "select r.id, r.numero, r.fecha, r.departamento, r.tema, r.resumen, r.source_url, "
        "group_concat(distinct re.rol) as roles, max(re.contexto) as contexto "
        "from resolucion_entities re join resoluciones r on r.id = re.resolucion_id "
        f"where re.entity_id in ({_marks(group)}) "
        "group by r.id order by r.fecha desc, r.id desc limit ?",
        (*group, limit),
    )
    out = []
    for row in rows:
        item = dict(row)
        roles = [rol for rol in (item.pop("roles") or "").split(",") if rol]
        item["roles"] = roles
        item["rol"] = ", ".join(roles)
        out.append(item)
    return out


RELATED_MIN_SUPPORT = 2          # shared resolutions needed once the entity has enough of its own
RELATED_SUPPORT_FROM = 4         # ... which is from this many resolutions on


def related_entities(conn, entity_id: int, limit: int = 20,
                     min_support: int | None = None) -> list[dict]:
    """Entities that appear with this one more than chance would explain, strongest first.

    For every other entity: compartidas = resolutions in common, resoluciones = its own total,
    lift = P(both) / (P(a) * P(b)) = compartidas * N / (mine * resoluciones). A signer present
    in most resolutions has lift close to 1 however many it shares; a supplier seen only next
    to this entity has a high one. Ranking is by score = compartidas * ln(lift): strength of
    the association times how often it was observed, so one chance co-mention does not outrank
    a repeated link. Entities sharing fewer than `min_support` resolutions are left out
    (default 2 once the entity has 4 or more resolutions, else 1), and so are those with
    lift <= 1 (no more than chance).

    Alias groups (entity_aliases) count as one entity on both sides. A resolution's own
    numero/expediente (rol 'propio'), amounts (tipo 'monto') and internal tipos ('_...') are
    never reported.
    """
    group = entity_group(conn, entity_id)
    total = conn.execute("select count(*) from resoluciones").fetchone()[0]
    mine = conn.execute(
        f"select count(distinct resolucion_id) from resolucion_entities where entity_id in ({_marks(group)})",
        group,
    ).fetchone()[0]
    if not mine or not total:
        return []
    if min_support is None:
        min_support = RELATED_MIN_SUPPORT if mine >= RELATED_SUPPORT_FROM else 1
    rows = conn.execute(
        "with mine as (select distinct resolucion_id from resolucion_entities "
        f"              where entity_id in ({_marks(group)})), "
        "shared as (select coalesce(a.canonical_id, b.entity_id) as cid, "
        "           count(distinct b.resolucion_id) as compartidas "
        "           from mine join resolucion_entities b on b.resolucion_id = mine.resolucion_id "
        "           left join entity_aliases a on a.entity_id = b.entity_id "
        f"           where b.entity_id not in ({_marks(group)}) and b.rol <> 'propio' "
        "           group by cid having count(distinct b.resolucion_id) >= ?) "
        "select e.id, e.tipo, e.nombre, e.valor_norm, shared.compartidas, "
        "(select count(distinct resolucion_id) from resolucion_entities "
        " where entity_id = e.id or entity_id in "
        " (select entity_id from entity_aliases where canonical_id = e.id)) as resoluciones "
        "from shared join entities e on e.id = shared.cid "
        "where e.tipo <> 'monto' and " + _VISIBLE.format(alias="e"),
        (*group, *group, min_support),
    ).fetchall()
    out = []
    for row in rows:
        item = dict(row)
        lift = item["compartidas"] * total / (mine * item["resoluciones"])
        if lift <= 1.0:
            continue
        item["lift"] = round(lift, 2)
        item["score"] = round(item["compartidas"] * math.log(lift), 3)
        out.append(item)
    out.sort(key=lambda e: (-e["score"], -e["compartidas"], e["resoluciones"], e["id"]))
    out = out[:limit]
    _attach_persona_flag(conn, out)
    return out


ENTITY_WEIGHT = 0.6
SIMILARITY_WEIGHT = 0.4
_RELATED_DF_CAP = 5000


def related_resolutions(conn, resolucion_id: int, limit: int = 10) -> list[dict]:
    """Other resolutions related to one, each with the reasons.

    score = 0.6 * entity part + 0.4 * cosine similarity of the two chunk-0 vectors
    (resumen + opening). Entity part: each shared entity weighs log(N / df), so an entity
    mentioned everywhere counts for nothing and a rare one for a lot; the weights are summed
    and squashed to 0..1. Amounts never count. A link through a resolution's own
    numero/expediente (rol 'propio': one cites the other, or both act on the same
    expediente) is kept and labelled in `why`, because it is the strongest relation there
    is; an entity that is 'propio' on both sides only counts for expedientes.
    """
    total = conn.execute("select count(*) from resoluciones").fetchone()[0]
    if total < 2:
        return []

    # Entities of the source resolution, with document frequency.
    mine = conn.execute(
        "select e.id, e.tipo, e.nombre, group_concat(distinct a.rol) as roles, "
        "(select count(distinct resolucion_id) from resolucion_entities "
        " where entity_id = e.id) as df "
        "from resolucion_entities a join entities e on e.id = a.entity_id "
        "where a.resolucion_id = ? and e.tipo <> 'monto' group by e.id",
        (resolucion_id,),
    ).fetchall()
    weights: dict[int, float] = {}
    info: dict[int, sqlite3.Row] = {}
    for row in mine:
        if row["df"] < 2 or row["df"] > _RELATED_DF_CAP:
            continue
        weight = math.log(total / row["df"])
        if weight > 0:
            weights[row["id"]] = weight
            info[row["id"]] = row

    shared: dict[int, list[dict]] = {}
    entity_ids = list(weights)
    for start in range(0, len(entity_ids), 500):
        part = entity_ids[start:start + 500]
        for row in conn.execute(
            "select resolucion_id, entity_id, group_concat(distinct rol) as roles "
            "from resolucion_entities "
            f"where entity_id in ({','.join('?' * len(part))}) and resolucion_id <> ? "
            "group by resolucion_id, entity_id",
            [*part, resolucion_id],
        ):
            ent = info[row["entity_id"]]
            my_roles = (ent["roles"] or "").split(",")
            their_roles = (row["roles"] or "").split(",")
            mine_own = my_roles == ["propio"]
            theirs_own = their_roles == ["propio"]
            if mine_own and theirs_own and ent["tipo"] != "expediente":
                continue
            if mine_own and theirs_own:
                link = "mismo expediente"
            elif theirs_own:
                link = "cita a esa resolución"
            elif mine_own:
                link = "citada por esa resolución"
            else:
                link = "mención compartida"
            shared.setdefault(row["resolucion_id"], []).append(
                {
                    "id": ent["id"], "tipo": ent["tipo"], "nombre": ent["nombre"],
                    "vinculo": link, "peso": round(weights[ent["id"]], 3),
                }
            )

    # Vector side: nearest chunk-0 neighbours of the source's chunk 0.
    similarity: dict[int, float] = {}
    source_vec = conn.execute(
        "select v.embedding from chunks c join chunks_vec v on v.rowid = c.id "
        "where c.resolucion_id = ? and c.seq = 0",
        (resolucion_id,),
    ).fetchone()
    if source_vec is not None:
        blob = source_vec[0]
        n_vec = conn.execute("select count(*) from chunks_vec").fetchone()[0]
        k = min(max(limit * 20, 200), KNN_MAX_K, n_vec)
        for row in conn.execute(
            "with knn as (select rowid, distance from chunks_vec where embedding match ? and k = ?) "
            "select c.resolucion_id as id, knn.distance as distance from knn "
            "join chunks c on c.id = knn.rowid where c.seq = 0 and c.resolucion_id <> ?",
            (blob, k, resolucion_id),
        ):
            similarity[row["id"]] = _similarity(row["distance"])
        missing = [rid for rid in shared if rid not in similarity]
        for start in range(0, len(missing), 500):
            part = missing[start:start + 500]
            for row in conn.execute(
                "select c.resolucion_id as id, vec_distance_cosine(v.embedding, ?) as distance "
                "from chunks c join chunks_vec v on v.rowid = c.id "
                f"where c.seq = 0 and c.resolucion_id in ({','.join('?' * len(part))})",
                [blob, *part],
            ):
                similarity[row["id"]] = _similarity(row["distance"])

    half = math.log(total) / 2 or 1.0
    scored = []
    for rid in set(shared) | set(similarity):
        entities = sorted(shared.get(rid, []), key=lambda e: -e["peso"])
        weight_sum = sum(e["peso"] for e in entities)
        entity_part = weight_sum / (weight_sum + half) if weight_sum else 0.0
        sim = similarity.get(rid)
        score = ENTITY_WEIGHT * entity_part + SIMILARITY_WEIGHT * max(sim or 0.0, 0.0)
        scored.append((score, rid, entities, sim))
    scored.sort(key=lambda item: (-item[0], item[1]))
    scored = scored[:limit]
    rows = _resolution_rows(conn, [rid for _, rid, _, _ in scored])
    out = []
    for score, rid, entities, sim in scored:
        row = rows[rid]
        out.append(
            {
                "id": rid, "numero": row["numero"], "fecha": row["fecha"],
                "departamento": row["departamento"], "tema": row["tema"],
                "resumen": row["resumen"], "source_url": row["source_url"],
                "score": round(score, 4),
                "why": {
                    "shared_entities": entities,
                    "similarity": round(sim, 4) if sim is not None else None,
                },
            }
        )
    return out


def find_resolucion(conn, numero_or_id) -> dict | None:
    """Look a resolution up by numero ('925/26/5110') or, for plain digits, by id."""
    text = str(numero_or_id).strip()
    row = conn.execute(
        "select id, numero, fecha, departamento, tema, resumen, expediente, source_url "
        "from resoluciones where numero = ? order by fecha desc limit 1",
        (text,),
    ).fetchone()
    if row is None and text.isdigit():
        row = conn.execute(
            "select id, numero, fecha, departamento, tema, resumen, expediente, source_url "
            "from resoluciones where id = ?",
            (int(text),),
        ).fetchone()
    return dict(row) if row else None


STATS_TABLES = (
    "raw_documents", "resoluciones", "chunks", "chunks_vec", "entities",
    "resolucion_entities", "entity_extractions", "entity_aliases", "pipeline_runs",
)


def stats(conn, runs: int = 10) -> dict:
    """Row counts per table, date range of the resolutions and the latest pipeline runs."""
    counts = {
        table: conn.execute(f"select count(*) from {table}").fetchone()[0]
        for table in STATS_TABLES
    }
    dates = conn.execute("select min(fecha), max(fecha) from resoluciones").fetchone()
    by_type = {
        row[0]: row[1]
        for row in conn.execute("select tipo, count(*) from entities group by tipo order by 2 desc")
    }
    last_runs = [
        dict(row)
        for row in conn.execute(
            "select id, job_name, started_at, finished_at, status, metrics "
            "from pipeline_runs order by id desc limit ?",
            (runs,),
        )
    ]
    return {
        "tables": counts,
        "fecha_desde": dates[0],
        "fecha_hasta": dates[1],
        "entities_por_tipo": by_type,
        "pipeline_runs": last_runs,
    }
