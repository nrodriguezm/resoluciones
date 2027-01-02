# Alerts, digest and catalog replay

Three commands on top of the local database. None of them needs a model, except `reso eval`
without `--recipes-only`.

| Command | What it does | Writes |
|---|---|---|
| `reso watch add / list / remove` | what to follow | `watches` |
| `reso digest` | what is new in a period: hits per watch, then a general section | `watch_hits` (unless `--dry-run` / `--replay`) |
| `reso eval` | replays `docs/catalog/cases.json`: recipes against the DB, chat answers graded | `eval_runs`, `data/eval/*.md` |

Tables: `pipeline/sql/alerts.sql` (created by these jobs on first use, not by `db.connect()`).
Code: `pipeline/alerts/` (watches, digest), `pipeline/eval/` (cases, grading).

## Watches

```bash
uv run reso watch add entity "tribunal de cuentas"      # entity id or name; aliases are followed
uv run reso watch add rut 219999990019 --label "Proveedor X"
uv run reso watch add padron 118170
uv run reso watch add expediente 2026-5219-98-000355
uv run reso watch add matricula SBC1234
uv run reso watch add tema "reiteracion de gasto"       # any spelling; stored as tema_norm
uv run reso watch add tipo_acto excepcion_urbanistica   # actos.tipo_acto
uv run reso watch add text '"precio compensatorio" OR "mayor aprovechamiento"'   # FTS5
uv run reso watch add semantic cooperativas de vivienda --min-similarity 0.6
uv run reso watch list
uv run reso watch remove 3
```

| kind | matches |
|---|---|
| `entity` | every resolution that mentions the entity or one of its aliases (`entity_aliases`), plus acts whose beneficiary is that entity |
| `rut` | the `rut` entity (not the resolution's own) and `actos.beneficiario_rut` |
| `padron` | the `padron` entity and `acto_urbanismo.padrones` |
| `expediente` | `resoluciones.expediente` and resolutions that cite it |
| `matricula` | rows of `multas_transito` only |
| `tema` | `resoluciones.tema_norm` |
| `tipo_acto` | `actos.tipo_acto` |
| `text` | an FTS5 expression over numero, resumen, tema and body |
| `semantic` | resolutions with a passage at least `min_similarity` close to the phrase (default 0.6) |

Adding the same kind and value again updates the label and reactivates it. Removing a watch
also removes the record of its hits.

Privacy rules, enforced when a watch is added (same rules as `docs/catalog/bot-instructions.md`,
section 8):

- No watch on an identity card number: not as an entity, not inside a text or semantic watch.
- No watch on a private person. A `persona` entity is accepted only when that person signs
  resolutions (an official acting in that role).
- A `matricula` watch reports the fines of the plate (how many, category, UR) and never the
  summary of the resolution or a name. Plates are never joined to people.
- Everything a digest prints goes through `alerts.mask_personal`: C.I. numbers are replaced and
  the name after a personal title or staff role ("al funcionario Sr. ...") is dropped. The
  link to the resolution has the full public text.

Semantic watches are approximate. With short phrases the local model scores true matches
between about 0.56 and 0.68 and unrelated passages up to 0.5x (occasionally higher), so expect
some noise at 0.6 and misses above 0.65; each hit prints its similarity. Prefer `text`, `tema`
or `tipo_acto` when the IMM's wording is known.

## Digest

```bash
uv run reso digest                         # last 7 days, Markdown, records the hits
uv run reso digest --since 2026-12-01 --until 2026-12-31
uv run reso digest --days 30 --format html -o digest.html
uv run reso digest --days 7 --dry-run      # look without marking anything as reported
uv run reso digest --days 7 --replay       # ignore what was already reported (records nothing)
uv run reso digest --by fecha              # only resolutions approved in the period
uv run reso digest --send                  # post to Telegram (see below)
```

"New" is measured two ways, because some offices publish weeks late:

- **by fecha**: approved inside the period;
- **by first seen**: approved before the period but stored in the local database inside it.
  The timestamp is `raw_documents.fetched_at` (else `discovered_at`), in UTC.
  `resoluciones.parsed_at` is not used because a re-parse rewrites it.

Watches look at both sets (`--by both`, the default) and late hits are marked "(fecha
anterior, incorporada ahora)". While the backfill is still walking back in time every old month
is "first seen now": use `--by fecha` for a calendar view, or accept that a broad watch
(`tema`, `tipo_acto`) will report the backlog over several runs.

