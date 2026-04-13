# Resoluciones IMM — OpenClaw Agent Instructions

## Project

Pipeline to ingest, classify, and extract structured data from Intendencia de Montevideo municipal resolutions (resoluciones). Source: Lotus Domino "gestar" system.

## Architecture

- `pipeline/collectors/` — scrape index views and individual documents from IMM Domino site
- `pipeline/transforms/` — LLM-based classification and extraction
- `pipeline/storage/` — raw HTML file writer with idempotency (SHA256)
- `pipeline/delivery/` — FastAPI read endpoints
- `pipeline/jobs/run_*.py` — orchestrated pipeline steps
- `pipeline/sql/schema.sql` — Postgres schema (raw + normalized two-tier)
- `pipeline/config/settings.py` — configuration (DATABASE_URL, paths, rate limits)

## Conventions

- Python 3.11+, follow rupe conventions (see /home/nrodriguezm/claw/rupe/ for reference)
- All jobs log to `pipeline_runs` table for telemetry
- Raw HTML files stored at `data/raw/{year}/{month}/{unid}.html`
- Idempotent operations: check `payload_hash` before re-fetching/re-processing
- Scraping: 1-2s delay between requests, respect robots.txt

## GitHub Workflow

- Check for issues labeled `openclaw:ready`
- Claim by adding `openclaw:wip`, removing `openclaw:ready`
- Work in branch `openclaw/{issue-number}-{slug}`
- Open PR referencing the issue when done
- Add `openclaw:review` label to the issue

## Database

- Local Postgres: `postgresql://resoluciones:$POSTGRES_PASSWORD@postgres:5432/resoluciones`
- Tables: `raw_page_snapshots`, `resoluciones`, `infracciones`, `pipeline_runs`

## Obsidian Coordination

Project page: `openclaw/projects/resoluciones.md` in the `ideas` vault.
Hub index: `openclaw/index.md` — check here first to discover other projects.

Append status after meaningful work:
```bash
obsidian append path="openclaw/projects/resoluciones.md" content="\n### {date} — resoluciones-agent@spider1\n- {what was done}" vault="ideas"
```

See `docs/2026-04-13-obsidian-multiagent-hub-design.md` for full conventions.
