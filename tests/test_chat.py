"""Chat layer. No network, no real `claude` CLI, no real Telegram: the CLI is a fake process
that prints stream-json, the Messages API is a stub client, the Bot API is httpx.MockTransport.
All names and numbers are invented."""
import json
import logging
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from pipeline import chat, cli
from pipeline.chat import engines, prompt
from pipeline.chat import telegram as tg
from pipeline.chat.engines import (
    AnthropicEngine, Answer, ClaudeCliEngine, Conversation, EngineError, EngineTimeout, ToolCall,
)

TOKEN = "123456:TEST-TOKEN-never-real"
OWNER = 4242
PREFIX = engines.MCP_TOOL_PREFIX


# ------------------------------------------------------------------ prompt

def test_prompt_loads_file_from_marker_and_falls_back(tmp_path):
    path = tmp_path / "bot-instructions.md"
    path.write_text("# Notes for humans\nnot for the bot\n\n## SYSTEM INSTRUCTIONS\n\nYou answer with care.\n")
    text, source = prompt.load_instructions(path)
    assert text.startswith("You answer with care.") and "not for the bot" not in text
    assert source == str(path)

    text, source = prompt.load_instructions(tmp_path / "missing.md")
    assert source == "builtin" and "describe_schema" in text

    full = prompt.system_prompt("telegram", path)
    assert "You answer with care." in full and "Telegram" in full and "cannot run commands" in full
    assert full == prompt.system_prompt("telegram", path)   # stable: cacheable
    assert len(prompt.EXAMPLE_QUESTIONS) == 6


def test_load_dotenv_sets_missing_only(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("# comment\nRESO_T_A=one\nexport RESO_T_B='two words'\nRESO_T_C=fromfile\nbroken line\n")
    monkeypatch.delenv("RESO_T_A", raising=False)
    monkeypatch.delenv("RESO_T_B", raising=False)
    monkeypatch.setenv("RESO_T_C", "fromenv")
    try:
        assert chat.load_dotenv(env) == ["RESO_T_A", "RESO_T_B"]
        import os
        assert (os.environ["RESO_T_A"], os.environ["RESO_T_B"], os.environ["RESO_T_C"]) == ("one", "two words", "fromenv")
    finally:
        import os
        os.environ.pop("RESO_T_A", None)
        os.environ.pop("RESO_T_B", None)
    assert chat.load_dotenv(tmp_path / "nope") == []


# ------------------------------------------------------------------ claude-cli engine

def test_child_env_drops_session_markers_and_secrets():
    env = engines.child_env({
        "HOME": "/home/x", "PATH": "/bin", "CLAUDECODE": "1", "CLAUDE_PID": "1", "CLAUDE_EFFORT": "high",
        "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_MESSAGING_TOKEN": "t", "CLAUDE_CODE_ENTRYPOINT": "cli",
        "CLAUDE_CONFIG_DIR": "/cfg", "TELEGRAM_BOT_TOKEN": TOKEN, "RESO_TELEGRAM_ALLOWED": "1",
        "RESO_CHAT_MODEL": "opus",
    })
    assert env == {"HOME": "/home/x", "PATH": "/bin", "CLAUDE_CONFIG_DIR": "/cfg", "RESO_CHAT_MODEL": "opus"}


def test_cli_command_is_locked_down(tmp_path, monkeypatch):
    monkeypatch.delenv("RESO_CHAT_MODEL", raising=False)
    monkeypatch.delenv("RESO_CHAT_EFFORT", raising=False)
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd")
    cmd = engine.build_command("11111111-2222-4333-8444-555555555555", resume=False)

    def value(flag):
        return cmd[cmd.index(flag) + 1]

    assert cmd[:2] == ["claude", "-p"]
    assert value("--tools") == ""                         # no built-in tools at all
    assert "--strict-mcp-config" in cmd                   # no other MCP servers
    assert value("--allowedTools") == "mcp__resoluciones"
    assert value("--permission-mode") == "dontAsk" and value("--permission-prompts") == "none"
    assert value("--setting-sources") == ""               # no user/project settings, hooks, plugins
    assert "--disable-slash-commands" in cmd
    assert value("--model") == "opus"
    assert value("--output-format") == "stream-json" and "--verbose" in cmd
    assert value("--session-id") == "11111111-2222-4333-8444-555555555555" and "--resume" not in cmd
    for forbidden in ("--dangerously-skip-permissions", "--allow-dangerously-skip-permissions", "--add-dir",
                      "--append-system-prompt", "--plugin-dir", "--settings"):
        assert forbidden not in cmd

    config = json.loads(value("--mcp-config"))
    assert list(config["mcpServers"]) == ["resoluciones"]
    server = config["mcpServers"]["resoluciones"]
    assert server["args"] == ["-m", "pipeline.cli", "mcp"]
    assert all(v.startswith("/") for v in server["env"].values())   # absolute: the cwd is elsewhere
    assert "TOKEN" not in json.dumps(config).upper()

    prompt_file = value("--system-prompt-file")
    assert open(prompt_file, encoding="utf-8").read() == prompt.system_prompt("terminal")
    assert not list((tmp_path / "cwd").iterdir())         # the working directory stays empty

    resumed = engine.build_command("abc", resume=True)
    assert resumed[resumed.index("--resume") + 1] == "abc" and "--session-id" not in resumed


class FakeStdin:
    def __init__(self):
        self.text = ""
        self.closed = False

    def write(self, text):
        self.text += text

    def close(self):
        self.closed = True


class FakeProc:
    pid = 999_999_999   # never signalled: _kill_group only signals real Popen objects

    def __init__(self, events=(), code=0, stderr_text="", block=False):
        self.stdin = FakeStdin()
        self._events = list(events)
        self._code = code
        self._stderr_text = stderr_text
        self._killed = threading.Event()
        self._block = block
        self.stdout = self._lines()

    def _lines(self):
        for event in self._events:
            yield json.dumps(event) + "\n"
        if self._block:
            self._killed.wait(10)

    def wait(self):
        return self._code

    def poll(self):
        return self._code

    def kill(self):
        self._killed.set()


class FakePopen:
    def __init__(self, *procs):
        self.procs = list(procs)
        self.calls = []

    def __call__(self, cmd, **kwargs):
        proc = self.procs.pop(0)
        self.calls.append(SimpleNamespace(cmd=cmd, kwargs=kwargs, proc=proc))
        if proc._stderr_text:
            kwargs["stderr"].write(proc._stderr_text.encode())
        return proc


def cli_events(text="Hubo 2 resoluciones.", session="sess-1", tools=None, is_error=False):
    tools = [PREFIX + "describe_schema", PREFIX + "sql_query"] if tools is None else tools
    return [
        {"type": "system", "subtype": "init", "session_id": session, "model": "claude-opus-5-6", "tools": tools},
        {"type": "assistant", "message": {"content": [
            {"type": "text", "text": "Consulto."},
            {"type": "tool_use", "id": "tu_1", "name": PREFIX + "sql_query", "input": {"sql": "select 1"}},
        ]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "tu_1", "content": "{}"}]}},
        {"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": "tu_2", "name": PREFIX + "get_resolucion", "input": {"numero_or_id": "9/41"}},
        ]}},
        {"type": "user", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "tu_2", "content": "{}", "is_error": True}]}},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}},
        {"type": "result", "subtype": "error_during_execution" if is_error else "success", "is_error": is_error,
         "result": text, "session_id": session, "duration_ms": 900, "duration_api_ms": 700, "num_turns": 3,
         "total_cost_usd": 0.01, "usage": {"input_tokens": 5, "output_tokens": 7, "cache_read_input_tokens": 100},
         "permission_denials": []},
    ]


