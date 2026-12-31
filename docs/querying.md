# Querying the resolutions

One set of tools (`pipeline/tools/core.py`, the `TOOLS` registry) answers questions over
`data/resoluciones.db`. The same ten tools are reachable three ways:

| From | How |
|---|---|
| Shell | `reso sql "select ..."`, `reso tool NAME '{json args}'`, plus `reso search / topics / entity / related` |
| Claude Code or any MCP client | `reso mcp` (stdio server), see [MCP](#mcp) |
| Python / a chatbot | `from pipeline.tools import TOOLS, call_tool, tool_specs` |

Everything is read-only: each call opens the database with `mode=ro`, so it is safe to query
while `reso crawl` / `reso embed` are writing.

## Three ways to ask

| Style | Good for | Tools |
|---|---|---|
| **Logic** (SQL) | exact counts, group by, joins, date ranges, "which / how many / top N" | `sql_query`, `count_resoluciones`, `list_topics`, `entity_resolutions` |
| **Text** (FTS5) | exact words, names, numbers, expedientes, legal terms | `search_resoluciones` mode `keyword`, `count_resoluciones` with a query, `resoluciones_fts match` in SQL |
| **Semantic** (vectors) | a topic phrased in your own words, when you do not know the official wording | `search_resoluciones` mode `semantic` / `hybrid`, `count_resoluciones` mode `semantic` |

A count question usually needs two steps: *find the wording* with semantic search, then
*count it exactly* with keywords or SQL. A semantic count is an estimate and is labelled as
such (`count_kind: "approximate"`); a keyword or filter count is exact (`count_kind: "exact"`)
but only counts what was crawled: check the date range first.

## The tools

| Tool | Arguments | Returns |
|---|---|---|
| `describe_schema` | `top_n` | tables, columns, row counts, date range, resolutions per year, departamento / tema values, entity tipos and roles, query-writing notes |
| `sql_query` | `sql`, `params`, `max_rows` | `columns`, `rows`, `truncated`, `cells_truncated`; one read-only statement, ~10 s, 200 rows, cells cut at 2000 chars |
| `search_resoluciones` | `query`, `mode`, `departamento`, `tema`, `entity`, `date_from`, `date_to`, `limit` | ranked resolutions with snippet and `source_url` (a list, not a total) |
| `count_resoluciones` | same filters, plus `match` (`all` / `any` / `raw`), `min_similarity`, `top_n` | `total`, `by_year`, `by_departamento`, `by_tema`, `sample`, and `meaning`: what exactly was counted |
| `get_resolucion` | `numero_or_id`, `max_chars` | the full record: text, entities grouped by tipo, `source_url` |
| `find_entities` | `text`, `tipo`, `limit` | entities whose name contains every word, with how many resolutions mention each |
| `entity_resolutions` | `entity_id` or `name`, `limit` | resolutions mentioning the entity, with its roles and context |
| `related_entities` | `entity_id` or `name`, `limit` | entities appearing in the same resolutions |
| `related_resolutions` | `numero_or_id`, `limit` | related resolutions and why (shared entities, similarity) |
| `list_topics` | `departamento`, `limit` | departamento / tema catalogue with counts and date ranges |

Failures come back as `{"error": {"type", "message", "hint"}}` (never an exception), with the
SQLite message when there is one, so a model can correct its query and retry.

`reso tool` with no arguments prints this list from the registry itself.

## Data model in one minute

- `resoluciones`: `id, numero, expediente, departamento, tema, fecha (yyyy-mm-dd), resumen, texto, firmante, source_url`.
- `resoluciones_fts`: FTS5 over `numero, resumen, tema, texto`; `rowid = resoluciones.id`.
- `entities (id, tipo, valor_norm, nombre)` and `resolucion_entities (resolucion_id, entity_id, rol, contexto)`.
  - `tipo`: persona, organizacion, unidad, expediente, resolucion, norma, ci, rut, padron,
    matricula, monto, licitacion. Tipos starting with `_` are internal markers: exclude them.
  - `rol`: `propio` is the resolution's own numero / expediente (a self-reference: exclude it
    when asking "what cites X"), `cita`, `proveedor`, `funcionario`, `firmante`, `ciudadano`,
    `pasante`, `nomina`, or empty.
  - `valor_norm` is UPPERCASE without accents; match names there.
- `chunks` + `chunks_vec`: the embedded text pieces (`chunks_vec.rowid = chunks.id`).
- `reso_norm(text)` is available in `sql_query`: uppercase, accents stripped. The source writes
  the same departamento with and without accents, so compare with
  `reso_norm(departamento) = 'ASESORIA JURIDICA'` (the non-SQL tools already do this).

