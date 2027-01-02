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
| `sql_query` | `sql`, `params`, `max_rows` | `columns`, `rows`, `truncated`, `cells_truncated`, and for a whole grouped result `totales_de_la_consulta`, `subtotales_de_la_consulta` (per key; each list covers the whole query) and `subtotales_cruzados` (per pair of keys, when there are three or more: the breakdown of one value), `por_actor_clase` (a result by `actor_tipo`, with sole proprietors apart), `oficinas` (names of the office codes in the numbers); one read-only statement, ~10 s, 200 rows, cells cut at 2000 chars |
| `search_resoluciones` | `query`, `mode`, `departamento`, `tema`, `entity`, `date_from`, `date_to`, `limit` | ranked resolutions with snippet and `source_url` (a list, not a total) |
| `count_resoluciones` | same filters, plus `match` (`all` / `any` / `raw`), `min_similarity`, `top_n` | `total`, `by_year`, `by_departamento`, `by_tema`, `sample`, and `meaning`: what exactly was counted |
| `get_resolucion` | `numero_or_id`, `max_chars` | the full record: text, entities grouped by tipo, `source_url` |
| `find_entities` | `text`, `tipo`, `limit` | entities whose name contains every word, with how many resolutions mention each, their actor, its RUT and where that RUT comes from (`rut_fuente`) |
| `entity_resolutions` | `entity_id`, `name`, `rut` or `actor_id`; `limit`, `incluir_personal` | resolutions mentioning the entity under any spelling, with its roles and context, plus `actor`: what was decided about it per group and currency |
| `related_entities` | `entity_id`, `name`, `rut` or `actor_id`; `limit` | entities appearing in the same resolutions |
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
  `departamento_norm = 'ASESORIA JURIDICA'` (the non-SQL tools already do this).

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
uv run reso sql "select departamento_norm as departamento, count(*) as n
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
                 where departamento_norm = ? and fecha between ? and ?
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
uv run reso sql "select r.departamento_norm as departamento, e.nombre as empresa,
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

A grouped result that is complete carries its totals (`pipeline/tools/totals.py`): counts and sums are added from the rows, and a
`count(distinct ...)` or an average is asked again without the groups, only after a query of less than 1 s. Amounts are totalled per
`moneda`, or not at all when the query does not fix it. `totales_ms` is the time it took. No totals with `having`, `union`, or a `limit` that was reached.

One statement, reading only. Enforced in layers, each sufficient for the main database:

1. the file is opened `file:...?mode=ro` (a separate connection per call);
2. `pragma query_only = on` and `SQLITE_LIMIT_ATTACHED = 0` (no `ATTACH`, no `VACUUM INTO`);
3. an authorizer that allows only SELECT / READ, the functions of an allowlist (`_FUNCTIONS` in
   `pipeline/tools/core.py`) and a list of read-only pragmas, and denies everything else;
4. Python's `sqlite3` refuses more than one statement per call.

Over HTTP there is more: no pragma at all, and only the tables, views and indexes listed in
`pipeline/tools/public.py` (not `sqlite_master`, `pragma_*`, `dbstat`, `json_each`, the `_data` / `_idx`
tables of the indexes, or the bookkeeping tables, which are not in that file anyway). A statement is first
compiled as `EXPLAIN`, where every table name comes from the caller, and then run. **A new table of the
schema goes in one of the two lists of `public.py`** (a test fails until it does).

Limits: a progress handler stops the query after `RESO_SQL_TIMEOUT` seconds (default 10);
`max_rows` (default 200, at most 2000) with `truncated: true` when more rows exist; text cells
are cut at 2000 characters and blobs are replaced by their size (`cells_truncated: true`); no
single value may exceed 1 MB. SQLite's own limits are low too: 50,000 characters of SQL, 200 columns,
expressions 200 deep, 50 terms in a `union`, `LIKE` patterns of 1,000 characters. Rows are read one at a
time: with a size cap (HTTP) a result a little over it comes back with the rows that fit, `truncated: true`
and a `note`; one more than 3 times over is the error `result_too_large`.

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

## Structured facts

After a fix to the entity rules that keeps the extractor version, `uv run reso entities --recheck`
re-stores only the resolutions whose mentions changed (entity ids, aliases and actors of the rest are
kept); run `reso aliases` and `reso facts` after it.

`uv run reso facts` (rule-based, no model; `--limit N`, `--rebuild`) classifies every resolution
and stores what it *is*, so counts do not depend on keyword luck. It runs after `reso entities`
in the crawl loop and only reprocesses resolutions that are new, re-parsed, or classified by an
older rule version.

