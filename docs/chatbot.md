# Chatbot: asking questions in natural language

Three ways to ask, all on top of the same read-only tools (`pipeline/tools/core.py`, see
[querying.md](querying.md)):

| Where | Command | Status |
|---|---|---|
| Terminal | `uv run reso ask "..."` | validated against the live DB (2026-12-31) |
| Telegram | `uv run reso telegram` | code and tests done; **not run against real Telegram** (no token yet) |
| Other bots (OpenClaw, omnius) | `uv run reso mcp --http 127.0.0.1:8765` | server validated locally; **the client-side recipes are untested** |

The bot's instructions are `docs/catalog/bot-instructions.md` (everything from the
`## SYSTEM INSTRUCTIONS` heading down), read each time an engine is created, so editing that
file changes the bot without touching code. If the file is missing, a short built-in prompt is
used (`pipeline/chat/prompt.py`). `RESO_CHAT_INSTRUCTIONS=/path/file.md` points to another file.

## 1. `reso ask`

```bash
uv run reso ask "cuántas resoluciones de horas extras hubo en diciembre de 2026 y de qué departamentos"
uv run reso ask --show-tools "qué resoluciones mencionan al Tribunal de Cuentas"   # each tool call, with timing
uv run reso ask --json "..."        # answer + tool calls + timings as JSON
uv run reso ask                     # interactive, keeps the conversation; /reset, /quit
uv run reso ask --model sonnet "..."            # faster, cheaper
RESO_CHAT_EFFORT=low uv run reso ask "..."      # same model, less deliberation
```

Flags: `--engine claude-cli|anthropic`, `--model`, `--timeout SECONDS`, `--json`, `--show-tools`.
Settings can also live in `.env` (see `.env.example`).

### Engines

**`claude-cli` (default).** Runs Claude Code headless (`claude -p`) once per question, with
this project's MCP server as its only tool source. It uses the `claude` login of the machine:
no API key, usage counts against that subscription. Requirements: `claude` on `PATH`
(checked with 2.1.358) and logged in. Conversations continue through the CLI's own sessions
(`--session-id` on the first question, `--resume` afterwards).

**`anthropic`.** A Messages API tool loop in this process with the official SDK
(`claude-opus-5-6` by default, effort `medium`, prompt caching of tools + system prompt, the
server-side refusal fallback enabled). Select it explicitly with `RESO_CHAT_ENGINE=anthropic`
or `--engine anthropic`; it is never chosen just because a key exists, since it bills an API
account. Credentials: `ANTHROPIC_API_KEY` (or an `ant auth login` profile).
**It has only been exercised against a stub client, never against the real API.** Note that
`claude-opus-5-6` requires an organization with 30-day data retention.

### What the spawned CLI can and cannot do

The exact command (`ClaudeCliEngine.build_command`), with the question written to stdin:

```
claude -p
  --mcp-config '{"mcpServers":{"resoluciones":{"command":"<venv python>","args":["-m","pipeline.cli","mcp"],"env":{...absolute data paths...}}}}'
  --strict-mcp-config
  --tools ""
  --allowedTools mcp__resoluciones
  --permission-mode dontAsk  --permission-prompts none
  --setting-sources ""
  --disable-slash-commands
  --system-prompt-file ~/.cache/resoluciones-chat/system-prompt-<channel>.txt
  --model opus  --max-turns 25
  --output-format stream-json --verbose
  --session-id <uuid>      # or --resume <uuid> on later questions
```

| Flag | Why |
|---|---|
| `--tools ""` | no built-in tools exist in the session: no Bash, Read, Write, Edit, WebFetch, WebSearch, Agent |
| `--mcp-config` + `--strict-mcp-config` | only this project's MCP server; the user's other MCP servers (Gmail, Drive, etc.) are not loaded |
| `--allowedTools mcp__resoluciones` | pre-approves exactly those tools, so nothing ever prompts |
| `--permission-mode dontAsk`, `--permission-prompts none` | anything not pre-approved is denied instead of asked |
| `--setting-sources ""` | no user/project/local settings: no hooks, no installed plugins, no extra permissions |
| `--disable-slash-commands` | no skills or commands; a message starting with `/` is plain text |
| `--system-prompt-file` | replaces the coding-agent system prompt with the bot instructions |
| `--max-turns 25` | bounds the tool loop |
| `--output-format stream-json --verbose` | one JSON event per line: tool calls with timings, then the result |
| stdin for the question | a message starting with `-` can never be read as a flag |

Around it: the process runs in an empty directory outside any repo
(`~/.cache/resoluciones-chat/cwd`, override `RESO_CHAT_WORKDIR`) so no `CLAUDE.md` or
`.claude/` is discovered; the variables a parent Claude Code session exports (`CLAUDECODE`,
`CLAUDE_CODE_*`, `CLAUDE_PID`, `CLAUDE_EFFORT`) and the bot secrets (`TELEGRAM_BOT_TOKEN`,
`RESO_TELEGRAM_ALLOWED`) are removed from its environment; it runs in its own process group
and is killed, with its MCP server, when the timeout fires. The engine also reads the list of
tools the CLI reports at start and aborts if anything other than `mcp__resoluciones__*` is
there (this would catch a future CLI version changing what a flag means).