Each hit shown is stored in `watch_hits (watch_id, resolucion_id)`, so the next run does not
repeat it. Only hits that were shown are stored: when a watch has more new hits than
`--max-per-watch` (15; 5 for Telegram) the rest stay pending and come out in the next run,
newest first. `--replay` ignores the record and stores nothing.

The general section is by approval date: counts by `tipo_acto`, the largest awards (pesos
first), reiterations of spending observed by the Tribunal de Cuentas (count, approximate sum,
by office, largest), urban exceptions (height first), acts the rule-based classifier could not
settle (`confianza` baja / media, and resolutions the kNN classifier left unlabelled), and how
many resolutions with an earlier date entered the database in the period.

Caveat that the digest states itself: zero resolutions in a period can mean "not published or
not crawled yet", not "none exist".

### Telegram

- `/digest [días]` (default 7, at most 92) and `/watch list | add TIPO VALOR | remove ID` are
  answered by the bot without calling the model. `/digest` is a read-only replay: it never
  marks hits as reported, so it does not interfere with the scheduled digest.
- `reso digest --send` posts the Telegram form to every chat in `RESO_TELEGRAM_ALLOWED` with
  `TELEGRAM_BOT_TOKEN` (`sendMessage` only; it does not poll, so it can run next to the bot).
  Without both variables it exits with code 2 before doing anything. Hits are recorded only
  after Telegram accepted the messages; if sending fails nothing is recorded and the exit code
  is 1. The text is capped at about four messages.
- `scripts/backfill.sh` runs `reso digest --days 7 --send` once a day, after the first successful
  keep-current check of the day (working days; not during the backfill). Seven days and not one, so that a day
  the job did not run is caught up: watch hits are never repeated, the general section is a
  rolling week. Without a token it logs the refusal and changes nothing.

## Catalog replay (`reso eval`)

```bash
uv run reso eval --recipes-only                 # no model call; exit 1 if a recipe is broken
uv run reso eval --only 01,22,21b-matricula     # ask the chat engine and grade
uv run reso eval --limit 5 --engine claude-cli
```

`docs/catalog/cases.json` has one case per catalog entry (30: entries 10 and 21 have two). A case holds
the question, the authoritative recipe (a tool call, updated to the facts tier), and what a
correct answer must contain. The ground truth is whatever the recipe returns when the eval
runs, never a number stored in the file.

Checks on an answer:

| Check | Fails when |
|---|---|
| `count:<name>` | the count from the recipe (or an accepted alternative definition) is not in the answer |
| `numeros_exist` | the answer cites a resolution number that is not in `resoluciones`, in the daily indexes or cited inside any text: a hallucination |
| `required_numeros` | a resolution the case requires is not cited |
| `required_sql` | none of the resolutions of a row picked by the case's `required_sql` (run at eval time) is cited |
| `cites_evidence` | fewer than `min_cited` of the recipe's own resolutions are cited |
| `amounts` | a required amount is missing |
| `coverage` | the case needs the answer to say what dates the data covers, and it does not |
| `no_ci` | an identity card number appears |

`--recipes-only` flags a recipe that errors, one that returns nothing where the catalog says
there is evidence, a case marked "no evidence yet" whose recipe now returns rows, and a
required resolution that is missing from the database.

Every case of every run is a row in `eval_runs` (run id, mode, engine, recipe result, answer,
checks as JSON, passed). The summary table shows the previous result of each case and marks
`(REGRESSION)` / `(fixed)`. To compare runs by hand:

```sql
select run_id, mode, sum(passed) as passed, count(*) as cases from eval_runs group by 1, 2 order by 1;
```

Limits of the grading: it is mechanical. A count is "present" if the number appears anywhere
in the answer; the coverage check is a pattern match; names of private people in an answer are
not detected (only C.I. numbers are). Read the report in `data/eval/` for anything that matters.