| Table | One row per | Main columns |
|---|---|---|
| `actos` | resolution | `organo_emisor`, `tipo_acto`, `subtipo`, `etapa`, `resultado`, `decreto_numero`, `resolucion_origen`, `monto`, `moneda`, `beneficiario_nombre`, `beneficiario_entity_id`, `n_personas`, `caso_clave`, `confianza`, `reglas` |
| `entities` (flag) | organization | `posible_persona_fisica`: 1 = the "company" may be a natural person trading under their own name (sole proprietor), 0 = not; filled by `reso aliases` |
| `acto_urbanismo` | building-parameter act | `tipo_modificacion`, `supera_altura`, `regimen_altura`, `altura_reglamentaria_m`, `altura_propuesta_m`, `niveles`, `padrones`, `precio_compensatorio` (UI), `exoneracion_pct` |
| `acto_expropiacion` | expropriation act (facts-v6) | `tramite` (designacion, modificacion, indemnizacion, desafectacion, otros), `padrones`, `destino`; read it through `v_expropiaciones` |
| `organos` | issuing office | `codigo` (`INTENDENTE` or the numero suffix), `nombre` |
| `multas_transito` | traffic fine printed in a bulk list | `matricula`, `articulo`, `descripcion`, `categoria`, `banda_velocidad`, `monto_ur`, `descargos` |
| `multas_transito_docs` | bulk fine list | `filas`, `lineas_tabla`, `fila_max`, `completo` |
| `multas_matriculas` | plate | the counts of `v_multas_top_matriculas`, kept because grouping every fine row takes longer than the query limit; `reso facts` counts them again when a list is added, re-read, deleted or found to be a copy |

- `etapa`: `proyecto_decreto` (sent to the Junta Departamental), `promulgacion` (the decree came
  back and is enacted), `directa` (the Intendente decides), `delegada` (an office decides).
- `resultado`: `no_hace_lugar`, `no_accede`, `deniega`, `parcial`, `hace_lugar`, `accede`, `revoca`,
  `deja_sin_efecto`, `prorroga`, `modifica`, `sanciona`, `autoriza`, `remite_junta`, `otros`.
- `caso_clave` is the expediente (`EXP:...`; else `DEC:` decree number, else `RES:` numero). A decree
  project and its promulgation share it, so **count cases, not rows**: `count(distinct caso_clave)`
  or the `v_casos` / `v_excepciones_*` views. An expediente can also hold another kind of act
  (typically the later "reiteración de gasto"), so filter by `tipo_acto` first.
- `confianza` is `baja` for `tipo_acto = 'otros'` and `media` when only the tema or no clear verb
  decided. `reglas` says which rules fired.
- `accion` and `motivo` (facts-v3). Closures: `accion` = clausura | levantamiento | modificacion |
  prorroga | otros, `motivo` = falta_habilitacion | habilitacion_alimentaria | ruidos_molestos |
  espectaculos_publicos | seguridad | uso_no_autorizado | otros (a lifting takes it from the closure it
  names; null when that one is not loaded). Transport permits: `subtipo` = taxi | remise, `accion` =
  transferencia | formalizacion | continuidad | vigencia | revocacion | sancion | vehiculo | subsidio |
  modificacion | otros. Fines: `motivo` = `subtipo`. Reiterations: `motivo` = their grounds joined with
  a comma, one row each in `acto_motivos` / `v_gasto_observado_motivos` (tocaf_33, tocaf_13, tocaf_15,
  tocaf_otro, constitucion_86, constitucion_211_ejecucion, digesto_d30, observacion_previa,
  no_indicado): `select motivo, count(*) from v_gasto_observado_motivos group by 1`.
  Since facts-v4 a closure validated ("Convalidar la clausura dispuesta por el Servicio ...") has
  `accion` = clausura, "se levanta provisoriamente ..." is a levantamiento, and a ground the delegate
  glosses ("por el artículo 33 del TOCAF (Procedimiento)") is read wherever it stands in the text; an
  article cited as the basis of the purchase ("al amparo del artículo 33, literal D") is never a ground.
- `actos.duplicado_de` (facts-v5): the source publishes some resolutions twice, same numero, date,
  summary and text under another document id. The copy with the lowest id counts (`duplicado_de` null);
  every view leaves the others out, so amounts add up once. A numero given to two different resolutions
  is not a copy: both stay.