FTS5 `MATCH` syntax (tokenizer `unicode61 remove_diacritics`: case and accents are ignored):

| Expression | Matches |
|---|---|
| `altura excepcion` | both words (implicit AND) |
| `altura OR tolerancia`, `multa NOT transito` | boolean, operators in capitals |
| `"permiso de construccion"` | the exact phrase |
| `exonera*` | prefix: exonerar, exoneración, exonerado (there is no stemming) |
| `NEAR(altura excepcion, 15)` | both words within 15 tokens |
| `resumen: licitacion`, `{resumen tema}: multa` | only in those columns |
| `"925/26"`, `"2026-1071-98-000293"` | tokens with punctuation go in double quotes |

## Worked examples

All of these run against the current database (`uv run reso ...`).

### 1. Logic: resolutions per departamento

```bash
uv run reso sql "select reso_norm(departamento) as departamento, count(*) as n
                 from resoluciones group by 1 order by n desc limit 10"
```

```
departamento                           n
------------------------------------  --
SECRETARIA GENERAL                    62
GESTION HUMANA Y RECURSOS MATERIALES  32
ASESORIA JURIDICA                     30
...
```

The numbers grow with the crawl. `--json` prints the raw tool result instead of a table.

### 2. Logic: what is covered (always check before quoting a count)

```bash
uv run reso sql "select substr(fecha,1,4) as anio, count(*) as n, min(fecha) as desde, max(fecha) as hasta
                 from resoluciones group by 1 order by 1"
```

### 3. Logic: topics of one departamento in a date range

```bash
uv run reso sql "select tema, count(*) as n from resoluciones
                 where reso_norm(departamento) = ? and fecha between ? and ?
                 group by 1 order by n desc limit 15" \
  -p "SECRETARIA GENERAL" -p 2026-12-01 -p 2026-12-31
```

The same through the counting tool, which also resolves a partial name (`'secretaria'`):

```bash
uv run reso tool count_resoluciones '{"departamento": "secretaria general", "date_from": "2026-12-01", "date_to": "2026-12-31"}'
```

### 4. Text: exact keyword count, by year

"How many resolutions talk about a height exception?" Count the wording, with synonyms and
prefixes, and get the year / departamento / tema breakdown plus a sample to read:

```bash
uv run reso tool count_resoluciones '{"query": "altura* AND (excepcion* OR tolerancia* OR \"mayor altura\")", "match": "raw"}'
```

`count_kind` is `exact` and `meaning` spells out that it counts wording, not meaning (and the
total is 0 until the crawl has reached resolutions with that wording). The same
in plain SQL:

```bash
uv run reso sql "select substr(r.fecha,1,4) as anio, count(*) as n
                 from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid
                 where resoluciones_fts match ? group by 1 order by 1" \
  -p 'altura* AND (excepcion* OR tolerancia* OR "mayor altura")'
```

### 5. Semantic: find the wording first, then estimate

```bash
uv run reso search "edificio que supera la altura máxima permitida" --mode semantic --limit 5
uv run reso tool count_resoluciones '{"query": "excepción para construir un edificio más alto que lo permitido", "mode": "semantic", "min_similarity": 0.6}'
```

The second call returns `count_kind: "approximate"`, the count at several thresholds
(`by_min_similarity`), the best matches (`sample`) and the weakest ones still counted
(`weakest_counted`). Read those: if the weakest are off-topic, raise `min_similarity`. Use
the vocabulary found here to write the exact query of example 4.

### 6. Text + filters: keyword search inside a departamento

```bash
uv run reso search "multa reincidencia" --mode keyword --depto "secretaria general" --from 2026-12-01 --limit 5
uv run reso sql "select r.numero, r.fecha, r.tema, snippet(resoluciones_fts, 3, '[', ']', ' … ', 12) as donde
                 from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid
                 where resoluciones_fts match ? order by bm25(resoluciones_fts) limit 5" \
  -p 'NEAR(multa reincidencia, 12)'
```

### 7. Entities: companies appearing as supplier, by departamento

```bash
uv run reso sql "select reso_norm(r.departamento) as departamento, e.nombre as empresa,
                        count(distinct r.id) as resoluciones
                 from resolucion_entities re
                 join entities e on e.id = re.entity_id
                 join resoluciones r on r.id = re.resolucion_id
                 where e.tipo = 'organizacion' and re.rol = 'proveedor'
                 group by 1, e.id order by resoluciones desc limit 20"
```

