# Deploying to spider1: study

Status (2027-01-01): **the retrieval worker (`resoluciones-loop`) and the query server (`resoluciones-mcp`) are
installed and running on spider1**, from `deploy/spider1/docker-compose.yml`. The OpenClaw gateway and Telegram, from
"What is on spider1 today" on, are a study of 2026-12-31 that was not executed.

## Installed: retrieval worker

| | |
|---|---|
| Code | `~/resoluciones` (clone of this repo, branch `main`) |
| Data | `~/resoluciones-data` (raw HTML, `resoluciones.db`, models, `logs/backfill.log`) |
| Container | `resoluciones-loop`, image `resoluciones:local`, compose project `resoluciones` (`deploy/spider1/docker-compose.yml`), `restart: unless-stopped`, 8 CPUs |
| What it does | `scripts/backfill.sh 2022 50`: months backwards to 2022 through every stage, then keeps current (schedule below) |
| State files | `.crawl.lock`, `.backfill-heartbeat`, `.backfill-next-month`, `.blocked-until`, `.keep-last-recent`, `.keep-last-late`, `.keep-last-digest`, `.publish.lock`, all in the data directory |
| Switch | `.embed-enabled` in the data directory: the loop runs `embed` and `classify` only if this (empty) file exists. Without it semantic search and topic labels stop at the last resolution embedded |
| When a stage fails | the loop publishes nothing, advances no state file, and runs the local stages again every 15 minutes, without crawling (`logs/backfill.log`) |

Also installed (2026-12-31): `resoluciones-mcp`, the query tools over MCP with a bearer token, C.I.
masking and a result cap (`docs/querying.md`, and "The copy that the query server reads" below). It is published on spider1's loopback only
(`127.0.0.1:8791`); the token is in `~/resoluciones/deploy/spider1/.env` on the host. The chat bot is
hosted elsewhere (omnius on Cloud Run) and reaches it through a Tailscale Funnel on the host
(`sudo tailscale funnel --bg --https=8443 http://127.0.0.1:8791`; off with `--https=8443 off`), at
`https://<spider1 tailnet name>:8443/mcp`. Checked from outside the tailnet on 2026-12-31: 401
without the token, 200 with it, no redirect. Port 443 of that name is a tailnet-only serve for the
gateway and was left as it is.

Both containers are in a separate compose project and do not touch the `openclaw-resoluciones` gateway stack.
The copy of the data on the workstation is a frozen snapshot from the moment of the move; **do not
start the loop on the workstation again** while this worker runs (one crawler only).

```bash
ssh spider1 'tail -n 20 ~/resoluciones-data/logs/backfill.log'            # progress
ssh spider1 'cd ~/resoluciones && git pull && docker compose -f deploy/spider1/docker-compose.yml up -d --build'   # update
ssh spider1 'docker stop resoluciones-loop'                               # stop (safe at any time)
ssh spider1 'docker exec resoluciones-loop uv run reso status'            # lock, month, blocks, disk (--json)
ssh spider1 'docker exec resoluciones-loop uv run reso stats'             # counts
```

Stopping or updating in the middle of a month is safe: every downloaded document is committed on its
own, so the restarted loop asks again for that month's listings (about 30 requests) and downloads only
what is missing. A restart during the 2-hour wait after a block waits out the rest (`.blocked-until`).

### One crawler: the lock

`scripts/backfill.sh` holds an `flock` on `.crawl.lock` for its whole life, and `reso crawl` (so also
`reso run`) takes the same lock. A second one waits 5 seconds, prints who holds it and ends with **exit
code 4** without any request. The kernel frees the lock when the process ends, so nothing stale is left
after a crash or a container restart; never delete the file by hand. It works between containers and
the host because they share the file, but it covers **one data directory**: a crawl on another machine
or with another data directory is not stopped by it.

Manual crawls therefore need the loop stopped. `RESO_REQUEST_DELAY` can only slow a crawl down: values
under 2.5 s are ignored.

The other stages do not take the lock. SQLite allows one writer at a time and each job waits up to 60 s
for its turn, so, next to a loop that is **crawling**:

| Command | Next to the loop |
|---|---|
| `reso status`, `stats`, `sql`, `tool`, `search`, `web`, `mcp` | safe: they only read |
| `reso parse`, `entities`, `facts`, `embed`, `classify` | safe: they commit in small batches. If the loop reaches the same stage meanwhile, both do the same work and one may fail on a duplicate key; the next run completes it |
| `reso aliases` | safe, but it works on the whole database: if the loop reaches `entities` or `aliases` meanwhile, run it again afterwards |
| any stage with `--rebuild`, `parse --reparse` | **stop the loop first**: they delete whole tables and can hold the write lock for more than 60 s, which makes the loop's crawl fail (it waits 15 minutes and retries) and shows empty tables to the readers meanwhile |