def test_cli_engine_parses_stream_and_resumes(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    popen = FakePopen(FakeProc(cli_events()), FakeProc(cli_events("Y la segunda.")))
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=popen)
    history = Conversation()
    seen = []
    question = "--version; cuántas hubo?"
    answer = engine.answer(question, history, on_tool=seen.append)

    assert isinstance(answer, Answer) and answer.text == "Hubo 2 resoluciones."
    assert answer.engine == "claude-cli" and answer.model == "claude-opus-5-6" and answer.seconds >= 0
    assert [(c.name, c.arguments, c.error) for c in answer.tool_calls] == [
        ("sql_query", {"sql": "select 1"}, False), ("get_resolucion", {"numero_or_id": "9/41"}, True)]
    assert all(c.seconds is not None for c in answer.tool_calls) and seen == answer.tool_calls
    assert answer.meta["model_api_s"] == 0.7 and answer.meta["cost_usd"] == 0.01
    assert json.loads(json.dumps(answer.to_dict()))["tool_calls"][0]["name"] == "sql_query"

    first = popen.calls[0]
    assert first.proc.stdin.text == question and first.proc.stdin.closed
    assert question not in first.cmd                       # the question is never an argument
    assert first.kwargs["cwd"] == str(tmp_path / "cwd") and first.kwargs["start_new_session"] is True
    assert "CLAUDECODE" not in first.kwargs["env"] and "TELEGRAM_BOT_TOKEN" not in first.kwargs["env"]
    assert "--session-id" in first.cmd

    assert history.state["session_id"] == "sess-1"
    assert engine.answer("y la otra?", history).text == "Y la segunda."
    second = popen.calls[1].cmd
    assert second[second.index("--resume") + 1] == "sess-1"
    assert [q for q, _ in history.turns] == [question, "y la otra?"]


def test_cli_engine_refuses_unexpected_tools(tmp_path):
    proc = FakeProc(cli_events(tools=[PREFIX + "sql_query", "Bash"]))
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=FakePopen(proc))
    with pytest.raises(EngineError, match="unexpected tools.*Bash"):
        engine.answer("hola")
    assert proc._killed.is_set()