For awards specifically, intersect with the text: add
`and r.id in (select rowid from resoluciones_fts where resoluciones_fts match 'adjudic*')`,
or filter `r.tema` after looking at `reso topics`. Entities come from conservative rules
(precise, not exhaustive), so cross-check a name with FTS as in example 8.

### 8. Entities: everything about a person or company

```bash
uv run reso tool find_entities '{"text": "servicio", "tipo": "unidad", "limit": 5}'
uv run reso tool entity_resolutions '{"entity_id": 1, "limit": 5}'
uv run reso tool related_entities '{"entity_id": 1, "limit": 10}'
```

`find_entities` returns ids; `entity_resolutions` takes `entity_id` or a `name` (when a name
is ambiguous the candidates come back in the error so one can be picked). A name that has no
entity row can still be counted in the text:

```bash
uv run reso tool count_resoluciones '{"query": "\"intendencia de montevideo\"", "match": "raw"}'
```

### 9. Entities + logic: most cited norms, and the amounts in one tema

```bash
uv run reso sql "select e.nombre as norma, count(distinct re.resolucion_id) as resoluciones
                 from entities e join resolucion_entities re on re.entity_id = e.id
                 where e.tipo = 'norma' group by e.id order by resoluciones desc limit 10"
uv run reso sql "select r.tema, count(distinct r.id) as resoluciones, count(*) as montos
                 from resolucion_entities re
                 join entities e on e.id = re.entity_id and e.tipo = 'monto'
                 join resoluciones r on r.id = re.resolucion_id
                 where e.valor_norm like 'UR %' group by 1 order by resoluciones desc limit 10"
```

### 10. Follow a case: read one resolution and what relates to it

```bash
uv run reso sql "select numero, fecha, tema from resoluciones order by fecha desc, id desc limit 3"
uv run reso tool get_resolucion '{"numero_or_id": "1", "max_chars": 1500}'
uv run reso tool related_resolutions '{"numero_or_id": "1", "limit": 5}'
```

`numero_or_id` accepts a numero (`925/26/5110`), an internal id or an expediente.

### 11. Semantic search in raw SQL (rarely needed)

`search_resoluciones` is the normal door. `chunks_vec` is still queryable, e.g. the passages
nearest to an existing chunk:

```bash
uv run reso sql "select c.resolucion_id, round(1 - knn.distance, 3) as similitud, substr(c.texto, 1, 90) as texto
                 from (select rowid, distance from chunks_vec
                       where embedding match (select embedding from chunks_vec order by rowid limit 1) and k = 5) knn
                 join chunks c on c.id = knn.rowid order by knn.distance"
```

## What `sql_query` allows

One statement, reading only. Enforced in layers, each sufficient for the main database:

1. the file is opened `file:...?mode=ro` (a separate connection per call);
2. `pragma query_only = on` and `SQLITE_LIMIT_ATTACHED = 0` (no `ATTACH`, no `VACUUM INTO`);
3. an authorizer that allows only SELECT / READ / functions / a list of read-only pragmas and
   denies everything else (INSERT, UPDATE, DELETE, DDL, transactions, other pragmas,
   `load_extension`);
4. Python's `sqlite3` refuses more than one statement per call.

Limits: a progress handler stops the query after `RESO_SQL_TIMEOUT` seconds (default 10);
`max_rows` (default 200, at most 2000) with `truncated: true` when more rows exist; text cells
are cut at 2000 characters and blobs are replaced by their size (`cells_truncated: true`); no
single value may exceed 5 MB.

## MCP

`reso mcp` serves the registry over stdio (MCP Python SDK v2). Register it in Claude Code by
copying `.mcp.json.example` to `.mcp.json` with the repository path:

```json
{
  "mcpServers": {
    "resoluciones": {
      "command": "uv",
      "args": ["run", "--directory", "/absolute/path/to/resoluciones", "reso", "mcp"]
    }
  }
}
```

or `claude mcp add resoluciones -- uv run --directory /absolute/path/to/resoluciones reso mcp`.
The embedding model is loaded in the background at start (`--no-warm` to skip), so the first
semantic call does not pay for it. Set `RESO_DB_PATH` to point at another database.

## From Python

```python
from pipeline.tools import call_tool, tool_specs

tool_specs("anthropic")   # [{name, description, input_schema}], also "openai" and "mcp"
call_tool("count_resoluciones", {"query": "licitación adjudic*", "match": "raw", "date_from": "2024-01-01"})
```

`call_tool` validates the arguments against the schema, never raises, and adds `elapsed_ms`.
