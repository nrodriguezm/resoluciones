# Deploying to spider1: study

Status (2026-12-31): **the retrieval worker is installed and running on spider1**; everything else
in this document (MCP server, gateway, Telegram) is still a study and has not been executed.

## Installed: retrieval worker

| | |
|---|---|
| Code | `~/resoluciones` (clone of this repo, branch `main`) |
| Data | `~/resoluciones-data` (raw HTML, `resoluciones.db`, models, `logs/backfill.log`) |
| Container | `resoluciones-loop`, image `resoluciones:local`, compose project `resoluciones` (`deploy/spider1/docker-compose.yml`), `restart: unless-stopped`, 8 CPUs |
| What it does | `scripts/backfill.sh 2022 50`: months backwards to 2022 through every stage, then re-walks the last 120 days once a day and the last 7 days every 6 hours |

Also installed (2026-12-31): `resoluciones-mcp`, the query tools over MCP with a bearer token, C.I.
masking and a result cap (`docs/querying.md`). It is published on spider1's loopback only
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
ssh spider1 'docker exec resoluciones-loop uv run reso stats'             # counts
```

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

## Target layout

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
  used by both new services. The repo has no Dockerfile yet.
- `reso-loop` mounts `~/resoluciones-data` read-write. `reso-mcp` mounts the same directory; it must
  also be writable at the filesystem level because SQLite WAL readers need the `-shm` file, but the
  tools open the database with `mode=ro` and `query_only`.
- `reso-mcp` publishes **no host port**. The HTTP server has no authentication, so it must only be
  reachable from the gateway over the compose network.
- The web explorer (`reso web`) is optional: a third service bound to `127.0.0.1:8787`, reached with
  an SSH tunnel. It must not be published on the LAN as it is (it has no login, and `/consulta` and
  `/api/tool/*` can return ID-card numbers).

## Steps (when approved)

1. **Stop the loop on the workstation.** Only one crawler may run against the site at a time.
2. **Copy the data**: `rsync -a ~/claw/resoluciones/data/ spider1:~/resoluciones-data/` (about 1 GB
   now, about 8 GB when the backfill is complete). Raw HTML is the source of truth; the database can
   also be rebuilt from it.
3. **Clone the repo** on spider1 and add a `Dockerfile`; build `resoluciones:local`.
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
