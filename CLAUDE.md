# Resoluciones IMM — OpenClaw Agent Instructions

## Project

Pipeline to ingest, classify, and extract structured data from Intendencia de Montevideo municipal resolutions (resoluciones). Source: Lotus Domino "gestar" system.

## Status and plan

- Roadmap: `docs/plan.md` and the Roadmap tracking issue #37 (epics #23-#28 with sub-issues).
- Work lands on `main` through pull requests (the local-first pipeline was merged in PR #21). The deployment host builds from `main`.
- The retrieval loop runs on spider1 (container `resoluciones-loop`, data in `~/resoluciones-data`
  there; see `docs/deploy-spider1.md`). Do not start `scripts/backfill.sh` anywhere else while it runs.
  The gateway / MCP / Telegram part of that document is **not executed** and needs the owner's approval.

## Architecture

Stages: crawl -> parse -> entities -> aliases -> facts -> embed -> classify -> publish. `scripts/backfill.sh`
runs them month by month, backwards, then keeps the last months current.

- `pipeline/collectors/` — daily index walker and document fetcher for the IMM Domino site
- `pipeline/storage/` — raw HTML file writer with idempotency (SHA256)
- `pipeline/transforms/` — HTML parser, rule-based entity extractor, kind-of-act classifier,
  traffic-fine list parser, kNN classifier, chunker, local embedder
- `pipeline/search/` — query library: hybrid search, topics, entities, related
- `pipeline/tools/` — the tool registry (`core.py`: `sql_query`, `search_resoluciones`, ...) and the
  MCP server; every client (CLI, chatbot, web, MCP) goes through it
- `pipeline/chat/` — answer engines (`claude -p` headless, `anthropic` SDK), system prompt, Telegram
- `pipeline/web/` — local web explorer (FastAPI + Jinja2, server-rendered, offline)
- `pipeline/alerts/`, `pipeline/eval/` — watches and digest; catalog replay and grading
- `pipeline/jobs/` — one module per `reso` subcommand; each exposes `register(subparsers)`
- `pipeline/cli.py` — `reso` entry point
- `pipeline/sql/` — `schema.sql` (raw + normalized + search), `facts.sql`, `classify.sql`, `alerts.sql`
- `pipeline/db.py` — `connect()` (loads sqlite-vec, applies schema) and `pipeline_run()`
- `pipeline/config/settings.py` — configuration (paths, URLs, rate limits, embedding model)
- `docs/` — `querying.md`, `coherence.md` (conventions shared with the RUPE project), `chatbot.md`, `web.md`, `alerts.md`, `catalog/` (questions, bot
  instructions, `cases.json`), `classification/`, `insights/`

## Commands

```bash
uv sync
uv run pytest                      # must pass before every commit
uv run reso stats                  # coverage and latest runs
uv run reso status                 # the loop: lock, month, blocks, disk, versions (no network; --json)
uv run reso sql "select ..."       # read-only SQL (the sqlite3 CLI is not installed)
uv run reso tool                   # list / call the query tools
uv run reso ask "..."              # one question through the chat engine
uv run reso eval --recipes-only    # replay the catalog recipes, no model call
uv run reso publish                # the sanitized copy (no C.I. numbers) that `reso mcp --http` reads
uv run reso web                    # http://127.0.0.1:8787/
scripts/backfill.sh 2022 50        # the retrieval loop (start year, disk cap in GB)
```

## Conventions

- Python 3.12, managed with uv (`uv sync`, `uv run reso ...`, `uv run pytest`)
- Local-first: no cloud calls in the pipeline; embeddings run on CPU via fastembed. Only `reso ask`,
  `reso telegram` and `reso eval` (without `--recipes-only`) call a model
- The repo is public and the documents contain personal data: never commit `data/`, anonymize test
  fixtures, and keep names of private individuals and C.I. numbers out of docs, issues and commits
- `reso mcp --http` is on the internet: it reads only the copy of `reso publish`. A new table goes in one of the
  lists of `pipeline/tools/public.py` (`docs/querying.md`, "HTTP server")
- Plates are searchable but never joined to a person name or C.I.
- All jobs log to `pipeline_runs` table for telemetry
- Raw HTML files stored at `data/raw/{year}/{month}/{unid}.html`, bytes untouched (ISO-8859-1)
- Idempotent operations: check `payload_hash` before re-fetching/re-processing
- Commit only with the tests green (`uv run pytest && git commit ...`)

## Scraping rules

- One crawler at a time. Never run a second crawl or the site's search while the loop is running.
  `pipeline/locks.py` enforces it per data directory (exit code 4); never delete `.crawl.lock`
- `RESO_REQUEST_DELAY` is 2.5 s and that is a floor in `settings.py`; do not lower it. A faster crawl got
  the client challenged
- The site's bot protection answers with a challenge page as HTTP 200. The crawler detects it
  (`Blocked`, exit code 3) and the loop sleeps 2 hours. Never try to get around it
- A month that ends with `pending > 0` is retried, not skipped
- `scripts/backfill.sh` is executed by a long-running bash: edit it through a temp file + `mv`, then
  restart the loop

## GitHub Workflow

- Check for issues labeled `openclaw:ready`
- Claim by adding `openclaw:wip`, removing `openclaw:ready`
- Work in branch `openclaw/{issue-number}-{slug}`
- Open PR referencing the issue when done
- Add `openclaw:review` label to the issue
- New work items go under the matching epic of the Roadmap issue as sub-issues

## Database

- Local SQLite file `data/resoluciones.db` (FTS5 + sqlite-vec). Postgres/Supabase is a later option (#10).
- Core tables: `raw_documents`, `resoluciones` (+ `resoluciones_fts`), `chunks` (+ `chunks_vec`), `entities` (+ `entities_fts`, trigram), `resolucion_entities`, `entity_extractions`, `entity_aliases`, `actores` + `actor_entities` (one row per real-world party; `reso aliases`), `rut_registro` + `rut_revision` (optional supplier register, `docs/coherence.md`), `pipeline_runs`
- Facts: `actos`, `acto_partes` (which actor an act is about; `reso facts`), `acto_urbanismo`, `acto_expropiacion`, `organos`, `multas_transito`, `multas_transito_docs`, `multas_matriculas`, and the `v_*` views (`v_expropiaciones`, `v_excepciones_altura`, `v_exoneraciones`, `v_adjudicaciones`, `v_multas_*`, `v_actor_actos`, `v_actor_resumen`, ...). `uv run reso tool describe_schema` is the reference
- Classification: `cls_labels`, `cls_seeds`, `cls_gold`. Alerts: `watches`, `watch_hits`, `eval_runs`
- Group and filter categories on `resoluciones.departamento_norm` / `tema_norm` (canonical; alias map in `pipeline/config/category_aliases.py`), never on the raw `departamento` / `tema`
- Schema changes must be additive (`pipeline/db.py::_migrate`: guarded `alter table ... add column`, new tables, new indexes) and backfills must commit in small batches (`db.refresh_derived`): other jobs write to the same file

## Obsidian Coordination

Project page: `openclaw/projects/resoluciones.md` in the `ideas` vault.
Hub index: `openclaw/index.md` — check here first to discover other projects.

Append status after meaningful work:
```bash
obsidian append path="openclaw/projects/resoluciones.md" content="\n### {date} — resoluciones-agent@spider1\n- {what was done}" vault="ideas"
```

See `docs/2026-04-13-obsidian-multiagent-hub-design.md` for full conventions.
