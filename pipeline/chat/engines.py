"""Chat engines: a question in natural language in, an answer grounded in the query tools out.

One interface, two implementations:

    engine.answer(question, history) -> Answer(text, tool_calls, engine, seconds, ...)

`history` is a Conversation the caller keeps per chat; the engine stores in it whatever it
needs to continue (a Claude Code session id, or the Messages API message list).

- ClaudeCliEngine ("claude-cli", the default): runs Claude Code headless (`claude -p`) with
  only this project's MCP server attached and every built-in tool removed. No API key: it
  uses the CLI's own login.
- AnthropicEngine ("anthropic"): a Messages API tool loop over tool_specs("anthropic") with
  the official SDK, in process. Needs ANTHROPIC_API_KEY (or an `ant auth login` profile).

Questions may come from Telegram, so the CLI engine is built to give the model nothing but
the read-only tools; see build_command() and docs/chatbot.md.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from pipeline.chat import prompt as prompt_mod
from pipeline.config import settings

DEFAULT_TIMEOUT = float(os.getenv("RESO_CHAT_TIMEOUT", "240"))
MCP_SERVER_NAME = "resoluciones"
MCP_TOOL_PREFIX = f"mcp__{MCP_SERVER_NAME}__"

CLI_DEFAULT_MODEL = "opus"                 # CLI alias; resolved to claude-opus-5-6 by Claude Code 2.1.358
API_DEFAULT_MODEL = "claude-opus-5-6"
API_MODEL_ALIASES = {"opus": "claude-opus-5-6", "sonnet": "claude-sonnet-5-6", "haiku": "claude-haiku-5-5"}


class EngineError(Exception):
    """The engine could not produce an answer. str(exc) is safe to log; `user_message` is
    the short sentence to show the person who asked."""

    user_message = "No pude responder esa pregunta (error interno). Probá de nuevo en un momento."


class EngineTimeout(EngineError):
    user_message = "La consulta tardó demasiado y la corté. Probá con una pregunta más acotada."


@dataclass
class ToolCall:
    name: str
    arguments: dict
    seconds: float | None = None
    error: bool = False

    def to_dict(self) -> dict:
        return {"name": self.name, "arguments": self.arguments, "seconds": self.seconds, "error": self.error}


@dataclass
class Answer:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    engine: str = ""
    seconds: float = 0.0
    model: str = ""
    meta: dict = field(default_factory=dict)   # engine-specific timings, token usage, cost

    def to_dict(self) -> dict:
        return {
            "text": self.text, "engine": self.engine, "model": self.model,
            "seconds": round(self.seconds, 2),
            "tool_calls": [call.to_dict() for call in self.tool_calls],
            "meta": self.meta,
        }


@dataclass
class Conversation:
    """History of one chat. `turns` is for humans and fallbacks; `state` belongs to the engine."""

    turns: list[tuple[str, str]] = field(default_factory=list)
    state: dict = field(default_factory=dict)

    def reset(self) -> None:
        self.turns.clear()
        self.state.clear()


OnTool = Callable[[ToolCall], None]


# ------------------------------------------------------------------ claude -p

# Variables a Claude Code session exports to its children. A nested `claude` that inherits
# them believes it is a child of that session (shared messaging socket, session id, effort).
_SESSION_ENV_EXACT = {"CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT"}
_SESSION_ENV_KEEP = {"CLAUDE_CONFIG_DIR", "CLAUDE_CODE_OAUTH_TOKEN"}   # where the login lives
# Secrets of this project that neither the CLI nor the MCP server needs.
_SECRET_ENV = {"TELEGRAM_BOT_TOKEN", "RESO_TELEGRAM_ALLOWED"}


def child_env(environ: dict | None = None) -> dict:
    """Environment for the spawned CLI: the caller's, minus session markers and bot secrets."""
    env = dict(os.environ if environ is None else environ)
    for key in list(env):
        if key in _SESSION_ENV_KEEP:
            continue
        if key in _SESSION_ENV_EXACT or key.startswith("CLAUDE_CODE_") or key in _SECRET_ENV:
            del env[key]
    return env