def test_cli_engine_errors(tmp_path):
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=FakePopen(FakeProc(cli_events(is_error=True))))
    with pytest.raises(EngineError, match="reported an error"):
        engine.answer("hola")

    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=FakePopen(FakeProc([], code=1, stderr_text="boom")))
    with pytest.raises(EngineError, match="exited 1 without a result: boom"):
        engine.answer("hola")

    def missing(cmd, **kwargs):
        raise FileNotFoundError("claude")

    with pytest.raises(EngineError, match="claude CLI not found"):
        ClaudeCliEngine(workdir=tmp_path / "cwd", popen=missing).answer("hola")


def test_cli_engine_timeout_kills_the_process(tmp_path):
    proc = FakeProc(cli_events()[:2], block=True)
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=FakePopen(proc), timeout=0.2)
    history = Conversation()
    started = time.perf_counter()
    with pytest.raises(EngineTimeout):
        engine.answer("lenta", history)
    assert time.perf_counter() - started < 5 and proc._killed.is_set()
    assert history.turns == [] and "session_id" not in history.state


def test_cli_engine_starts_over_when_the_session_is_gone(tmp_path):
    gone = FakeProc([], code=1, stderr_text="No conversation found with session ID: old")
    popen = FakePopen(gone, FakeProc(cli_events("De nuevo.", session="sess-2")))
    engine = ClaudeCliEngine(workdir=tmp_path / "cwd", popen=popen)
    history = Conversation(turns=[("primera?", "Primera respuesta.")], state={"session_id": "old"})
    assert engine.answer("y ahora?", history).text == "De nuevo."
    assert "--resume" in popen.calls[0].cmd and "--session-id" in popen.calls[1].cmd
    resent = popen.calls[1].proc.stdin.text
    assert "primera?" in resent and "Primera respuesta." in resent and resent.endswith("y ahora?")
    assert history.state["session_id"] == "sess-2"


# ------------------------------------------------------------------ anthropic engine (stub client)

def block(type_, **fields):
    return SimpleNamespace(type=type_, **fields)


def message(stop_reason, *content):
    usage = SimpleNamespace(input_tokens=10, output_tokens=5, cache_read_input_tokens=100,
                            cache_creation_input_tokens=0)
    return SimpleNamespace(stop_reason=stop_reason, content=list(content), usage=usage, model="claude-opus-5-6")


class StubClient:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self._create))

    def _create(self, **kwargs):
        # snapshot: the engine keeps appending to the same list
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def fake_tool(name, arguments):
    if name == "sql_query":
        return {"rows": [[2]], "elapsed_ms": 1.0}
    return {"error": {"type": "unknown_tool", "message": name}, "elapsed_ms": 0.1}