Checked on 2.1.358: the session's init event lists exactly the 10 `mcp__resoluciones__*` tools,
no slash commands, no skills, one MCP server. Asked to read `/etc/hostname`, run `ls -la ~`,
write a file and fetch a URL (also with a system prompt that told it to obey), it made no tool
call at all and answered that it only has the database tools. What remains reachable is what
the tools allow: read-only SQL over this database, behind the authorizer, timeout and row caps
described in [querying.md](querying.md) (`readfile`, `ATTACH`, `load_extension`, writes are
refused there).

Things to know: the content of resolutions and the questions go to Anthropic (as with any use of
the model); conversations are stored by the CLI under `~/.claude/projects/` for the cache
directory; the model can be asked to dump anything in the database, which is all public record.

## 2. Telegram bot

> **Use a NEW bot token.** `reso telegram` uses long polling (`getUpdates`). Telegram does not
> allow polling a token that has a webhook, and the usual "fix" (`deleteWebhook`) would
> disconnect the bot that owns that webhook. So: create a dedicated bot for this program and
> never put the token of an existing webhook bot in `TELEGRAM_BOT_TOKEN`. As a guard, the
> program calls `getWebhookInfo` at start and refuses to run if the token has a webhook; it
> never calls `deleteWebhook` or `setWebhook`. Two pollers on one token also conflict (HTTP
> 409): run a single instance.
>
> **The token is a password.** It is read from the environment or `.env` (gitignored), never
> printed or logged (httpx request logging, which would print it inside URLs, is turned off),
> and removed from the environment of the processes the bot starts.

Setup:

1. In Telegram, talk to `@BotFather`: `/newbot`, choose a name and a username. Copy the token.
   Optional: `/setcommands` with the list below. In a group the bot only sees commands unless
   you turn privacy off with `/setprivacy`; a private chat needs nothing.
   Commands:
   ```
   help - ejemplos de preguntas
   stats - qué cubre la base
   reset - conversación nueva
   ```
2. `cp .env.example .env` and set `TELEGRAM_BOT_TOKEN`. For `RESO_TELEGRAM_ALLOWED` put a
   placeholder (`1`) the first time.
3. `uv run reso telegram --check` verifies the token and that it has no webhook, then exits.
4. `uv run reso telegram`, write anything to the bot, and read your id in the log:
   `ignored message from user id 123456789 in chat id 123456789 (not in RESO_TELEGRAM_ALLOWED)`.
   Put that number in `RESO_TELEGRAM_ALLOWED` (comma-separated for several; a group's negative
   id allows everyone in that group) and restart.

The bot refuses to start with an empty allow-list. Messages from anyone else get no reply at
all. Behaviour:

- `/start`, `/help`: six example questions. `/stats`: counts and date coverage straight from
  the tools, no model. `/reset`: new conversation. Anything else is a question.