- facts-v6. The party of a `prescripcion` is who asked for it, read in the VISTO ("la gestión del Sr. X", "X en
  representación de Y": Y), because the summary only has the plate or the account; `reglas` has `parte:visto`. An act
  without a party is not linked, which never means that no company or person was in it.
  `exoneracion_pct` is also 100 when the act exempts in words ("le corresponde la exoneración del pago de precio
  compensatorio", "le alcanza lo establecido en el Art. D.223.40.7 ... no le corresponde el pago"), as every act did
  before 2026; null where no price was due because nothing extra is built, and where the act also fixes a price.
- facts-v8. `actor_rut` is the last or one of the last columns of every view that has a RUT. Filter a company by it: only some
  acts print the RUT (17 % of the awards). `rut` in `v_adjudicaciones` and `v_multas`, and `beneficiario_rut` in the two
  exemption views, is the printed number, else the one of the actor; `v_actos.beneficiario_rut` is always what the act
  prints. They can differ: an act that prints the RUT of a consortium member, or a misprint.
  `v_recursos` and `v_peticiones` have no RUT: join `v_actos` on `resolucion_id`.
- facts-v8. In `v_multas`, `monto_ur` is the total of the act and `n_multas` how many fines it adds (applied, or asked to the Junta) ("tres multas de UR 20" =
  60, 3). `n_multas` is null when the act applies none or does not say how many. Two acts keep one amount, read their text:
  82/24/4000 applies two fines of different amounts (the view has the first) and 249/26/1500 fines several drivers without saying how many.
- facts-v8. `v_multas.reaplica = 1`: the act annuls or changes one fine and applies another, often the same one moved from a
  vehicle to its owner. Its `resultado` is `deja_sin_efecto` or `modifica`, so it is not among the applied fines; 50 acts and
  714 UR on 2027-01-01. Count them apart: adding them would count twice the ones whose first fine is loaded.
- facts-v8. "No autorizado" as an adjective ("transporte no autorizado") no longer makes an act a refusal, and a delegation
  of the power to fine is not a fine.
- facts-v7. `precio_compensatorio` is an appraisal ("... debiendo los solicitantes realizar el pago correspondiente del 10% de la
  suma indicada, equivalente a U.I. ..."). `acto_urbanismo.a_pagar_pct` and `a_pagar_ui` have the percentage and the amount as
  printed; when an act orders two (mayor aprovechamiento at 10 %, retorno de valorización at 15 %) the percentage is that of
  `precio_compensatorio` and the amount adds both. In `v_excepciones_urbanisticas`, `a_pagar_ui` is already less `exoneracion_pct`,
  which now also reads "una reducción del precio compensatorio del 50%". Null when the act states no percentage.
  facts-v8 adds the second appraisal and percentage (`precio_compensatorio_2_ui`, `a_pagar_pct_2`) and reads "2.873.200 UI", the number first.
  The outcome of a fine that its summary does not settle ("Aplicar al permiso ..., una multa de 35 UR", "Aplicar tres multas") is
  read in the operative part (`res:cuerpo:...`): before, some 70 applied fines were `autoriza` or `otros`. `monto` of "tres multas de
  UR 50 cada una" was the amount of one until facts-v8.
- facts-v9. `v_actos.efecto`: what the act does with the right it is about: `otorga`, `deja_sin_efecto`, `reemplaza` (annuls one act and
  grants again in the same text), `modifica`, `deniega`, `solicita` (asks the Junta). Null for acts that grant nothing, such as fines.
- facts-v9. `modifica_a` (`actos.modifica_id`): the loaded act that this one amends, annuls or repeats with the same money, for awards, payments and
  reiterations of the same kind. An act that annuls one and grants it to another party is another award and has none. `modifica_a is null` counts each award once, and the `v_actor_resumen` views already do. An amount stated only by the
  amendment is given to the amended act (`monto:de_su_modificativa`). Limits: an annulled award still counts its own
  amount, and a payment corrected to another amount counts the first one.
- facts-v9. An award to several suppliers, each with its amount, has one row per supplier in `v_actor_actos` with its part; `monto` of the act is
  the sum (`monto:suma_de_adjudicatarios`) and `n_adjudicatarios` in `v_adjudicaciones` how many. Parts that do not add up to the printed total, mixed
  currencies and consortia are left as one amount.
- facts-v9. `v_expropiaciones.n_padrones` counts the parcels of the list. `get_resolucion` returns these facts in `hechos`, before the text.
- facts-v10. `v_actos.cuenta_como_transferencia`: 1 when a transport-permit act transfers the permit, a formalised transfer included.
- facts-v10. `conjunta` = 1: a reiteration of one expense of several companies. The part of each comes from the text, the RESULTANDO or the
  detail table, when the parts read; then `v_actor_actos` has one row per company and `v_gasto_observado_motivos.partes` lists them. "Las sumas
  de $ A y $ B" is the sum of them all (`monto:varias_sumas`).
- facts-v10. A closure takes its `motivo` from the summary, and from the body only when the summary states none. A promulgation that names no project
  (tacit approval) joins the only pending project of its kind with the same object. `v_excepciones_urbanisticas.beneficiario` names the
  cooperative or organization a case is for, never a natural person.
- facts-v11. `tema_pedido` (`actos`, `v_acceso_informacion`, counted in `v_acceso_informacion_temas`): what an access-to-information request asks
  for, by keywords of its text (the first RESULTANDO), the subject named first. Spending only when no other subject is named. `otros` and
  `un_expediente_o_resolucion` state no subject. It is a class by words, not a reading.
- facts-v11. `decreto_numero` of a promulgation is checked against the act. When the summary's number is not in the operative part, the one of the
  VISTO is taken, and `decreto_discrepancia` shows the three (10 of 1,382 acts: the VISTO was right in all, the operative part in 6).
- `v_expropiaciones_padrones` has one row per case and parcel: parcels are `count(distinct padron)`.
- `reglas` also explains an amount: `monto:dispositivo_difiere_del_resumen` marks a fine whose summary and
  operative part print different UR. The operative part wins and `confianza` is `media`. The yearly cap of
  an exemption ("con el tope de UI 30.000 anuales") is a condition, not an amount: `monto` stays null.
- In the case views `numero_promulgacion` is the latest promulgation of the case and `numero_proyecto` the
  latest project that is not later than it, by date.
- `anio` is an integer in every view (a cast of the year of `fecha`), so `anio = 2026` and
  `anio = '2026'` both match.

- `cita` is the last column of every view with a `numero` and a link: `Res. 1234/26 del 05/03/2026 (https://...)`, to be copied as it
  is. `cita_proyecto` is that of `numero_proyecto`; in `v_actor_resumen*` and in the rankings it is the largest act's. The rows of the
  tools have `cita` too, and `sql_query` returns `citas` (number -> citation, the first 20) for resolution numbers selected without it. A
  number that two resolutions share has none, unless the row also has the link.
- `v_ranking_gasto_observado` is the one ranking of who the observed expenses were for. `criterio = 'monto'` ranks by total within a
  `moneda`, `criterio = 'actos'` by number of acts. `puesto_proveedor` is the place among companies and organizations together (of
  `n_proveedores`), `puesto` the place inside `actor_clase` (of `n_en_clase`). Joint expenses are split by company (`n_conjuntas`;
  `n_conjuntas_sin_reparto` = the act states no parts, so the first company has it whole). Natural persons and sole proprietors are one
  line each, without name, RUT, place or citation; `(sin identificar)` has the acts whose party is not linked. `fila` (`proveedor`,
  `organismo_publico`, `grupo`) tells them apart, `orden` lists the suppliers first, and `n_proveedores_en_fila` (the same as `actores`) is how
  many suppliers a line adds up, not acts.
- `v_partes_por_tipo`: one row per `tipo_acto` and class of party, `sin_parte` included; `n_efectivos` counts the acts that grant or impose.
- `v_decretos.cita_con_situacion`: `cita` with the stage (`situacion`) in words, so that a request is not quoted as a decree in force.
  `v_actos.anula_y_otorga`: 1 when the act annuls one and grants in the same text.
- `sql_query` returns `fechas`, the first and last date of each date column as dd/mm/yyyy (not for grouped queries). Over MCP a result with `•••`
  has `datos_ocultos`, which says that this service hides the datum.
- `v_prescripciones_deuda`: prescribed debts by kind, read in the summary. They overlap; `actos_en_total` is the total.
- `v_expropiaciones_destinos`: the designated parcels by purpose, `padrones` with all of them.
- `v_decretos.orden_reciente` (1 = the newest of its `etapa_alcanzada`), `v_excepciones_urbanisticas.exoneracion_motivo` (the grounds the
  act cites for waiving the price), `aparta_retiro`, `aparta_fos`, `aparta_estacionamiento`, `sin_detalle` (1 or 0, to add), and
  `monto_ur` in `v_actos` and `v_actor_actos` (`monto` when `moneda = 'UR'`).
- `resto_de_la_lista` in the result of a grouped `sql_query`, next to the totals: what is left after the first k rows of a list in
  descending order, for "and N more". `por_frase` in `count_resoluciones` (`match='raw'`): the count of each alternative of `a OR b`.

Views: `v_actos`, `v_gasto_observado_motivos`, `v_ranking_gasto_observado`, `v_partes_por_tipo`, `v_prescripciones_deuda`, `v_expropiaciones_destinos`, `v_casos`, `v_decretos`, `v_excepciones_urbanisticas`, `v_excepciones_altura`, `v_expropiaciones`, `v_expropiaciones_padrones`,
`v_exoneraciones`, `v_exoneraciones_no_tributarias`, `v_adjudicaciones`, `v_recursos`, `v_peticiones`,
`v_multas` (administrative fines),
`v_acceso_informacion`, `v_acceso_informacion_temas`, and for traffic fines `v_multas_por_matricula`, `v_multas_ranking_anual`,
`v_multas_ranking_mensual`, `v_multas_totales`, `v_multas_por_tipo`, `v_multas_top_matriculas`.
Actors: `v_actor_actos`, `v_actor_actos_personal` (not in the sanitized copy), `v_actor_resumen`, `v_actor_resumen_anual` (below).

`v_actos`, `v_adjudicaciones`, `v_multas`, `v_recursos`, `v_peticiones`, `v_exoneraciones` and
`v_exoneraciones_no_tributarias` carry `posible_persona_fisica` (1 = the beneficiary, supplier,
infractor or appellant is a `persona` entity or an organization flagged as a possible natural
person). The rule is conservative and computed from the data (`pipeline/transforms/persona_fisica.py`):
an organization is flagged unless its name carries a legal suffix, an organization word, or
vocabulary that only organizations use. `reso aliases` refreshes it for every organization on each
run; the entity tools return it on organization rows. Rankings group on `actor_ranking` (see Actors
below), which names only the rows with 0 and counts every spelling of a company together:

```bash
uv run reso sql "select actor_ranking quien, count(distinct actor_id) actores, count(*) n
                 from v_actos where tipo_acto = 'reiteracion_gasto' and actor_id is not null
                 group by 1 order by n desc limit 20"
```

#### Actors

An actor is one real-world party: `empresa`, `organismo_publico`, `organizacion` or
`persona_fisica`. `reso aliases` builds `actores` (`actor_id`, `tipo`, `nombre`, `rut`, `n_ruts`,
`n_variantes`, `posible_persona_fisica`, `nombre_ranking`) and `actor_entities` (`entity_id` ->
`actor_id`, `via`) from evidence only:

- the alias links (same C.I., same RUT in the same passage, signer, legal suffix); the C.I. is a
  join key and is stored nowhere in the actor tables;
- a `persona` and an `organizacion` entity with the same name that appear in the same resolution
  (a sole proprietor);
- a RUT printed in the same passage as the name; two names that both carry a legal suffix and
  share no word are not merged by a common RUT (a copied number);
- `rut_unico`: the beneficiary of an award, payment, reiteration, fine, closure or appeal whose
  resolution prints exactly one RUT other than the Intendencia's. Measured against the same-passage
  rule where both exist: 1,393 of 1,397 agree; agreements are excluded (8 of 43 disagree);
- `registro`: the name is the name of exactly one RUT in the national supplier register (RUPE), for
  actors whose texts print no RUT. Only when the optional register file was loaded; rules, precision
  and limits in `docs/coherence.md`. It wins over a `rut_unico` of an actor whose name is not that of the RUT: a cut
  name ('Cooperativa de Trabajo') does not keep the RUT of the cooperative that the register names;
- `manual`: the lines of `pipeline/config/actor_aliases.csv` (`canonico`, a RUT or a name; `variante`; `nota`, the
  evidence), applied after every rule. Only companies and public bodies, one line per variant, each reviewed in a
  pull request. A line never joins a natural person or two actors with different RUTs (counted as
  `manual_rechazado` in the job's metrics), and removing it undoes the join on the next `reso aliases`.

An actor known only by a RUT shows the register's name of that RUT (`entity_id` null, `nombre` = `rut_nombre`), so a
ranking does not hide a company behind a number; `RUT <number>` stays when the register does not have it.

`actores` ends with four columns about the RUT, and the `v_actor_*` views with three of them
(`actor_rut_fuente`, `actor_rut_estado`, `actor_rut_nombre`):

| Column | Meaning |
|---|---|
| `rut_fuente` | `texto`: a resolution prints the RUT. `registro`: no text prints it with the name, it was found by name in the register. An answer must say which |
| `rut_valido` | 0: the check digit is wrong, so the source has a typo. The number is kept as printed |
| `rut_estado`, `rut_nombre` | status and official name of the RUT in the register; null when it is not there, and always null for natural persons |

`n_ruts` still counts the RUTs seen in the texts (0 for a RUT of the register). `rut_revision` lists
what a person should check: wrong check digits, RUTs of an unusual shape, names and RUTs that disagree
with the register, and matches that were held back. The register itself (`rut_registro`) is not open to
`sql_query`.

```bash
uv run reso sql "select motivo, count(*) from rut_revision group by 1 order by 2 desc"
uv run reso sql "select nombre, rut, rut_nombre, rut_estado from actores where rut_fuente = 'registro' limit 20"
```

`reso facts` fills `acto_partes` (`resolucion_id`, `entity_id`, `rol`, `fuente`, `principal`): the
beneficiary of the act, else the RUT the act states, else the only organization the summary names
(fines, payments, exemptions, agreements); the assignee of a cession of credits is a second party
(`rol = 'cesionario'`). Traffic fines by plate are never linked. The views:

| View | One row per | Columns |
|---|---|---|
| `v_actor_actos` | actor and act | `actor_id`, `actor_nombre`, `actor_tipo`, `actor_rut`, `posible_persona_fisica`, `actor_ranking`, `rol`, `principal`, `grupo`, `tipo_acto`, `subtipo`, `resultado`, `etapa`, `monto`, `moneda`, `fecha`, `anio`, `numero`, `resumen`, `caso_clave`, `fuente`, `resolucion_id`, `source_url`, `tema_norm`, `departamento_norm`, `actor_rut_fuente`, `actor_rut_estado`, `actor_rut_nombre`, `licitacion` |
| `v_actor_actos_personal` | actor and personnel act | same columns, `grupo = 'personal'`; kept apart because it is sensitive, and not in the sanitized copy |
| `v_actor_resumen` | actor, `grupo`, `rol`, `moneda` | `n_actos`, `n_con_monto`, `total`, `primera_fecha`, `ultima_fecha`, `actor_rut_fuente`, `actor_rut_estado`, `actor_rut_nombre`, `n_sanciones_aplicadas`, `total_sanciones_aplicadas` (only the acts that impose a sanction: `n_actos` also counts the drafts sent to the Junta). The fines of a company are those, never `n_actos` or `total` |
| `v_actor_resumen_anual` | the same and `anio` | the same |

`v_actos`, `v_adjudicaciones` and `v_multas` carry `actor_id`, `actor_nombre`, `actor_tipo`,
`actor_ranking` (`actor_ranking` = the canonical name, or `(personas físicas)` for every natural
person) and `actor_rut`. In every view `actor_rut` and `actor_rut_fuente` are null for a possible
natural person (`posible_persona_fisica = 1`): filter those by `actor_id`. `entity_resolutions(rut = ...)` finds them in the
full database, not in the published copy. Amounts are per `moneda` and are never added across currencies.

`actor_tipo = 'empresa'` includes sole proprietors. `actor_clase`, next to it in these views and in `v_gasto_observado_motivos`,
`v_actor_actos` and `v_actor_resumen*`, tells them apart as `unipersonal`. `actor_sigla` (not in `v_multas`) is the short name that
the resolutions use for a company or body, from its merged name forms (`actores.sigla`, `reso aliases`); null when none is known.

```bash
uv run reso tool entity_resolutions '{"rut": "216605180015", "limit": 5}'
uv run reso sql "select grupo, rol, moneda, n_actos, total from v_actor_resumen where actor_rut = '216605180015'"
uv run reso sql "select actor_ranking, sum(n_actos) n, sum(total) total from v_actor_resumen
                 where grupo = 'compras' and moneda = 'UYU' group by 1 order by total desc limit 20"
```

`describe_schema` lists under `code_values` every value of the code columns (`tipo_acto`, `subtipo`
per `tipo_acto`, `etapa`, `resultado`, `categoria`, `regimen` ...): compare them literally
(`motivo = 'ruidos_molestos'`), not through `reso_norm()`.

### How the source changes between periods

A jump in a yearly series may be a change in how the Intendencia writes or publishes, not in what it
does. The ones found in December 2023 - December 2026:

| Subject | What changes | What to do |
|---|---|---|
| Traffic fines | Most rows approved up to February 2024 use the old article numbers (`1/103/2A`, `1/106`) and short wordings. They get the same `categoria` as the new ones. Speeding rows say only "Exceso de velocidad", without the range, so `banda_velocidad` is null | Compare categories freely, bands only from March 2024 on. `n_velocidad_sin_banda` in the rankings counts the rows without one |
| Access to information | Until July 2025 a request that was not plainly granted often has the summary "Se notifica al/la interesado/a el informe ...". The outcome is then read in the body (reserved, confidential, not held: `no_accede`; granted except for a part: `parcial`). When the text does not say, it is `otros` | Do not chart denials across that date: the earlier ones are undercounted |
| Appeals | 13 to 28 a month in September to November 2023, none in December, 1 to 4 a month in January to April 2024, and 10 to 95 a month after | Start a trend in May 2024; the gap is in the source |
| Summaries | The delegated offices write in sentences without a `TEMA -` label, with amounts as `$U 35.000,oo` in 2024 | Nothing: both are read |

### 12. Facts: what kinds of acts are there

```bash
uv run reso sql "select tipo_acto, count(*) n, count(distinct caso_clave) casos
                 from actos group by 1 order by n desc"
```

### 13. Facts: buildings allowed above the regulatory height, each case once

```bash
uv run reso sql "select anio, etapa_alcanzada, resultado, altura_reglamentaria_m, altura_propuesta_m,
                        padrones, numero_proyecto, numero_promulgacion, numero_directa
                 from v_excepciones_altura order by fecha_inicio"
```

`etapa_alcanzada = 'proyecto_decreto'` is a request still at the Junta (not yet an authorization);
`promulgacion` and `directa` are granted. Heights are null when the text does not state them.

### 14. Facts: outcomes of appeals, exemptions and awards

```bash
uv run reso sql "select tipo_recurso, decision, count(*) n from v_recursos group by 1, 2 order by n desc"
uv run reso sql "select tributo, resultado, count(*) n from v_exoneraciones group by 1, 2 order by n desc"
uv run reso sql "select actor_ranking, count(*) n, sum(monto) total, moneda
                 from v_adjudicaciones where resultado = 'autoriza' group by 1, 4 order by n desc limit 10"
```

### 15. Traffic fines: one plate, and the rankings

```bash
uv run reso sql "select numero, fecha_resolucion, articulo, descripcion, monto_ur, source_url
                 from v_multas_por_matricula where matricula = 'ABC1234'"
uv run reso sql "select * from v_multas_totales"
uv run reso sql "select * from v_multas_ranking_anual order by anio_resolucion, puesto"
uv run reso sql "select categoria, articulo, descripcion, n_multas, total_ur from v_multas_por_tipo
                 order by n_multas desc limit 15"
uv run reso sql "select matricula, n_multas, total_ur, n_resoluciones from v_multas_top_matriculas limit 20"
```

What these lists are: the fines an office confirmed in bulk on one day. Each row has a plate, the
article, a description and the amount in UR. They carry **no offence date, time or place, and no
name or C.I.**; `fecha_resolucion`, `anio_resolucion` and `mes_resolucion` are the day the list was
approved. `monto_ur` is null for `patente_deuda` rows (25% of the annual patente, not printed).
`regimen` tells the two kinds of fine apart: `transito` (the traffic ordinance, amount in UR) and
`sucive_patente` (Art 7007, circulating with unpaid patente: a fine under the SUCIVE tax rules, 38%
of the rows held on 2026-12-31). Filter `where regimen = 'transito'` for traffic offences proper.
`categoria` is a closed vocabulary derived from the description; `banda_velocidad` is filled for
speeding (`hasta_20`, `21_a_30`, `31_a_doble`, `doble_o_mas`) when the row prints the range. Plates are never joined to people.
`select * from multas_transito_docs where completo = 0` lists any document whose table was not
parsed in full. `filas_reparadas` / `reparada = 1` is routine, not an error: the row had accented
letters sent as UTF-8 bytes in a Latin-1 page and they were re-decoded (`mÃ¡ximas` -> `máximas`).
`dudosa = 1` marks the few rows recovered from a defect of the source (row number or UR missing, two
rows joined in one line) and the row before a number that the document skips. `matricula =
'SINMATRICULA'` is a fine to a vehicle without a plate (printed `SIN MATRICULA`), not one vehicle.

## HTTP server: authentication, sanitized copy, limits

`reso mcp --http` is what a remote bot talks to. Whoever can write SQL can read whatever is in the file, however
the results are masked (`hex()`, `substr()`, `like '1%'`), so it never opens the full database. It reads the
**sanitized copy** that `reso publish` writes (the loop does it after each range):

- C.I. entities keep their id, so joins and counts do not change, but `valor_norm` is an opaque token
  (`CI:` and 16 letters, a keyed hash, the same in every build) and `nombre` is `C.I. •••`;
- `actores.rut` (with its `rut_*` columns) and `actos.beneficiario_rut` are null for every party flagged
  `posible_persona_fisica`. In the texts the RUT of a flagged party is masked too, unless something says it is of a
  company: a party that is not flagged has it, the supplier register lists it, or most texts print a company form or
  organization word right before it (`publish.ruts_de_personas`). So is one that no named party has, printed after a C.I. or "Sr.". A few companies with a person-like name lose their RUT this way;
- plates are only in the fine lists, which name nobody: `multas_transito`, the `v_multas_*` views and the texts of the
  lists. Every other text has them masked, and there are no `matricula` entities, because their links would join a plate to
  the persons of the same resolution. A plate is looked up in `v_multas_por_matricula`, not with `find_entities`;
- personnel acts are not listed by person: no `v_actor_actos_personal`, no links from those acts to their person in
  `acto_partes` or `resolucion_entities` (the signer stays), `beneficiario_entity_id` and `beneficiario_nombre` empty, and `entity_resolutions(incluir_personal=True)` answers without them, with a `note`. The acts themselves
  and their counts stay (`v_actos`, full text);
- the texts of a personnel act (summary, full text, passages, snippets of its entities) do not name the persons: the ones the extractor
  linked, whoever is called Sr., Sra., funcionario or funcionaria, and the names printed next to an identity number. The charge, the office and who signs stay;
- the number of a municipal "cuenta corriente" (sanitation, taxes) is masked in the acts whose party is, or may be, a natural person;
- C.I. numbers are masked in every text column, and the full-text and trigram indexes are built from that text;
- the passages that changed get a new vector, computed from the masked text (cached in `.serve-vectors.db`);
- bookkeeping tables, page hashes and `multas_transito.raw_line` are left out.

The shell, stdio and the web explorer keep using the full database. The server refuses a file that is not such a copy,
or one made with older masking rules (`SANITIZER_VERSION`): every tool then answers `no_database` until the next `reso publish`.

Since version 4 the copy also hides the supplier number ("PROVEEDOR Nº ...", "acreedor SAP", "IC": the first ten digits of a RUT, or a
SAP id) unless the texts show that it belongs to a company, passport numbers, and the register number ("padrón") of a vehicle next to its
plate or in nine digits. The padrón of a parcel stays. `reso publish` refuses a copy where one of them is left, and reports
`actos_con_proveedor_oculto` and `actos_con_padron_de_vehiculo_oculto`. Some companies without that evidence lose their number too.

Since version 5 it hides the names in personnel acts and the municipal accounts of natural persons (the two rules above), and refuses a copy
where one is left. The report has `actos_de_personal` and `actos_con_cuenta_oculta`. Limits: a name without Sr., Sra., a charge or a number next to
it, that the extractor did not link, stays; and the charge alone can tell who somebody is.

What masking cannot find stays: a number printed with no label, no check digit that matches, no dots, not in the
entity index and not in the first cell of a table row; a plate printed without its letters and away from the word
"matrícula"; a passport in an unusual wording; the bank account of a person. And `source_url` leads to the public page, which shows everything.

| Setting | Effect |
|---|---|
| `RESO_MCP_TOKEN` | every request needs `Authorization: Bearer <token>`; wrong or missing gives 401 JSON and a line in the log (without the token). Binding a non-loopback address without a token of 24+ characters is refused. Without a token only direct local requests pass, not forwarded ones |
| `RESO_MCP_ALLOWED_HOSTS` / `--allow-host` | extra `Host` values accepted (a tunnel hostname); others get 421. Needs a token, also on loopback |
| `RESO_SERVE_DB_PATH` | the sanitized copy; `DATA_DIR/serve/resoluciones.db` by default |
| `RESO_CI_KEY` | key of the C.I. tokens (32+ characters), read by `reso publish` only. By default a random one is created in `DATA_DIR/.ci-key` (mode 0600). Whoever has it can turn the tokens back into numbers; a new key changes every token |
| `RESO_PUBLISH_PROCESSES` | processes that mask, 8 at most by default |
| `RESO_MASK_CI` | stdio only: `1` masks the results. Over HTTP results are always masked, as a second layer |
| `RESO_MCP_MAX_RESULT_CHARS` | total size cap of one result, 200,000 by default over HTTP; see the limits above |

All tools but `describe_schema` run in 4 worker processes with a memory limit of 1 GB each (the embedding model stays in the server). One that does not stop at its time limit is
killed; when all are taken for 10 seconds the answer is the error `busy`. Error messages over HTTP carry no paths;
the details go to the server's log.

Code: `pipeline/tools/mcp_server.py`, `public.py`, `sandbox.py`, `privacy.py`, `pipeline/jobs/publish.py`.