### Keep-current schedule

Once January of the start year is done (the state file is past it), the loop never walks back again:

| Check | Listings asked for | When (default) | Variables |
|---|---|---|---|
| recent | from the 1st of the previous month to yesterday | every 6 h, Monday to Friday, starting between 8 and 20 h: two per day | `RESO_KEEP_INTERVAL_HOURS`, `RESO_KEEP_DAYS` (`12345`), `RESO_KEEP_FROM_HOUR`, `RESO_KEEP_UNTIL_HOUR` |
| late publication | the three months before the current one, to yesterday | every 7 days, in place of a recent check | `RESO_LATE_INTERVAL_DAYS`, `RESO_LATE_MONTHS` |

One listing is one request, and each new resolution is one more. Per working day that is **about 90
listing requests (62 to 122)**, plus 60 more on the day of the weekly check, plus the 50 to 80 documents
published that day: some 6 minutes of crawling at 2.5 s. Nothing at weekends. (Before, the loop asked for
141 listings every day.) Each check logs what it listed for the first time, by month and by
office, for example `crawl new: 15 newly listed in 2026-10-01..2027-01-03 by month [2026-10=15] by office [/4700=15]`;
that line is how to confirm that /1500 and /4700 publish late. If they publish later than three months, raise
`RESO_LATE_MONTHS`.

- The times of the last checks are files, so a restart does not repeat a check.
- A block is handled as in the backfill: wait 2 hours (`RESO_BLOCK_SLEEP` can only make it longer), try again. The check stays due.
- A check that ends with documents or listings missing is retried after 30 minutes, at most 3 times; the
  rest is left to the next check, with a `WARNING` in the log. In the backfill a month with pending
  documents is retried without limit, and one where only listings fail is left after 3 tries (`reso status`
  keeps showing it as incomplete). When five listings in a row fail the site is down: the crawl stops asking
  and the loop retries every 30 minutes, without giving the range up.
- After an outage longer than the late window, delete `.backfill-next-month`: the loop walks all the
  months again (listings only for what it already has).

### Health and logs

- `reso status` reads the database and the state files: no request, no write.
- The container has a `healthcheck` on the heartbeat file: unhealthy after 3 hours without a beat
  (`RESO_HEARTBEAT_MAX_AGE`, seconds). The loop beats before each stage and every 5 minutes while it sleeps, so the
  longest normal silence is the crawl of a month (1 to 1.5 h), not the block sleep. Docker only
  reports it (`docker ps`); nothing restarts the container for it.
- `logs/backfill.log` rotates at 5 MB into `backfill.log.1` ... `.5` (`RESO_LOG_MAX_BYTES`, `RESO_LOG_KEEP`); follow it
  with `tail -F`. Docker's own logs are capped at 3 files of 10 MB for each service.

### The copy that the query server reads

`resoluciones-mcp` does not see the database. It mounts two directories read-only: `serve/`, with the copy
without C.I. numbers that `reso publish` writes, and `models/`. What is in the copy: `docs/querying.md`,
"HTTP server". The loop runs `reso publish` after the other stages of each range, so the bot is as current as the
last range that was processed.

| | |
|---|---|
| Files | `serve/resoluciones.db` (2.1 GB for a 2.3 GB database, plus as much while it is rebuilt), `.serve-vectors.db` (220 MB, only a cache), `.ci-key` |
| Time, with 47,000 resolutions | 70 to 95 s on the workstation with 8 processes. The **first** one also computes 46,000 vectors: 16 minutes there |
| Replacement | atomic; the server reads the new file from the next query on, without a restart |
| `.ci-key` | random, created by the first run, mode 0600. Keep it secret and with the data: with it the tokens can be turned back into numbers. If it is lost the next copy has other tokens, nothing else breaks |

**First deployment of this version**, in this order (the old server keeps answering until the last step):

```bash
cd ~/resoluciones && git pull
mkdir -p ~/resoluciones-data/serve          # or Docker creates it as root and publish cannot write
docker compose -f deploy/spider1/docker-compose.yml build
docker compose -f deploy/spider1/docker-compose.yml up -d reso-loop
docker exec resoluciones-loop uv run reso publish --wait   # waits if the loop is publishing; then wait for its summary line
docker compose -f deploy/spider1/docker-compose.yml up -d reso-mcp
docker logs --tail 5 resoluciones-mcp       # "serving 10 tools ... bearer token, sanitized copy"
```

