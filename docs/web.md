# Local web explorer (`reso web`)

A small server-rendered web app over `data/resoluciones.db`: search, resolution and entity pages,
topics, traffic fines, observed spending, urban exceptions, awards, a read-only SQL page and a JSON
API over the tool registry.

```bash
uv sync
uv run reso web                      # http://127.0.0.1:8787/
uv run reso web --port 9000 --no-warm
RESO_WEB_ASK=1 uv run reso web       # also enables /preguntar (questions go to the chat engine)
RESO_DB_PATH=/other/resoluciones.db uv run reso web
```

## What it is and is not

- **Read-only.** Every number comes from `pipeline.tools.call_tool` (the same registry the CLI, the
  MCP server and the chatbot use); each call opens the database with `mode=ro`, so the app is safe to
  run while `reso crawl` / `reso embed` write.
- **Offline and private.** FastAPI + Jinja2, one hand-written CSS file, charts as inline SVG generated
  on the server, one 30-line script used only by `/preguntar`. No CDN, fonts, analytics or any other
  request to a third party; the `Content-Security-Policy` header (`default-src 'none'`, self only)
  enforces it, and `Referrer-Policy: no-referrer` keeps the official site from learning what was
  searched when a "sitio oficial" link is followed. Queries never leave the machine, except
  `/preguntar`, which is off unless `RESO_WEB_ASK=1` and says so on the page.
- **No authentication.** It binds to `127.0.0.1` by default. `--host` with anything else prints a
  warning: the corpus holds personal data from public records. Requests whose `Host` header is not
  loopback (or the `--host` / `--allow-host` given) are rejected, which blocks DNS-rebinding from a
  web page; `/api/tool` accepts only `Content-Type: application/json`, which a cross-site form
  cannot send.

## Pages

| Route | Content | Data |
|---|---|---|
| `/` | coverage: date range, resolutions per month (hatched bar = partial month), listed / fetched / parsed per month, rows per table, entry points | `describe_schema`, SQL on `raw_documents` + `resoluciones` |
| `/buscar` | query, mode (híbrido / semántico / texto), filters (departamento, tema, tipo de acto, entidad, dates); count line labelled **exacto** or **aproximado** | `search_resoluciones`, `count_resoluciones`, `actos` |
| `/resolucion/{numero, id or expediente}` | metadata, structured facts (acto, urbanismo), entities by type, related resolutions with the reason, full text, official link | `get_resolucion`, `related_resolutions`, `v_actos`, `acto_urbanismo` |
| `/entidad/{id}` | resolutions mentioning it, roles, related entities | `entity_resolutions`, `related_entities` |
| `/entidades?q=` | entity search by name (no listing without a query) | `find_entities` |
| `/temas` | departamento › tema tree and tipo de acto counts, linking into search | `list_topics`, `actos` |
| `/multas` | plate lookup; rankings by year, month, category, article; most-fined plates; coverage | `v_multas_*`, `multas_transito_docs` |
| `/gasto-observado[?mes=YYYY-MM]` | reiterations of expenses observed by the Tribunal de Cuentas: per month, legal ground, departamento, payee, recurring series, list | `actos` (`tipo_acto = 'reiteracion_gasto'`), `entities`, FTS |
| `/excepciones[?solo_altura=1]` | urban exceptions, one row per case, stage reached, heights, padrones, both resolutions of a case | `v_excepciones_urbanisticas`, `v_excepciones_altura` |
| `/adjudicaciones[?orden=]` | awards: company, amount, procedure, departamento; totals by currency | `v_adjudicaciones` |
| `/consulta` | one read-only SQL statement through `sql_query`, schema beside it, example queries | `sql_query` |
| `/preguntar` | natural-language question to the chat engine (15 to 30 s); only with `RESO_WEB_ASK=1` | `pipeline.chat.engines` |

Every page ends with **"Cómo se calculó"**: the tool calls and SQL statements behind its numbers, with
timings. The SQL can be pasted into `/consulta` or `uv run reso sql`. Aggregates are cached in
process for 30 seconds (the block says "en caché" when a step was served from it).

### What is exact and what is not

- Counts over `actos`, `multas_transito` and the views are exact **over what was crawled**: the home
  page shows which months are complete.
- A search count is `exacto` when it counts words or filters and `aproximado` when it is a semantic
  estimate (`count_resoluciones` `count_kind`); the page prints the tool's own `meaning` sentence.
- On `/gasto-observado` the number of reiterations is exact (rule-based classification); the legal
  ground is read from the 330 characters after the first "observ…" in the text, the amount is the one
  in the official summary (pesos only in totals; no VAT, no multi-invoice sums), and the stated causes
  are exact-phrase FTS counts. The page marks each block.
- `/multas`: dates are the approval date of the resolution, never the offence date; the lists carry no
  place, driver, name or payment status; a plate that is not found is not a plate without fines.

## Privacy rules in the UI

1. **C.I. numbers are never rendered.** A Jinja `finalize` hook masks them in every string that
   reaches a template (`C.I. •••`): labelled forms (`CI`, `C.I.`, `cédula de identidad`, with `Nº`),
   dotted numbers with a check digit, and bare 7-8 digit numbers closing a cell of a staff table. The
   resolution page additionally masks every number the entity index knows to be a C.I. of that
   resolution. Entities of tipo `ci` are not listed and have no page (404).
   The mask prefers over-masking: an integer amount that sits alone in a table cell is hidden too.
2. **No browsable index of persons.** Persons are reachable from a resolution or by an explicit name
   search in `/entidades`.
3. **Payees by name only when they are organizations.** The entity index files sole-proprietor firms
   ("la empresa Fulano Pérez Juan") under `organizacion`; `/gasto-observado` names a payee only when its
   name carries a legal form or institution word (SA, SRL, Ltda., cooperativa, asociación, …) or is a
   single word, and counts the rest without names. The official summary of each resolution, shown in
   the list, still carries whatever the Intendencia published.
4. **Plates are never joined to people.**

Limits of these rules: `/consulta` masks recognisable C.I. patterns and rows of `entities` with
`tipo = 'ci'`, but a query can still extract digits in a shape the mask does not know
(`substr(...)`), and **`/api/tool/*` returns the data as stored, unmasked**: it is the same registry
the MCP server exposes. Both are for the owner on loopback.

## JSON API

```bash
curl -s http://127.0.0.1:8787/api/tools                          # the registry (name, description, inputSchema)
curl -s -X POST http://127.0.0.1:8787/api/tool/count_resoluciones \
  -H 'Content-Type: application/json' -d '{"query": "licitación adjudic*", "match": "raw"}'
curl -s -X POST http://127.0.0.1:8787/api/tool/sql_query \
  -H 'Content-Type: application/json' -d '{"sql": "select tipo_acto, count(*) from actos group by 1"}'
```

The body is the tool's arguments; the response is the tool result (`200`), or
`{"error": {type, message, hint}}` with `400` (`404` for an unknown tool, `415` without a JSON content
type). Writes are rejected by `sql_query` itself.

## Code

- `pipeline/web/app.py`: routes, the `Trace` recorder (runs tools, remembers what ran), the masking.
- `pipeline/web/charts.py`: `bars_h` / `bars_v` SVG generators.
- `pipeline/web/templates/`, `pipeline/web/static/app.css`, `static/ask.js`.
- `pipeline/jobs/web.py`: the `reso web` subcommand.
- `tests/test_web.py`: every route on a temporary database with invented data, escaping of hostile
  text, C.I. masking, plate lookup, write rejection, the API, Host checking, no external resources.

Templates must not use inline `style=` or inline `<script>`: the CSP blocks them (a test checks).
