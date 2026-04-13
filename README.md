# Resoluciones IMM

Pipeline to ingest, classify, and extract structured data from Intendencia de Montevideo municipal resolutions.

## Source

- Index: `https://www.montevideo.gub.uy/asl/sistemas/gestar/resoluci.nsf/BetaWebFechaApAsc?OpenView`
- Documents: individual resolution pages with infraction tables, public works details, permits, etc.

## MVP Scope

- 2026 resolutions only
- Two-phase: raw HTML corpus, then LLM extraction of structured infraction data
- Postgres (local), later Supabase

## Quickstart

Runs inside the openclaw container on spider1 (192.168.100.150):

```bash
./scripts/bootstrap.sh
python pipeline/jobs/run_all.py --limit 10
```

## Pipeline

```
index_walker -> document_fetcher -> raw_writer -> llm_classifier -> infraction_extractor -> API
```

## Stack

- Python 3.11+
- Postgres 16
- FastAPI
- OpenClaw (agent orchestration)