`reso aliases` reads the acts that the last `reso facts` wrote (the single RUT of an act), so after a new version of the
facts run `reso aliases` again after `reso facts`; otherwise its effect on the actors shows up only in the next cycle.

A change of the views (`pipeline/sql/facts.sql`) needs `reso facts` and then `reso publish --wait` in the loop container. Two publishes never
run at once: `--wait [SECONDS]` (1800 by default) waits for the other to end, and the loop uses it too. The best moment is just after the
"publish ..." line of `logs/backfill.log`, when the next range starts to crawl.

Later updates need nothing special, except when `SANITIZER_VERSION` changes: run `reso publish` with the new
image before starting the new `reso-mcp`, which refuses the old copy. To go back, check out the previous commit,
build, and start `reso-mcp`; `serve/` can stay, unless `SANITIZER_VERSION` changed: then run `reso publish` with that image first. Rotating `RESO_MCP_TOKEN` is an edit of `.env` and `up -d reso-mcp`.

### Supplier register (optional)

`reso aliases` reads `ruts.csv` from the data directory (`RESO_RUT_REGISTER` overrides the path) and
gives RUTs to companies by name (`docs/coherence.md`). The sister project writes the file to
`~/rupe-data/export/ruts.csv`, which the containers do not see, so it is copied after each export.
Neither the compose file nor the image changes:

```bash
ssh spider1 'cp ~/rupe-data/export/ruts.csv ~/resoluciones-data/ruts.csv.tmp && mv ~/resoluciones-data/ruts.csv.tmp ~/resoluciones-data/ruts.csv'
ssh spider1 'docker exec resoluciones-loop uv run reso aliases && docker exec resoluciones-loop uv run reso facts'   # or wait for the loop
```

Copy under another name and rename, as above: the loop can read the file at any moment. To undo every
RUT of the register, delete the file and run the same two jobs.

## What is on spider1 today

Host: 20 CPU threads, 31 GB RAM (about 16 GB available), 292 GB free disk, Docker 29, Python 3.12.
No usable GPU (the driver reports no devices). No `uv` and no `claude` CLI on the host. Load average
was about 10 during the inspection, from unrelated workloads.

The `openclaw-resoluciones` stack from issue #1 exists and is running, but it is an empty shell from
April 2026:

| Piece | State found |
|---|---|
| `~/openclaw-resoluciones/docker-compose.yml` | gateway + Postgres 16, ports 18791/18792 and 127.0.0.1:5433 |
| Gateway image | `openclaw:local`, version 2026.2.19 (the other stack on the host that has a working Telegram bot runs 2026.6.9) |
| `~/.openclaw-resoluciones/openclaw.json` | model `openai-codex/gpt-5.3-codex`; no `mcp`, no `channels`, no `plugins` section |
| Workspace | empty |
| Postgres `resoluciones` | 0 tables |
| Tailscale inside the gateway container | logged out, waiting for an auth URL since the last restart |

Another OpenClaw stack on the same host already does what we need and is the template to copy: its
gateway reads an MCP server over streamable HTTP on the compose network and talks to Telegram with an
allowlist. Its `openclaw.json` has this shape:

```json
{
  "mcp": {"servers": {"<name>": {
    "url": "http://<mcp-container>:8765/mcp",
    "transport": "streamable-http",
    "toolFilter": {"include": ["..."]}
  }}},
  "channels": {"telegram": {
    "enabled": true, "tokenFile": "<path>", "dmPolicy": "allowlist", "allowFrom": [<telegram user ids>]
  }},
  "plugins": {"entries": {"telegram": {"enabled": true}}}
}
```

## Target layout (study, not executed)

What runs today differs: both services are in the compose project `resoluciones`, and `reso-mcp` has a token, reads only
the sanitized copy and is published on the host's loopback ("Installed" above).

Everything for this project lives in the one compose project `openclaw-resoluciones`:

```
openclaw-resoluciones (compose project, one private network)
├── openclaw-gateway   existing; upgraded image; gains mcp + telegram config
├── reso-mcp           NEW  `reso mcp --http 0.0.0.0:8765`, no published port
├── reso-loop          NEW  `scripts/backfill.sh 2022 50` (retrieval + processing), restart: unless-stopped
└── postgres           existing, unused by the pipeline (keep or remove, see decisions)

~/resoluciones            git clone of this repo (build context)
~/resoluciones-data       data dir: raw/, resoluciones.db, models/, logs/   (RESO_DATA_DIR)
```