def test_anthropic_engine_tool_loop_caching_and_history(monkeypatch):
    monkeypatch.delenv("RESO_CHAT_MODEL", raising=False)
    monkeypatch.delenv("RESO_CHAT_EFFORT", raising=False)
    client = StubClient(
        message("tool_use", block("thinking", thinking=""), block("text", text="Miro."),
                block("tool_use", id="tu_1", name="sql_query", input={"sql": "select count(*)"}),
                block("tool_use", id="tu_2", name="nope", input={})),
        message("end_turn", block("text", text="Hubo 2.")),
        message("end_turn", block("text", text="En 2041.")),
    )
    engine = AnthropicEngine(client=client, call_tool=fake_tool, channel="telegram")
    history = Conversation()
    seen = []
    answer = engine.answer("cuántas?", history, on_tool=seen.append)

    assert answer.text == "Hubo 2." and answer.engine == "anthropic" and answer.model == "claude-opus-5-6"
    assert [(c.name, c.error) for c in answer.tool_calls] == [("sql_query", False), ("nope", True)]
    assert seen == answer.tool_calls
    assert answer.meta["input_tokens"] == 20 and answer.meta["cache_read_tokens"] == 200

    first, second = client.requests
    assert first["model"] == "claude-opus-5-6" and first["max_tokens"] == 16000
    assert first["output_config"] == {"effort": "medium"}
    assert first["fallbacks"] == "default" and first["betas"] == ["server-side-fallback-2026-07-01"]
    assert "thinking" not in first and "temperature" not in first and "tool_choice" not in first
    # caching: one breakpoint after tools + system (stable bytes), automatic one on the tail
    assert first["system"] == [{"type": "text", "text": prompt.system_prompt("telegram"),
                                "cache_control": {"type": "ephemeral", "ttl": "1h"}}]
    assert first["cache_control"] == {"type": "ephemeral"}
    assert [t["name"] for t in first["tools"]] == [t.name for t in engines_tools()]
    assert first["tools"] == second["tools"] and first["system"] == second["system"]
    assert first["messages"] == [{"role": "user", "content": "cuántas?"}]
    # the assistant turn is replayed unchanged, and both results travel in ONE user message
    assert second["messages"][1]["content"] is client_first_content(client)
    results = second["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == ["tu_1", "tu_2"]
    assert [r["is_error"] for r in results] == [False, True]
    assert json.loads(results[0]["content"])["rows"] == [[2]]

    assert engine.answer("en qué año?", history).text == "En 2041."
    third = client.requests[2]["messages"]
    assert third[:3] == second["messages"][:3]            # append-only history
    assert third[-1] == {"role": "user", "content": "en qué año?"} and len(third) == 5
    assert [q for q, _ in history.turns] == ["cuántas?", "en qué año?"]


def client_first_content(client):
    return client.requests[1]["messages"][1]["content"]


def engines_tools():
    from pipeline.tools import TOOLS
    return TOOLS


def test_anthropic_engine_stops_and_errors_roll_history_back(monkeypatch):
    import anthropic

    monkeypatch.setenv("RESO_CHAT_MODEL", "sonnet")
    request = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    rate = anthropic.RateLimitError("slow down", response=httpx.Response(429, request=request), body=None)
    client = StubClient(
        message("refusal"),
        message("weird_new_stop", block("tool_use", id="x", name="sql_query", input={})),
        rate,
        message("tool_use", block("tool_use", id="a", name="sql_query", input={})),
        message("tool_use", block("tool_use", id="b", name="sql_query", input={})),
    )
    ran = []
    engine = AnthropicEngine(client=client, call_tool=lambda n, a: ran.append(n) or {"ok": 1}, max_iterations=2)
    assert engine.model == "claude-sonnet-5-6"            # CLI-style alias mapped to a real id
    history = Conversation()

    assert engine.answer("uno", history).text == "No puedo responder esa consulta."
    kept = len(history.state["messages"])
    with pytest.raises(EngineError, match="unexpected stop_reason"):
        engine.answer("dos", history)
    assert ran == []                                      # its tool call was not executed
    with pytest.raises(EngineError, match="rate limit"):
        engine.answer("tres", history)
    with pytest.raises(EngineError, match="no final answer after 2"):
        engine.answer("cuatro", history)
    assert len(history.state["messages"]) == kept and len(history.turns) == 1

    with pytest.raises(EngineTimeout):
        AnthropicEngine(client=StubClient(), call_tool=fake_tool, timeout=0).answer("x")


def test_get_engine(monkeypatch, tmp_path):
    monkeypatch.delenv("RESO_CHAT_ENGINE", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    assert isinstance(engines.get_engine(workdir=tmp_path), ClaudeCliEngine)   # never implicit API billing
    monkeypatch.setenv("RESO_CHAT_ENGINE", "anthropic")
    assert isinstance(engines.get_engine(client=StubClient()), AnthropicEngine)
    with pytest.raises(EngineError, match="unknown engine"):
        engines.get_engine("gpt")


# ------------------------------------------------------------------ reso ask

class FakeEngine:
    name = "fake"
    model = "fake-1"

    def __init__(self, reply="Respuesta.", error=None, delay=0.0, release=None):
        self.reply, self.error, self.delay, self.release = reply, error, delay, release
        self.questions = []
        self.histories = []
        self._lock = threading.Lock()

    def answer(self, question, history=None, on_tool=None):
        with self._lock:                 # the bot calls this from several threads
            self.questions.append(question)
            self.histories.append(history)
        if self.release is not None:
            self.release.wait(5)
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        call = ToolCall("sql_query", {"sql": "select 1"}, 0.01)
        if on_tool:
            on_tool(call)
        if history is not None:
            history.turns.append((question, self.reply))
        reply = self.reply(question) if callable(self.reply) else self.reply
        return Answer(reply, [call], self.name, 0.5, self.model, {"model_api_s": 0.4, "tools_s": 0.01})


def test_reso_ask_one_shot_json_and_repl(monkeypatch, capsys):
    fake = FakeEngine()
    monkeypatch.setattr(engines, "get_engine", lambda name=None, model=None, **kw: fake)

    assert cli.main(["ask", "--show-tools", "cuántas", "hubo?"]) == 0
    out = capsys.readouterr()
    assert out.out.strip() == "Respuesta." and fake.questions == ["cuántas hubo?"]
    assert "[tool 0.01s] sql_query" in out.err and "1 tool call(s)" in out.err

    assert cli.main(["ask", "--json", "otra"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["text"] == "Respuesta." and data["tool_calls"][0]["arguments"] == {"sql": "select 1"}

    lines = iter(["primera", "", "/reset", "segunda", "/quit"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(lines))
    assert cli.main(["ask"]) == 0
    assert fake.questions[-2:] == ["primera", "segunda"]
    assert fake.histories[-1] is fake.histories[-2] and len(fake.histories[-1].turns) == 1   # reset in between

    fake.error = EngineError("se rompió")
    assert cli.main(["ask", "x"]) == 1
    assert "se rompió" in capsys.readouterr().err


# ------------------------------------------------------------------ telegram

class FakeTelegram:
    """Bot API behind httpx.MockTransport: scripted getUpdates in, every call recorded."""

    def __init__(self, updates=(), webhook_url="", reject_html=False):
        self.batches = [list(updates)]
        self.calls = []
        self.webhook_url = webhook_url
        self.reject_html = reject_html
        self.client = httpx.Client(transport=httpx.MockTransport(self._handle))

    def _handle(self, request):
        assert request.url.host == "api.telegram.org" and request.url.path.startswith(f"/bot{TOKEN}/")
        method = request.url.path.rsplit("/", 1)[1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getUpdates":
            result = self.batches.pop(0) if self.batches else []
        elif method == "getMe":
            result = {"id": 1, "username": "reso_test_bot"}
        elif method == "getWebhookInfo":
            result = {"url": self.webhook_url}
        elif method == "sendMessage" and self.reject_html and body.get("parse_mode") == "HTML":
            return httpx.Response(400, json={"ok": False, "error_code": 400, "description": "can't parse entities"})
        else:
            result = True
        return httpx.Response(200, json={"ok": True, "result": result})

    def sent(self, chat_id=None):
        return [b for m, b in self.calls if m == "sendMessage" and chat_id in (None, b["chat_id"])]

    def methods(self):
        return [m for m, _ in self.calls]


def update(n, text, user=OWNER, chat=None):
    return {"update_id": n, "message": {"message_id": n, "text": text, "from": {"id": user},
                                        "chat": {"id": user if chat is None else chat}}}


def make_bot(api, engine=None, **kwargs):
    kwargs.setdefault("stats", lambda: "**Resoluciones en la base:** 36")
    bot = tg.TelegramBot(TOKEN, {OWNER}, engine or FakeEngine(), client=api.client, **kwargs)
    bot.typing_every = 0.02
    return bot


def drain(bot, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        with bot._lock:
            if bot._active == 0:
                return
        time.sleep(0.01)
    raise AssertionError("bot still busy")


def test_telegram_refuses_to_start_open_or_on_a_webhook_token():
    assert tg.parse_allowed(" 42, -1001 ;7,") == {42, -1001, 7}
    with pytest.raises(tg.TelegramError, match="not a numeric id"):
        tg.parse_allowed("@someone")
    with pytest.raises(tg.TelegramError, match="RESO_TELEGRAM_ALLOWED is empty"):
        tg.TelegramBot(TOKEN, set(), FakeEngine())
    with pytest.raises(tg.TelegramError, match="TELEGRAM_BOT_TOKEN"):
        tg.TelegramBot("", {1}, FakeEngine())

    api = FakeTelegram(webhook_url="https://other-service.example/hook")
    bot = make_bot(api)
    with pytest.raises(tg.TelegramError, match="has a webhook configured"):
        bot.run_forever()
    assert api.methods() == ["getMe", "getWebhookInfo"]    # never deleteWebhook, never getUpdates
    assert TOKEN not in repr(bot)


def test_telegram_question_roundtrip_and_allow_list(caplog):
    caplog.set_level(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.INFO)      # as a host app might; the bot must undo it
    api = FakeTelegram([update(10, "cuántas hubo?"), update(11, "soy un extraño", user=666),
                        {"update_id": 12, "edited_message": {"text": "x"}}])
    engine = FakeEngine("Hubo **2**: [201/41](http://example.invalid/1?Open&x=1) <b>no</b> & listo")
    bot = make_bot(api, engine)
    assert bot.poll_once(timeout=0) == 3
    drain(bot)

    assert engine.questions == ["cuántas hubo?"]           # the stranger never reached the engine
    assert bot.offset == 13
    sent = api.sent()
    assert len(sent) == 1 and sent[0]["chat_id"] == OWNER and sent[0]["parse_mode"] == "HTML"
    assert sent[0]["text"] == ('Hubo <b>2</b>: <a href="http://example.invalid/1?Open&amp;x=1">201/41</a> '
                               "&lt;b&gt;no&lt;/b&gt; &amp; listo")
    assert sent[0]["link_preview_options"] == {"is_disabled": True}
    assert ("sendChatAction", {"chat_id": OWNER, "action": "typing"}) in api.calls
    assert api.sent(666) == []
    assert "ignored message from user id 666 in chat id 666" in caplog.text
    assert TOKEN not in caplog.text
    get_updates = [b for m, b in api.calls if m == "getUpdates"][0]
    assert get_updates["allowed_updates"] == ["message"]
    assert "deleteWebhook" not in api.methods() and "setWebhook" not in api.methods()

    # a group on the allow-list: anyone in it may ask; same chat keeps one conversation
    bot.allowed.add(-500)
    api.batches.append([update(20, "desde el grupo", user=777, chat=-500), update(21, "sigo", user=OWNER)])
    bot.poll_once(timeout=0)
    drain(bot)
    assert "desde el grupo" in engine.questions and api.sent(-500)
    by_question = dict(zip(engine.questions, engine.histories))   # the two chats run concurrently
    assert by_question["sigo"] is by_question["cuántas hubo?"]    # OWNER's private chat: same Conversation
    assert by_question["desde el grupo"] is not by_question["sigo"]


def test_telegram_commands_do_not_use_the_engine():
    api = FakeTelegram([update(1, "/start"), update(2, "/help@reso_test_bot"), update(3, "/stats"),
                        update(4, "/reset"), {"update_id": 5, "message": {"chat": {"id": OWNER},
                                                                          "from": {"id": OWNER}, "photo": []}}])
    engine = FakeEngine()
    bot = make_bot(api, engine)
    bot.poll_once(timeout=0)
    texts = [m["text"] for m in api.sent()]
    assert engine.questions == [] and len(texts) == 5
    assert texts[0] == texts[1] and texts[0].count("• ") == 6 and "/reset" in texts[0]
    assert texts[2] == "<b>Resoluciones en la base:</b> 36"
    assert texts[3] == tg.MSG_RESET and texts[4] == tg.MSG_TEXT_ONLY

    api.batches.append([update(6, "/comando_raro que es una pregunta")])   # unknown command: a question
    bot.poll_once(timeout=0)
    drain(bot)
    assert engine.questions == ["/comando_raro que es una pregunta"]


def test_telegram_digest_and_watch_commands_do_not_use_the_engine():
    asked = {"digest": [], "watch": []}

    def digest(days):
        asked["digest"].append(days)
        return f"**Novedades** de {days} días: [201/41](http://example.invalid/1)"

    def watch(arguments):
        asked["watch"].append(arguments)
        if arguments[:1] == ["boom"]:
            raise RuntimeError("database is locked")
        return "Listo: #1 [rut] RUT 219999990019"

    api = FakeTelegram([update(1, "/digest"), update(2, "/digest 30"), update(3, "/digest@reso_test_bot 9999"),
                        update(4, "/digest mañana"), update(5, "/watch add rut 219999990019"),
                        update(6, "/watch"), update(7, "/watch boom"), update(8, "/digest 3", user=666)])
    engine = FakeEngine()
    bot = make_bot(api, engine, digest=digest, watch=watch)
    bot.poll_once(timeout=0)
    texts = [m["text"] for m in api.sent()]
    assert engine.questions == [] and len(texts) == 7                     # the stranger got nothing
    assert asked["digest"] == [tg.DIGEST_DEFAULT_DAYS, 30, tg.DIGEST_MAX_DAYS]
    assert texts[0] == '<b>Novedades</b> de 7 días: <a href="http://example.invalid/1">201/41</a>'
    assert texts[3].startswith("Uso: /digest [días]")
    assert asked["watch"] == [["add", "rut", "219999990019"], [], ["boom"]]
    assert texts[4] == "Listo: #1 [rut] RUT 219999990019" and texts[6] == tg.MSG_WATCH_FAILED

    def broken(days):
        raise RuntimeError("no such table")

    api = FakeTelegram([update(1, "/digest")])
    bot = make_bot(api, engine, digest=broken)
    bot.poll_once(timeout=0)
    assert [m["text"] for m in api.sent()] == [tg.MSG_DIGEST_FAILED]


def test_send_text_reaches_every_chat_in_chunks_and_never_polls():
    api = FakeTelegram()
    text = "\n\n".join(f"**Bloque {i}** " + "palabra " * 120 for i in range(8))     # about 8000 characters
    assert tg.send_text(TOKEN, {OWNER, -500}, text, client=api.client) == 2
    assert set(api.methods()) == {"sendMessage"}                           # no getUpdates: a polling bot is not disturbed
    assert {m["chat_id"] for m in api.sent()} == {OWNER, -500} and len(api.sent(OWNER)) >= 3
    assert all(len(m["text"]) <= tg.TELEGRAM_LIMIT and m["parse_mode"] == "HTML" for m in api.sent())
    with pytest.raises(tg.TelegramError, match="RESO_TELEGRAM_ALLOWED is empty"):
        tg.send_text(TOKEN, set(), "x", client=api.client)

    def refuse(request):
        return httpx.Response(403, json={"ok": False, "error_code": 403, "description": "bot was blocked by the user"})

    with pytest.raises(tg.TelegramError) as caught:
        tg.send_text(TOKEN, {OWNER}, "x", client=httpx.Client(transport=httpx.MockTransport(refuse)))
    assert "403" in str(caught.value) and TOKEN not in str(caught.value)


def test_telegram_reset_starts_a_new_conversation():
    api = FakeTelegram([update(1, "uno")])
    engine = FakeEngine()
    bot = make_bot(api, engine)
    bot.poll_once(timeout=0)
    drain(bot)
    api.batches.append([update(2, "/reset"), update(3, "dos")])
    bot.poll_once(timeout=0)
    drain(bot)
    assert engine.histories[0] is not engine.histories[1] and engine.histories[1].turns == [("dos", "Respuesta.")]


def test_split_message_and_long_answers():
    assert tg.split_message("corto") == ["corto"] and tg.split_message("  ") == []
    paragraphs = "\n\n".join(f"Párrafo {i}: " + "palabra " * 60 for i in range(40))
    chunks = tg.split_message(paragraphs)
    assert len(chunks) > 1 and all(len(c) <= tg.CHUNK_CHARS for c in chunks)
    assert all(c.startswith("Párrafo") for c in chunks)                    # cut on paragraph boundaries
    assert "".join(chunks).replace("\n", "").replace(" ", "") == paragraphs.replace("\n", "").replace(" ", "")
    assert [len(c) for c in tg.split_message("x" * 9000, limit=4000)] == [4000, 4000, 1000]

    api = FakeTelegram([update(1, "todo")])
    link = "[1/41](http://example.invalid/1?OpenDocument)"
    long_reply = "\n".join(f"- {link} <{i}> & resolución número {i} " + "y" * 60 for i in range(120))
    bot = make_bot(api, FakeEngine(long_reply))
    bot.poll_once(timeout=0)
    drain(bot)
    sent = api.sent()
    assert len(sent) >= 3 and all(len(m["text"]) <= tg.TELEGRAM_LIMIT for m in sent)
    joined = "\n".join(m["text"] for m in sent)
    assert joined.count('<a href="http://example.invalid/1?OpenDocument">1/41</a>') == 120
    assert "&lt;119&gt; &amp; resolución" in joined
    for m in sent:                                                         # no tag is cut in half
        assert m["text"].count("<a ") == m["text"].count("</a>")


def test_to_html_escapes_everything_it_did_not_create():
    text = ("## Título **fuerte**\n* punto `a<b>` y <script>alert(1)</script>\n"
            "```sql\nselect 1 < 2\n```\n[x](https://e.invalid/a\"b) [no](javascript:alert(1)) **negrita**")
    out = tg.to_html(text)
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "<b>Título fuerte</b>" in out and "• punto <code>a&lt;b&gt;</code>" in out
    assert "select 1 &lt; 2" in out and "```" not in out
    assert '<a href="https://e.invalid/a%22b">x</a>' in out
    assert "[no](javascript:alert(1))" in out and "<b>negrita</b>" in out


def test_telegram_falls_back_to_plain_text_when_html_is_rejected():
    api = FakeTelegram([update(1, "hola")], reject_html=True)
    bot = make_bot(api, FakeEngine("Con **negrita** y <algo>"))
    bot.poll_once(timeout=0)
    drain(bot)
    first, second = api.sent()
    assert first["parse_mode"] == "HTML" and "parse_mode" not in second
    assert second["text"] == "Con **negrita** y <algo>"


def test_telegram_engine_errors_are_short_for_the_user_and_detailed_in_the_log(caplog):
    caplog.set_level(logging.INFO)
    api = FakeTelegram([update(1, "rompe")])
    bot = make_bot(api, FakeEngine(error=EngineError("claude -p exited 1: stack trace with /home/secret/path")))
    bot.poll_once(timeout=0)
    drain(bot)
    assert [m["text"] for m in api.sent()] == [EngineError.user_message]
    assert "/home/secret/path" in caplog.text and "/home/secret/path" not in api.sent()[0]["text"]

    api.batches.append([update(2, "lenta")])
    bot.engine = FakeEngine(error=EngineTimeout("claude -p exceeded 240s"))
    bot.poll_once(timeout=0)
    drain(bot)
    assert api.sent()[-1]["text"] == EngineTimeout.user_message

    api.batches.append([update(3, "bug")])
    bot.engine = FakeEngine(error=RuntimeError("unexpected"))
    bot.poll_once(timeout=0)
    drain(bot)
    assert api.sent()[-1]["text"] == EngineError.user_message
    api.batches.append([update(4, "sigue vivo?")])
    bot.engine = FakeEngine("Sí.")
    bot.poll_once(timeout=0)
    drain(bot)
    assert api.sent()[-1]["text"] == "Sí."


def test_telegram_hard_timeout_when_the_engine_hangs():
    release = threading.Event()
    api = FakeTelegram([update(1, "cuelga")])
    engine = FakeEngine("tarde", release=release)
    bot = make_bot(api, engine, question_timeout=0.15)
    try:
        bot.poll_once(timeout=0)
        drain(bot)
        assert [m["text"] for m in api.sent()] == [EngineTimeout.user_message]
        assert api.methods().count("sendChatAction") >= 2            # kept "typing" while waiting
        hung_conversation = engine.histories[0]
        assert bot._chats[OWNER].conversation is not hung_conversation   # dropped
        assert bot._chats[OWNER].busy is False
    finally:
        release.set()
    time.sleep(0.05)
    assert len(api.sent()) == 1                                      # the late answer is not delivered


def test_telegram_one_question_at_a_time_per_chat_and_bounded_pool():
    release = threading.Event()
    api = FakeTelegram([update(1, "primera"), update(2, "segunda"), update(3, "otro chat", user=OWNER, chat=-7)])
    engine = FakeEngine(release=release)
    bot = make_bot(api, engine, workers=1)
    bot.allowed.add(-7)
    try:
        bot.poll_once(timeout=0)
        assert [m["text"] for m in api.sent(OWNER)] == [tg.MSG_BUSY]       # 2nd refused while 1st runs
        api.batches.append([update(4, "tercer chat", chat=-8), update(5, "/reset")])
        bot.allowed.add(-8)
        bot.poll_once(timeout=0)
        assert [m["text"] for m in api.sent(-8)] == [tg.MSG_FULL]          # 1 running + 1 queued = full
        assert api.sent(OWNER)[-1]["text"] == tg.MSG_BUSY                  # no reset mid-question
    finally:
        release.set()
    drain(bot)
    assert sorted(engine.questions) == ["otro chat", "primera"]
    assert api.sent(OWNER)[-1]["text"] == "Respuesta." and api.sent(-7)[-1]["text"] == "Respuesta."


def test_telegram_rate_limit_per_chat():
    now = [1000.0]
    api = FakeTelegram()
    engine = FakeEngine()
    bot = make_bot(api, engine, rate_limit=(2, 60.0), clock=lambda: now[0])
    for n in (1, 2, 3):
        bot.handle_update(update(n, f"p{n}"))
        drain(bot)
    assert engine.questions == ["p1", "p2"] and api.sent()[-1]["text"] == tg.MSG_RATE
    bot.handle_update(update(4, "otro", chat=-9, user=OWNER))             # limit is per chat
    drain(bot)
    now[0] += 61
    bot.handle_update(update(5, "p5"))
    drain(bot)
    assert engine.questions == ["p1", "p2", "otro", "p5"]


def test_telegram_transport_errors_never_carry_the_token():
    def boom(request):
        raise httpx.ConnectError(f"failed {request.url}", request=request)

    bot = tg.TelegramBot(TOKEN, {OWNER}, FakeEngine(), client=httpx.Client(transport=httpx.MockTransport(boom)))
    with pytest.raises(tg.TelegramError) as info:
        bot.api("getMe")
    assert TOKEN not in str(info.value) and info.value.__cause__ is None and "ConnectError" in str(info.value)

    def conflict(request):
        return httpx.Response(409, json={"ok": False, "error_code": 409, "description": "Conflict: webhook is active"})

    bot = tg.TelegramBot(TOKEN, {OWNER}, FakeEngine(), client=httpx.Client(transport=httpx.MockTransport(conflict)))
    with pytest.raises(tg.TelegramError, match="409 Conflict") as info:
        bot.poll_once(timeout=0)
    assert info.value.code == 409


def test_default_stats_reads_the_tools_only(monkeypatch):
    from pipeline.tools import core

    monkeypatch.setattr(core, "call_tool", lambda name, arguments=None: {
        "resoluciones": {"count": 36, "fecha_min": "2041-01-15", "fecha_max": "2043-02-01"},
        "by_year": [{"value": "2041", "count": 33}], "semantic_index": {"resoluciones_embedded": 30},
        "entity_tipos": [{"value": "persona", "count": 5}],
        "departamentos": [{"value": "DESARROLLO URBANO", "count": 3}],
    })
    text = tg.default_stats()
    assert "36" in text and "2041-01-15 a 2043-02-01" in text and "- DESARROLLO URBANO: 3" in text
    monkeypatch.setattr(core, "call_tool", lambda name, arguments=None: {"error": {"type": "no_database"}})
    with pytest.raises(tg.TelegramError):
        tg.default_stats()


def test_reso_telegram_refuses_without_allow_list(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)                            # no .env here
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("RESO_TELEGRAM_ALLOWED", raising=False)
    monkeypatch.setattr(engines, "get_engine", lambda name=None, model=None, **kw: FakeEngine())
    assert cli.main(["telegram"]) == 2
    err = capsys.readouterr().err
    assert "RESO_TELEGRAM_ALLOWED is empty" in err and TOKEN not in err


# ------------------------------------------------------------------ reso mcp --http

def test_mcp_http_bind_parsing_and_host_check():
    pytest.importorskip("mcp")
    from starlette.testclient import TestClient

    from pipeline.tools import mcp_server

    assert mcp_server.parse_bind("8765") == ("127.0.0.1", 8765)
    assert mcp_server.parse_bind("100.64.0.5:9000") == ("100.64.0.5", 9000)
    assert mcp_server.parse_bind("[::1]:9000") == ("::1", 9000)

    with pytest.raises(ValueError):          # a name for outsiders, and no token
        mcp_server.http_app("127.0.0.1", ["mi-maquina.tailnet.example"])
    app = mcp_server.http_app("127.0.0.1", ["mi-maquina.tailnet.example"], token="t" * 32)
    headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
               "Authorization": "Bearer " + "t" * 32}
    listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    with TestClient(app, base_url="http://127.0.0.1:8765", client=("127.0.0.1", 50000)) as client:
        ok = client.post("/mcp", json=listing, headers=headers)
        assert ok.status_code == 200
        names = [tool["name"] for tool in ok.json()["result"]["tools"]]
        assert names == [tool.name for tool in engines_tools()]
        assert client.post("/mcp", json=listing, headers={**headers, "Host": "evil.example.com"}).status_code == 421
        assert client.post("/mcp", json=listing,
                           headers={**headers, "Host": "mi-maquina.tailnet.example:8765"}).status_code == 200
