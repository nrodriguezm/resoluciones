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
uv run reso run --from 2026-12-21 --to 2026-12-29     # crawl -> parse -> entities -> embed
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
| Entities | `reso entities` | `resoluciones.texto` | `entities`, `resolucion_entities` |
| Embed | `reso embed` | `resoluciones` | `chunks`, `chunks_vec` |
| Search | `reso search / topics / entity / related / stats` | all | nothing |

Every stage is idempotent, resumable, and logs a row to `pipeline_runs`.
Schema: `pipeline/sql/schema.sql`. Settings and env overrides: `pipeline/config/settings.py`.

## Privacy

Resolutions are public records but contain personal names and ID numbers. Nothing under
`data/` is committed, and test fixtures are anonymized.
