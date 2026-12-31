# Resoluciones IMM — OpenClaw Agent Instructions

## Project

Pipeline to ingest, classify, and extract structured data from Intendencia de Montevideo municipal resolutions (resoluciones). Source: Lotus Domino "gestar" system.

## Architecture

- `pipeline/collectors/` — daily index walker and document fetcher for the IMM Domino site
- `pipeline/storage/` — raw HTML file writer with idempotency (SHA256)
- `pipeline/transforms/` — HTML parser, rule-based entity extractor, chunker, local embedder
- `pipeline/search/` — query library: hybrid search, topics, entities, related
- `pipeline/jobs/` — one module per `reso` subcommand; each exposes `register(subparsers)`
- `pipeline/cli.py` — `reso` entry point
- `pipeline/sql/schema.sql` — SQLite schema (raw + normalized + search tiers)
- `pipeline/db.py` — `connect()` (loads sqlite-vec, applies schema) and `pipeline_run()`
- `pipeline/config/settings.py` — configuration (paths, URLs, rate limits, embedding model)

## Conventions

- Python 3.11+, managed with uv (`uv sync`, `uv run reso ...`, `uv run pytest`)
- Local-first: no cloud calls in the pipeline; embeddings run on CPU via fastembed
- The repo is public and the documents contain personal data: never commit `data/`, and anonymize test fixtures
- All jobs log to `pipeline_runs` table for telemetry
- Raw HTML files stored at `data/raw/{year}/{month}/{unid}.html`, bytes untouched (ISO-8859-1)
- Idempotent operations: check `payload_hash` before re-fetching/re-processing
- Scraping: 1s delay between requests, single connection, respect robots.txt

## GitHub Workflow

- Check for issues labeled `openclaw:ready`
- Claim by adding `openclaw:wip`, removing `openclaw:ready`
- Work in branch `openclaw/{issue-number}-{slug}`
- Open PR referencing the issue when done
- Add `openclaw:review` label to the issue

## Database

- Local SQLite file `data/resoluciones.db` (FTS5 + sqlite-vec). Postgres/Supabase is a later option (#10).
- Tables: `raw_documents`, `resoluciones` (+ `resoluciones_fts`), `chunks` (+ `chunks_vec`), `entities` (+ `entities_fts`, trigram), `resolucion_entities`, `entity_extractions`, `entity_aliases`, `pipeline_runs`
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