def default_workdir() -> Path:
    """An empty directory outside any project, so no CLAUDE.md or .claude/ is discovered.
    It must be stable: Claude Code stores sessions per working directory."""
    base = os.getenv("RESO_CHAT_WORKDIR")
    if base:
        return Path(base)
    cache = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    return cache / "resoluciones-chat" / "cwd"


def mcp_config() -> dict:
    """The one MCP server the CLI gets: this interpreter running `reso mcp` over stdio.
    Data paths are made absolute because the server starts in the empty working directory."""
    data_env = {
        "RESO_DATA_DIR": str(settings.DATA_DIR.resolve()),
        "RESO_RAW_DIR": str(settings.RAW_DATA_DIR.resolve()),
        "RESO_DB_PATH": str(settings.DB_PATH.resolve()),
    }
    return {
        "mcpServers": {
            MCP_SERVER_NAME: {
                "command": sys.executable,
                "args": ["-m", "pipeline.cli", "mcp"],
                "env": data_env,
            }
        }
    }


class ClaudeCliEngine:
    name = "claude-cli"

    def __init__(self, model: str | None = None, timeout: float | None = None, channel: str = "terminal",
                 workdir: Path | None = None, claude_bin: str | None = None, popen=None):
        self.model = model or os.getenv("RESO_CHAT_MODEL") or CLI_DEFAULT_MODEL
        self.effort = os.getenv("RESO_CHAT_EFFORT") or None
        self.timeout = DEFAULT_TIMEOUT if timeout is None else timeout
        self.channel = channel
        self.workdir = Path(workdir) if workdir else default_workdir()
        self.claude_bin = claude_bin or os.getenv("RESO_CLAUDE_BIN") or "claude"
        self.max_turns = int(os.getenv("RESO_CHAT_MAX_TURNS", "25"))
        self._popen = popen or subprocess.Popen

    # -- command line ------------------------------------------------------

    def _prompt_file(self) -> Path:
        self.workdir.mkdir(parents=True, exist_ok=True)
        path = self.workdir.parent / f"system-prompt-{self.channel}.txt"
        text = prompt_mod.system_prompt(self.channel)
        if not path.exists() or path.read_text(encoding="utf-8") != text:
            path.write_text(text, encoding="utf-8")
        return path

    def build_command(self, session_id: str, resume: bool) -> list[str]:
        """Every flag below was checked against `claude --help` of 2.1.358. The question is
        NOT here: it goes in on stdin, so a message that starts with '-' cannot be a flag."""
        cmd = [
            self.claude_bin, "-p",
            # MCP: only the server given here; user/project/plugin MCP servers are ignored.
            "--mcp-config", json.dumps(mcp_config()),
            "--strict-mcp-config",
            # Built-in tools: none (no Bash, Read, Write, Edit, WebFetch, WebSearch, Agent...).
            "--tools", "",
            # Pre-approve exactly this server's tools; nothing else is ever allowed, and
            # anything that would ask for permission is denied instead of prompting.
            "--allowedTools", f"mcp__{MCP_SERVER_NAME}",
            "--permission-mode", "dontAsk",
            "--permission-prompts", "none",
            # No user/project/local settings: no hooks, no plugins, no extra permissions.
            "--setting-sources", "",
            # No skills or slash commands (a message starting with "/" is just text).
            "--disable-slash-commands",
            # Replace Claude Code's coding-agent system prompt with the bot's instructions.
            "--system-prompt-file", str(self._prompt_file()),
            "--model", self.model,
            "--max-turns", str(self.max_turns),
            # One JSON event per line: tool calls with timings, then the final result.
            "--output-format", "stream-json", "--verbose",
        ]
        if self.effort:
            cmd += ["--effort", self.effort]
        cmd += ["--resume", session_id] if resume else ["--session-id", session_id]
        return cmd

    # -- one run of the CLI ------------------------------------------------

    def _run(self, question: str, session_id: str, resume: bool, on_tool: OnTool | None):
        started = time.perf_counter()
        cmd = self.build_command(session_id, resume)
        stderr = tempfile.TemporaryFile()
        try:
            proc = self._popen(
                cmd, cwd=str(self.workdir), env=child_env(), stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=stderr, text=True, encoding="utf-8",
                start_new_session=True,   # own process group: a timeout kills the MCP server too
            )
        except FileNotFoundError as exc:
            raise EngineError(f"claude CLI not found ({self.claude_bin}): {exc}") from exc

        timed_out = threading.Event()

        def kill():
            timed_out.set()
            _kill_group(proc)

        timer = threading.Timer(self.timeout, kill)
        timer.daemon = True
        timer.start()
        calls: list[ToolCall] = []
        pending: dict[str, tuple[ToolCall, float]] = {}
        texts: list[str] = []
        result: dict | None = None
        init: dict | None = None
        first_event = None
        try:
            try:
                proc.stdin.write(question)
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            for line in proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                now = time.perf_counter()
                kind = event.get("type")
                if kind == "system" and event.get("subtype") == "init":
                    init = event
                    first_event = now - started
                    foreign = [t for t in event.get("tools", []) if not t.startswith(MCP_TOOL_PREFIX)]
                    if foreign:   # defence in depth: never let a turn run with anything else attached
                        _kill_group(proc)
                        raise EngineError(f"refusing to run: CLI exposed unexpected tools {foreign}")
                elif kind == "assistant":
                    for block in (event.get("message") or {}).get("content") or []:
                        if block.get("type") == "text" and block.get("text"):
                            texts.append(block["text"])
                        elif block.get("type") == "tool_use":
                            name = str(block.get("name", "")).removeprefix(MCP_TOOL_PREFIX)
                            pending[block.get("id")] = (ToolCall(name, block.get("input") or {}), now)
                elif kind == "user":
                    content = (event.get("message") or {}).get("content")
                    for block in content if isinstance(content, list) else []:
                        if block.get("type") != "tool_result":
                            continue
                        entry = pending.pop(block.get("tool_use_id"), None)
                        if entry is None:
                            continue
                        call, t0 = entry
                        call.seconds = round(now - t0, 3)
                        call.error = bool(block.get("is_error"))
                        calls.append(call)
                        if on_tool:
                            on_tool(call)
                elif kind == "result":
                    result = event
            code = proc.wait()
        finally:
            timer.cancel()
            if proc.poll() is None:
                _kill_group(proc)
            stderr.seek(0)
            err_text = stderr.read().decode("utf-8", "replace").strip()
            stderr.close()

        if timed_out.is_set():
            raise EngineTimeout(f"claude -p exceeded {self.timeout:.0f}s and was killed")
        return {
            "code": code, "result": result, "init": init, "calls": calls, "texts": texts,
            "stderr": err_text, "seconds": time.perf_counter() - started, "first_event": first_event,
        }

    # -- public ------------------------------------------------------------

    def answer(self, question: str, history: Conversation | None = None, on_tool: OnTool | None = None) -> Answer:
        history = history if history is not None else Conversation()
        session_id = history.state.get("session_id")
        resume = session_id is not None
        if not resume:
            session_id = str(uuid.uuid4())
        run = self._run(question, session_id, resume, on_tool)
        if resume and run["result"] is None and "No conversation found" in run["stderr"]:
            # The session file is gone (cache cleaned, other machine). Start a new one and
            # hand it the transcript we kept.
            session_id = str(uuid.uuid4())
            run = self._run(_with_transcript(history.turns, question), session_id, False, on_tool)
        result = run["result"]
        if result is None:
            raise EngineError(f"claude -p exited {run['code']} without a result: {run['stderr'][-500:]}")
        if result.get("is_error"):
            detail = result.get("result") or result.get("subtype") or run["stderr"][-300:]
            raise EngineError(f"claude -p reported an error ({result.get('subtype')}): {str(detail)[:500]}")
        text = (result.get("result") or "\n".join(run["texts"])).strip()
        history.state["session_id"] = result.get("session_id") or session_id
        history.turns.append((question, text))
        tools_s = round(sum(call.seconds or 0 for call in run["calls"]), 2)
        # duration_api_ms and total_cost_usd of a resumed session are running totals of the
        # whole session (observed on 2.1.358): report this question's share.
        totals = history.state.get("cli_totals") or {} if resume else {}
        api_ms = result.get("duration_api_ms") or 0
        cost = result.get("total_cost_usd")
        api_s = round((api_ms - totals["api_ms"] if api_ms >= totals.get("api_ms", api_ms + 1) else api_ms) / 1000, 2)
        if cost is not None and cost >= totals.get("cost", cost + 1):
            cost_here = cost - totals["cost"]
        else:
            cost_here = cost
        history.state["cli_totals"] = {"api_ms": api_ms, "cost": cost or 0}
        usage = result.get("usage") or {}
        meta = {
            "session_id": history.state["session_id"],
            "cli_startup_s": round(run["first_event"], 2) if run["first_event"] is not None else None,
            "model_api_s": api_s,
            "tools_s": tools_s,
            "cli_turn_s": round((result.get("duration_ms") or 0) / 1000, 2),
            "num_turns": result.get("num_turns"),
            "cost_usd": round(cost_here, 4) if cost_here is not None else None,
            "tools_exposed": len((run["init"] or {}).get("tools") or []),
            "input_tokens": usage.get("input_tokens"),
            "cache_read_tokens": usage.get("cache_read_input_tokens"),
            "cache_write_tokens": usage.get("cache_creation_input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "permission_denials": result.get("permission_denials") or [],
        }
        model = (run["init"] or {}).get("model") or self.model
        return Answer(text=text, tool_calls=run["calls"], engine=self.name, seconds=run["seconds"],
                      model=model, meta=meta)


def _kill_group(proc) -> None:
    """Kill the CLI and everything it started (it leads its own process group)."""
    try:
        if isinstance(proc, subprocess.Popen):
            os.killpg(proc.pid, signal.SIGKILL)
        else:            # a test double: never signal a pid we did not create
            proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except Exception:
            pass


def _with_transcript(turns: list[tuple[str, str]], question: str, keep: int = 6) -> str:
    if not turns:
        return question
    lines = ["(Earlier in this conversation, for context)"]
    for asked, answered in turns[-keep:]:
        lines += [f"User: {asked}", f"Assistant: {answered[:1500]}"]
    lines += ["", "(New question)", question]
    return "\n".join(lines)


# ------------------------------------------------------------------ Messages API

class AnthropicEngine:
    """Manual tool loop on the Messages API (the loop and the tools run in this process).

    Caching: the tool list and the system prompt are byte-stable, so one breakpoint on the
    system block caches both (1 h TTL: a personal bot has long idle gaps); top-level
    cache_control caches the growing conversation tail. History is append-only, which the
    current models require for replayed thinking blocks.
    """

    name = "anthropic"
    BETAS = ["server-side-fallback-2026-07-01"]

    def __init__(self, model: str | None = None, timeout: float | None = None, channel: str = "terminal",
                 client=None, call_tool=None, max_iterations: int = 20):
        model = model or os.getenv("RESO_CHAT_MODEL") or API_DEFAULT_MODEL
        self.model = API_MODEL_ALIASES.get(model, model)
        self.effort = os.getenv("RESO_CHAT_EFFORT") or "medium"
        self.timeout = DEFAULT_TIMEOUT if timeout is None else timeout
        self.channel = channel
        self.max_iterations = max_iterations
        from pipeline.tools import core   # here, so importing this module stays cheap

        self._call_tool = call_tool or core.call_tool
        self._tools = core.tool_specs("anthropic")
        self._system = [{
            "type": "text",
            "text": prompt_mod.system_prompt(channel),
            "cache_control": {"type": "ephemeral", "ttl": "1h"},
        }]
        if client is None:
            import anthropic

            client = anthropic.Anthropic()   # ANTHROPIC_API_KEY, or an `ant auth login` profile
        self.client = client

    def _create(self, messages: list, remaining: float):
        return self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            system=self._system,
            tools=self._tools,
            messages=messages,
            cache_control={"type": "ephemeral"},
            output_config={"effort": self.effort},
            betas=self.BETAS,
            fallbacks="default",          # a safety-classifier decline is retried server-side
            timeout=max(5.0, remaining),
        )

    def answer(self, question: str, history: Conversation | None = None, on_tool: OnTool | None = None) -> Answer:
        import anthropic

        history = history if history is not None else Conversation()
        messages: list = history.state.setdefault("messages", [])
        checkpoint = len(messages)
        started = time.perf_counter()
        calls: list[ToolCall] = []
        usage = {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0}
        api_s = 0.0
        note = ""
        messages.append({"role": "user", "content": question})
        try:
            for _ in range(self.max_iterations):
                remaining = self.timeout - (time.perf_counter() - started)
                if remaining <= 0:
                    raise EngineTimeout(f"anthropic engine exceeded {self.timeout:.0f}s")
                t0 = time.perf_counter()
                response = self._create(messages, remaining)
                api_s += time.perf_counter() - t0
                _add_usage(usage, getattr(response, "usage", None))
                messages.append({"role": "assistant", "content": response.content})
                stop = response.stop_reason
                if stop == "end_turn":
                    break
                if stop == "pause_turn":
                    continue
                if stop == "refusal":
                    note = "No puedo responder esa consulta."
                    break
                if stop == "max_tokens":
                    note = "(La respuesta se cortó por longitud.)"
                    break
                if stop != "tool_use":   # any other stop can leave tool calls that must not run
                    raise EngineError(f"unexpected stop_reason {stop!r}")
                results = []
                for block in response.content:
                    if getattr(block, "type", None) != "tool_use":
                        continue
                    t0 = time.perf_counter()
                    arguments = block.input if isinstance(block.input, dict) else {}
                    output = self._call_tool(block.name, arguments)
                    call = ToolCall(block.name, arguments, round(time.perf_counter() - t0, 3), "error" in output)
                    calls.append(call)
                    if on_tool:
                        on_tool(call)
                    results.append({
                        "type": "tool_result", "tool_use_id": block.id,
                        "content": json.dumps(output, ensure_ascii=False, default=str),
                        "is_error": call.error,
                    })
                messages.append({"role": "user", "content": results})   # all results, one message
            else:
                raise EngineError(f"no final answer after {self.max_iterations} model turns")
        except EngineError:
            del messages[checkpoint:]
            raise
        except anthropic.APITimeoutError as exc:
            del messages[checkpoint:]
            raise EngineTimeout(f"Messages API timeout: {exc}") from exc
        except anthropic.AuthenticationError as exc:
            del messages[checkpoint:]
            raise EngineError(f"Messages API rejected the credentials: {exc}") from exc
        except anthropic.RateLimitError as exc:
            del messages[checkpoint:]
            raise EngineError(f"Messages API rate limit after retries: {exc}") from exc
        except anthropic.APIStatusError as exc:
            del messages[checkpoint:]
            raise EngineError(f"Messages API error {exc.status_code}: {exc}") from exc
        except anthropic.APIConnectionError as exc:
            del messages[checkpoint:]
            raise EngineError(f"Messages API unreachable: {exc}") from exc

        text = "\n".join(
            block.text for block in response.content if getattr(block, "type", None) == "text" and block.text
        ).strip()
        text = "\n\n".join(part for part in (text, note) if part)
        history.turns.append((question, text))
        seconds = time.perf_counter() - started
        meta = {
            "model_api_s": round(api_s, 2),
            "tools_s": round(sum(call.seconds or 0 for call in calls), 2),
            "served_by": getattr(response, "model", self.model),
            "stop_reason": response.stop_reason,
            **usage,
        }
        return Answer(text=text, tool_calls=calls, engine=self.name, seconds=seconds, model=self.model, meta=meta)


def _add_usage(total: dict, usage: Any) -> None:
    if usage is None:
        return
    for key, attr in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                      ("cache_read_tokens", "cache_read_input_tokens"),
                      ("cache_write_tokens", "cache_creation_input_tokens")):
        value = getattr(usage, attr, None)
        if isinstance(value, int):
            total[key] += value


# ------------------------------------------------------------------ factory

ENGINES = {"claude-cli": ClaudeCliEngine, "anthropic": AnthropicEngine}


def get_engine(name: str | None = None, model: str | None = None, **kwargs):
    """Engine by name; default RESO_CHAT_ENGINE, else claude-cli. The anthropic engine is
    never picked implicitly: it bills an API account, so it must be asked for."""
    name = name or os.getenv("RESO_CHAT_ENGINE") or "claude-cli"
    try:
        cls = ENGINES[name]
    except KeyError:
        raise EngineError(f"unknown engine {name!r}; available: {', '.join(ENGINES)}") from None
    return cls(model=model, **kwargs)
