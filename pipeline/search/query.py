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
import unicodedata
from dataclasses import asdict, dataclass, field

import sqlite_vec

from pipeline.transforms import embedder as embedder_mod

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

def norm(text) -> str:
    """Uppercase without accents, whitespace collapsed. Same shape as entities.valor_norm."""
    if text is None:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(ch for ch in decomposed if not unicodedata.combining(ch))
    return " ".join(stripped.upper().split())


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
    """Stored values of departamento/tema matching user text, ignoring case and accents.

    Exact matches win; without one, substring matches are used ('taxi' -> 'PERMISOS DE TAXI').
    """
    wanted = norm(value)
    values = [
        row[0]
        for row in conn.execute(
            f"select distinct {column} from resoluciones where {column} is not null"
        )
    ]
    exact = [v for v in values if norm(v) == wanted]
    return exact or [v for v in values if wanted in norm(v)]


def _entity_condition(entity, alias: str = "e") -> tuple[str, list]:
    """SQL condition on the entities table for free text (every word must appear) or an id."""
    if isinstance(entity, int):
        return f"{alias}.id = ?", [entity]
    tokens = _WORD.findall(norm(entity))
    if not tokens:
        return "0", []
    parts, params = [], []
    for token in tokens:
        parts.append(
            f"({alias}.valor_norm like ? escape '\\' or reso_norm({alias}.nombre) like ? escape '\\')"
        )
        params += [_like(token), _like(token)]
    return " and ".join(parts), params


def _filters(conn, departamento, tema, entity, date_from, date_to) -> tuple[str, list]:
    """WHERE fragment over alias r ('' when unfiltered) and its parameters."""
    clauses: list[str] = []
    params: list = []
    for column, value in (("departamento", departamento), ("tema", tema)):
        if value:
            matches = _resolve_category(conn, column, value)
            if not matches:
                return "0", []
            clauses.append(f"r.{column} in ({','.join('?' * len(matches))})")
            params += matches
    if entity is not None and entity != "":
        condition, entity_params = _entity_condition(entity)
        clauses.append(
            "r.id in (select re.resolucion_id from resolucion_entities re "
            f"join entities e on e.id = re.entity_id where {condition})"
        )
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
    total = conn.execute("select count(*) from chunks").fetchone()[0]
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
    """Resolution counts per departamento / tema (the source's own categories)."""
    _prepare(conn)
    where, params = "", []
    if departamento:
        matches = _resolve_category(conn, "departamento", departamento)
        if not matches:
            return []
        where = f"where departamento in ({','.join('?' * len(matches))})"
        params = matches
    rows = conn.execute(
        "select departamento, tema, count(*) as resoluciones, min(fecha) as desde, "
        f"max(fecha) as hasta from resoluciones {where} "
        "group by departamento, tema order by departamento, resoluciones desc, tema",
        params,
    )
    return [dict(row) for row in rows]


def find_entities(conn, text: str, tipo: str | None = None, limit: int = 20) -> list[dict]:
    """Entities whose name contains every word of `text`, with how many resolutions mention each."""
    _prepare(conn)
    condition, params = _entity_condition(text)
    if tipo:
        condition += " and e.tipo = ?"
        params.append(tipo.lower())
    rows = conn.execute(
        "select e.id, e.tipo, e.nombre, e.valor_norm, "
        "count(distinct re.resolucion_id) as resoluciones "
        "from entities e left join resolucion_entities re on re.entity_id = e.id "
        f"where {condition} group by e.id "
        "order by resoluciones desc, length(e.valor_norm), e.id limit ?",
        [*params, limit],
    )
    return [dict(row) for row in rows]


def get_entity(conn, entity_id: int) -> dict | None:
    row = conn.execute(
        "select e.id, e.tipo, e.nombre, e.valor_norm, "
        "(select count(distinct resolucion_id) from resolucion_entities "
        " where entity_id = e.id) as resoluciones from entities e where e.id = ?",
        (entity_id,),
    ).fetchone()
    return dict(row) if row else None


def entity_resolutions(conn, entity_id: int, limit: int = 50) -> list[dict]:
    """Resolutions mentioning an entity, newest first, with the roles and a context snippet."""
    rows = conn.execute(
        "select r.id, r.numero, r.fecha, r.departamento, r.tema, r.resumen, r.source_url, "
        "group_concat(distinct re.rol) as roles, max(re.contexto) as contexto "
        "from resolucion_entities re join resoluciones r on r.id = re.resolucion_id "
        "where re.entity_id = ? group by r.id order by r.fecha desc, r.id desc limit ?",
        (entity_id, limit),
    )
    out = []
    for row in rows:
        item = dict(row)
        roles = [rol for rol in (item.pop("roles") or "").split(",") if rol]
        item["roles"] = roles
        item["rol"] = ", ".join(roles)
        out.append(item)
    return out


def related_entities(conn, entity_id: int, limit: int = 20) -> list[dict]:
    """Entities appearing in the same resolutions, most shared resolutions first.

    A resolution's own numero/expediente (rol 'propio') and amounts (tipo 'monto') are not
    reported as related. Ties go to the rarer entity, which is the more specific link.
    """
    rows = conn.execute(
        "with mine as (select distinct resolucion_id from resolucion_entities where entity_id = ?) "
        "select e.id, e.tipo, e.nombre, e.valor_norm, "
        "count(distinct b.resolucion_id) as compartidas, "
        "(select count(distinct resolucion_id) from resolucion_entities "
        " where entity_id = e.id) as resoluciones "
        "from mine join resolucion_entities b on b.resolucion_id = mine.resolucion_id "
        "join entities e on e.id = b.entity_id "
        "where b.entity_id <> ? and b.rol <> 'propio' and e.tipo <> 'monto' "
        "group by e.id order by compartidas desc, resoluciones asc, e.id limit ?",
        (entity_id, entity_id, limit),
    )
    return [dict(row) for row in rows]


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
    "resolucion_entities", "pipeline_runs",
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
