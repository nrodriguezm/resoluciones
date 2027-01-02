# Resoluciones IMM

Ingest, organize and search the resolutions of the Intendencia de Montevideo, fully local:
one SQLite file with keyword search (FTS5), semantic search (sqlite-vec + a local CPU
embedding model) and an entity index, so resolutions can be found by topic and by the
people, companies, expedientes, padrones and norms they mention.

## Source

Lotus Domino "gestar" site, ISO-8859-1 HTML.

- Daily listing: `https://www.montevideo.gub.uy/asl/sistemas/gestar/resoluci.nsf/BetaWebFechaAp?OpenView&RestrictToCategory=YYYY/MM/DD&ExpandView`
  (grouped by departamento > tema, with number and one-line summary)
- Document: `.../resoluci.nsf/0/<UNID>?OpenDocument`

## Quickstart

```bash
uv sync
uv run reso run --from 2026-12-21 --to 2026-12-29     # crawl -> parse -> entities -> aliases -> facts -> embed -> classify
uv run reso publish                                   # the sanitized copy that `reso mcp --http` serves
uv run reso search "permisos para taxis" --depto MOVILIDAD
uv run reso topics
uv run reso entity "nombre o empresa"
uv run reso related 925/26/5110
uv run reso stats
uv run pytest
```

Data lives in `data/` (gitignored): `data/raw/YYYY/MM/<unid>.html`, `data/resoluciones.db`,
`data/models/`. Raw HTML is the source of truth; everything else can be rebuilt from it.

## Pipeline

| Stage | Command | Reads | Writes |
|---|---|---|---|
| Collect | `reso crawl` | site | `raw_documents`, raw HTML files |
| Parse | `reso parse` | raw HTML | `resoluciones` (+ FTS) |
| Entities | `reso entities` | `resoluciones.texto` | `entities` (+ trigram name index), `resolucion_entities`, `entity_extractions` |
| Aliases | `reso aliases` | `entities`, `resolucion_entities`, `resoluciones.firmante` | `entity_aliases` |
| Facts | `reso facts` | `resoluciones` | `actos`, `acto_urbanismo`, `multas_transito`, `v_*` views |
| Embed | `reso embed` | `resoluciones` | `chunks`, `chunks_vec` |
| Classify | `reso classify` | `actos`, embeddings | `cls_labels` |
| Publish | `reso publish` | the whole database | `data/serve/resoluciones.db`: the sanitized copy for the HTTP server |
| Search | `reso search / topics / entity / related / stats` | all | nothing |

Every stage is idempotent, resumable, and logs a row to `pipeline_runs`. `reso run` does not publish; the loop does.
Optional input: `data/ruts.csv`, the national supplier register, with which `reso aliases` gives RUTs to companies by name
(`docs/coherence.md`).

Data quality, applied on the way in:

- Categories: `departamento` / `tema` keep the source spelling; `departamento_norm` / `tema_norm`
  hold the canonical value (no accents, reviewed near-duplicates merged). The alias map is data:
  `pipeline/config/category_aliases.py`. Topics, filters and counts use the canonical columns.
- Entity variants: `reso aliases` links forms of one person or organization (same C.I., same
  RUT, same signer and office, same name without the legal suffix; no fuzzy matching). Entity
  search resolves through `entity_aliases`, so either form returns every resolution.
- Schema changes are additive and applied by `pipeline/db.py` on connect; stored derived
  columns are refreshed in small batches by the parse and entities jobs.
Schema: `pipeline/sql/schema.sql`. Settings and env overrides: `pipeline/config/settings.py`.

## Asking questions

| Way in | Command | Doc |
|---|---|---|
| SQL | `reso sql "select ..."` (read-only) | `docs/querying.md` |
| Tools / MCP | `reso tool`, `reso mcp [--http]` | `docs/querying.md` |
| Chat | `reso ask "..."`, `reso telegram` | `docs/chatbot.md`, `docs/catalog/` |
| Web explorer | `reso web` (http://127.0.0.1:8787/) | `docs/web.md` |
| Alerts | `reso watch`, `reso digest` | `docs/alerts.md` |
| Catalog replay | `reso eval` | `docs/alerts.md` |

The retrieval loop is `scripts/backfill.sh [START_YEAR] [MAX_GB]`: it walks months backwards, runs
every stage, and then re-checks the last months on a schedule. It waits when the site's bot protection
answers, and a lock refuses a second crawler (exit code 4). `reso status` shows its state without a request.

Roadmap: `docs/plan.md`. Deployment (loop and query server running; gateway only studied): `docs/deploy-spider1.md`.

## Privacy

Resolutions are public records but contain personal names and ID numbers. Nothing under
`data/` is committed, and test fixtures are anonymized.