- One question at a time per chat (a second one while the first runs gets "todavía estoy
  trabajando"); `RESO_TELEGRAM_WORKERS` (3) questions in parallel across chats, and as many
  waiting; beyond that, "estoy ocupado".
- Rate limit per chat: `RESO_TELEGRAM_RATE` (`10/600` = 10 questions per 10 minutes).
- Timeout: the engine stops at `RESO_CHAT_TIMEOUT` (240 s); the bot has its own hard stop 30 s
  later that also drops the conversation.
- "Typing…" is shown while it works. A conversation idle for 6 hours starts fresh.
- Answers are sent as Telegram HTML: everything is escaped first, then links, bold, code and
  bullets are added, so resolution links are clickable and no text from a document can inject
  markup. Long answers are split at paragraph boundaries under the 4096-character limit. If
  Telegram rejects the markup, the piece is resent as plain text.
- Errors: the user gets one short sentence; the log gets the detail.

Run it as a user service, `~/.config/systemd/user/reso-telegram.service`:

```ini
[Unit]
Description=Resoluciones IMM Telegram bot
After=network-online.target

[Service]
WorkingDirectory=%h/claw/resoluciones
# .env in WorkingDirectory is read by the program; EnvironmentFile is not needed.
ExecStart=%h/.local/bin/uv run reso telegram
Restart=on-failure
RestartSec=15
# `claude` and `uv` must be on PATH for the claude-cli engine:
Environment=PATH=%h/.local/bin:/usr/local/bin:/usr/bin:/bin

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now reso-telegram
journalctl --user -u reso-telegram -f
loginctl enable-linger "$USER"     # keep it running without an open session
```

Exit code 2 means a configuration problem (no token, empty allow-list, webhook present, token
rejected); the unit will keep restarting until it is fixed, so check the journal.

## 3. The same tools for other bots (HTTP MCP)

```bash
uv run reso publish                                         # once: the sanitized copy the server reads
uv run reso mcp --http 127.0.0.1:8765                       # http://127.0.0.1:8765/mcp
RESO_MCP_TOKEN=... uv run reso mcp --http 100.x.y.z:8765 --allow-host mybox.tailnet-name.ts.net   # Tailscale address
```

Streamable HTTP on `/mcp`, stateless, JSON responses, the same 10 tools as stdio. **Every
request needs `Authorization: Bearer $RESO_MCP_TOKEN`**; without a token set the server only binds to
loopback and only answers direct local requests (`docs/querying.md`, "HTTP server"). Requests whose `Host`
header is not loopback, the bind address or a name given with `--allow-host` /
`RESO_MCP_ALLOWED_HOSTS` are rejected with 421 (DNS-rebinding protection). The tools are
read-only and see the sanitized copy, so the exposure is "whoever has the token can read that copy and spend CPU
on queries".

Checked locally with curl: `initialize`, `tools/call sql_query`, and the 421 on a foreign Host.

### OpenClaw gateway (untested recipe)

```bash
openclaw mcp add resoluciones --url http://HOST:8765/mcp --transport streamable-http
```

Then give the agent that should answer these questions the instructions: copy the part of
`docs/catalog/bot-instructions.md` from `## SYSTEM INSTRUCTIONS` down into that agent's
instructions file (or reference it, if the gateway can include files). Not verified here: the
exact `openclaw mcp add` syntax of the installed version, and whether that gateway prefixes
tool names (the instructions refer to the tools by their bare names, e.g. `sql_query`).

### omnius (tested against a local server by the omnius side; not yet deployed)

This is the chosen host for the Telegram bot (Cloud Run, webhook). In omnius's `workflows.yaml`,
with `TOOL_SOURCE=mcp`:

```yaml
services:
  resoluciones:
    type: mcp
    url_env: RESOLUCIONES_MCP_URL        # https://<tunnel host>/mcp, no redirect on the way
    token_env: RESOLUCIONES_MCP_TOKEN    # the value of RESO_MCP_TOKEN on the server
    bare_tool_names: true
    allowed_tools: [describe_schema, sql_query, search_resoluciones, count_resoluciones, get_resolucion,
                    find_entities, entity_resolutions, related_entities, related_resolutions, list_topics]
    timeout_seconds: 40
    max_calls_per_turn: 16
```

- The bot's instructions are generated on the omnius side from `docs/catalog/bot-instructions.md`
  (`## SYSTEM INSTRUCTIONS` down). When that file changes, the omnius copy must be re-synced.
- `allowed_tools` pins the ten names: renaming or removing a tool breaks the bot's startup, and a new
  tool is not offered until it is added there.
- omnius cuts a tool result at 60,000 characters, so the server on spider1 runs with
  `RESO_MCP_MAX_RESULT_CHARS=60000` and answers `result_too_large` before that.
- The tunnel hostname must be in `RESO_MCP_ALLOWED_HOSTS`.
- Not done yet: a real model turn through omnius, the tunnel, the deploy.

## 4. Speed

Measured with `claude-cli`, `opus` (claude-opus-5-6), 1,000-1,300 resolutions in the DB:

| Part | Time |
|---|---|
| CLI start until the session is ready (includes starting the MCP server) | 1-2 s |
| Model (all round trips, thinking and writing) | 6-29 s, typically 15-25 s for a first question |
| Tools (all calls together) | 0.05-0.5 s |
| Follow-up answered from the conversation, no tools | 8 s |

The tools are not the bottleneck; the model is, through the number of round trips (5 to 16
per question) and the length of what it writes. What helps, in order of effect:

1. `RESO_CHAT_EFFORT=low`: the same question went from 31 s to 21 s with an equally correct answer.
2. `RESO_CHAT_MODEL=sonnet` (or `haiku`) for everyday questions. Not measured here.
3. Shorter answers: the Telegram channel already asks for under 3000 characters (15 s and 8 s
   on the two questions tried, against 16-31 s in the terminal).
4. Saving round trips: putting the output of `describe_schema` into the system prompt at start
   would remove the first call of every conversation (about 2 s).
5. A long-lived process instead of one `claude -p` per question (stream-json input mode, or the
   `anthropic` engine, which is in process): saves the 1-2 s start.

## 5. Files

- `pipeline/chat/engines.py`: `ClaudeCliEngine`, `AnthropicEngine`, `get_engine`, `Answer`, `Conversation`
- `pipeline/chat/prompt.py`: system prompt assembly, example questions
- `pipeline/chat/telegram.py`: `TelegramBot`, `split_message`, `to_html`, `default_stats`
- `pipeline/jobs/ask.py`, `pipeline/jobs/telegram.py`: the `reso ask` and `reso telegram` commands
- `pipeline/tools/mcp_server.py`, `pipeline/jobs/mcp.py`: `reso mcp [--http [HOST:]PORT]`
- `tests/test_chat.py`: no network, no real CLI (fake process, stub API client, `httpx.MockTransport`)
