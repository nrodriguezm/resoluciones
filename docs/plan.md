# Plan

High-level roadmap. The live version is the tracking issue on GitHub (#37, "Roadmap") with one epic per
track and the work items as sub-issues; this file explains the order and the reasons.

Snapshot (2026-12-31): May to December 2026 ingested and processed (about 9,000 resolutions, 262,000
traffic-fine rows); the retrieval loop is walking back to 2022. The pipeline was merged to `main` in PR #21.

## Tracks

| Track | Goal | State |
|---|---|---|
| A. Ingestion and coverage (#23) | every resolution from 2022 on, kept fresh daily, under 50 GB | running; about 55 h of crawl left at the rate the site tolerates |
| B. Facts and classification (#24) | each resolution has a kind of act and its key fields, in SQL | working; known errors listed in #22 |
| C. Search and query tools (#25) | keyword + semantic + SQL, one tool registry, MCP server | working, validated locally |
| D. Chatbot (#26) | answer catalog questions from Telegram with checked numbers | works locally (`reso ask`); Telegram never run with a real token |
| E. Products (#27) | web explorer, alerts and digest, traffic fines, further use cases | first versions working |
| F. Deployment (#28) | run loop, MCP server and bot on spider1; survive reboots | studied, not executed (`docs/deploy-spider1.md`) |

## Order of work

1. ~~Merge PR #21~~ Done (2026-12-31).
2. **Finish the backfill** (track A). Nothing else should compete with it for the site: one crawler,
   2.5 s between requests. While it runs, re-check parse failures, new topic spellings and rule
   misses as each older year arrives.
3. **Make the loop durable** (A/F): it runs on spider1 and restarts by itself. The hardening of #29 adds
   the single-crawler lock, log rotation, a heartbeat with a Docker healthcheck, `reso status`, and an explicit
   keep-current mode for when the backfill reaches January 2022 (two checks per working day of the last two
   months, a weekly one of the last three for the offices that publish late; `docs/deploy-spider1.md`).
4. **Fix the facts that the headline questions depend on** (#22): the height-exception view misses
   at least one case; exemptions and appeals views need tighter definitions.
5. **Go live on Telegram** (D), once the owner provides a new bot token and the allowed user IDs.
   Choose the answer model with `reso eval` numbers, not by default.
6. **Deploy to spider1** (F) if approved.
7. **Products** (E) in the order of `docs/insights/mvp-proposals.md`: observed-spending monitor,
   digest, awards table, urban-exceptions register. Several are only meaningful with years of data.

## Principles

- Local first: one SQLite file, CPU embeddings, no cloud call in the pipeline. A model is used only
  to answer questions, and optionally to label the resolutions the rules cannot confirm.
- Never work around the site's bot protection. When it answers with a challenge, wait.
- The repository is public and the documents contain personal data: `data/` is never committed,
  fixtures are anonymized, docs carry no names of private individuals and no ID-card numbers.
- Plates are searchable; they are never joined to a person.
- Every number the bot gives must be reproducible with a SQL query on the same database.

## Open decisions (owner)

- Telegram token and allowed users; where the bot runs.
- Answer model and budget (Opus measured at about USD 0.55 per question at list price).
- Whether to send resolution text to an API for the optional classification pass (#5).
- spider1 deployment: go or no-go, and what to do with the unused Postgres container.

## Known limits

- A few bulk fine lists (9 of 1,020 on 2027-01-01) lost one row each before they were published: the page
  itself skips a number. They stay `completo = 0` and the plate cannot be recovered.
- Traffic fines carry no offence date, place or driver; geolocation needs another source (#17).
- The semantic model has a 128-token window; long resolutions are chunked.
- Classification accuracy was measured on 150 rows labelled by one annotator, December 2026 only.