- One image `resoluciones:local`, built from this repo (`python:3.12-slim` + `uv sync --frozen`),
  used by both new services (`Dockerfile`).
- `reso-loop` mounts `~/resoluciones-data` read-write. `reso-mcp` mounts the same directory; it must
  also be writable at the filesystem level because SQLite WAL readers need the `-shm` file, but the
  tools open the database with `mode=ro` and `query_only`.
- `reso-mcp` publishes **no host port**. It needs `RESO_MCP_TOKEN` also on the
  compose network.
- The web explorer (`reso web`) is optional: a third service bound to `127.0.0.1:8787`, reached with
  an SSH tunnel. It must not be published on the LAN as it is (it has no login, and `/consulta` and
  `/api/tool/*` can return ID-card numbers).

## Steps (when approved)

1. **Stop the loop on the workstation.** Only one crawler may run against the site at a time.
2. **Copy the data**: `rsync -a ~/claw/resoluciones/data/ spider1:~/resoluciones-data/` (about 1 GB
   now, about 8 GB when the backfill is complete). Raw HTML is the source of truth; the database can
   also be rebuilt from it.
3. **Clone the repo** on spider1 and build `resoluciones:local`.
4. **Add `reso-mcp` and `reso-loop`** to `~/openclaw-resoluciones/docker-compose.yml`; `docker compose
   up -d reso-mcp reso-loop`. Check `reso stats` inside the container and the last lines of
   `~/resoluciones-data/logs/backfill.log`.
5. **Upgrade the gateway image** to the version the working stack uses and confirm it starts with
   the existing config.
6. **Edit `~/.openclaw-resoluciones/openclaw.json`** (after a backup copy): add `mcp.servers.resoluciones`
   pointing at `http://reso-mcp:8765/mcp`, the Telegram channel with `tokenFile`, `dmPolicy:
   "allowlist"` and `allowFrom`, the telegram plugin, and the chosen model. Put
   `docs/catalog/bot-instructions.md` in the workspace as the agent's instructions.
7. **Restart only the resoluciones gateway** and replay a handful of catalog questions from Telegram;
   compare the numbers with `reso eval`.

Rollback: `docker compose stop reso-mcp reso-loop`, restore the backed-up `openclaw.json` and the
previous image tag, restart the gateway. The data directory is untouched by a rollback.

## Not verified

These are assumptions until someone tries them:

- **OpenClaw 2026.2.19 and MCP.** Whether the installed gateway version understands the `mcp.servers`
  block is unknown; the working example runs 2026.6.9. Hence step 5.
- **Host header check.** `reso mcp --http` rejects unknown `Host` values. The gateway will send
  `Host: reso-mcp:8765`, so the service needs `--allow-host reso-mcp` (or `RESO_MCP_ALLOWED_HOSTS`).
  Not tried from a container.
- **Tool names.** The gateway may want a `toolFilter`; our ten tools are listed in `docs/querying.md`.
- **Answer quality on the gateway's model.** All measurements so far (`reso eval`) used Claude Opus
  through `claude -p`. The gateway is configured for a different model; nothing is known about how it
  answers the catalog.
- **Crawl from spider1.** If spider1 leaves through the same public address as the workstation, the
  site's bot protection sees the same client; if not, it is a new one. Either way: one crawler, same
  2.5 s delay, never a second one "to catch up".
- **Load.** Embedding uses all cores for about 3 minutes per month of documents. spider1 is already
  busy; consider `nice` or a CPU limit on `reso-loop`.

## Decisions for the owner

1. **Go or no-go**, and whether the retrieval loop moves to spider1 or stays on the workstation
   (then the database has to be copied over on a schedule, which is worse).
2. **Telegram**: a new BotFather token (never one used by another bot) and the allowed user IDs.
3. **Model for answers** on the gateway, and with which credentials.
4. **Postgres container**: keep for the later Supabase/Postgres path (#10) or remove.
5. **Tailscale in the gateway container**: re-authenticate or drop the Tailscale entrypoint. Telegram
   long polling only needs outbound access, so it is not required for the bot.

## Security notes

- The gateway token, the Telegram token and any model credentials stay in files on spider1
  (`.env`, `secrets/`), never in this repository.
- The bot must run with `dmPolicy: "allowlist"`: the corpus contains names and ID-card numbers, and
  `sql_query` can return them.
- Plates are never joined to person names or ID-card numbers; the bot instructions say so and the
  fine lists do not contain them, but the rule also applies to anything built on top.
