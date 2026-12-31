"""Telegram bot over a chat engine: long polling with plain httpx against the Bot API.

Operational rules (also in docs/chatbot.md):

- Use a NEW, dedicated bot token. Long polling (getUpdates) cannot coexist with a webhook:
  pointing this at the token of a bot that runs on a webhook would mean taking that bot's
  updates away from it. This module never calls deleteWebhook or setWebhook, and refuses to
  start if the token has a webhook configured.
- The token is never logged. httpx request logging (which prints URLs, and the token is in
  the URL) is silenced, and transport errors are logged by type only.
- Only ids in the allow-list get answers. Anyone else is ignored without a reply and their
  id is logged, so the owner can read their own id from the log on first contact.
"""
from __future__ import annotations

import collections
import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from pipeline.chat import prompt as prompt_mod
from pipeline.chat.engines import Conversation, EngineError, EngineTimeout

log = logging.getLogger("reso.telegram")

API_BASE = "https://api.telegram.org"
TELEGRAM_LIMIT = 4096
CHUNK_CHARS = 3500          # raw text per message; HTML markup and entities stay under 4096
POLL_TIMEOUT = 50           # long-poll seconds
TYPING_EVERY = 4.0          # the "typing" status lasts about 5 s

STARTUP_WARNING = (
    "LONG POLLING: this process calls getUpdates, which cannot coexist with a webhook. "
    "Use a NEW dedicated bot token from BotFather, never the token of a bot that already "
    "runs on a webhook. This program never calls deleteWebhook/setWebhook and never prints the token."
)

MSG_BUSY = "Todavía estoy trabajando en tu pregunta anterior. Esperá a que termine."
MSG_RATE = "Demasiadas preguntas seguidas. Esperá unos minutos y probá de nuevo."
MSG_FULL = "Estoy ocupado con otras consultas. Probá de nuevo en un minuto."
MSG_EMPTY = "No obtuve una respuesta. Probá reformular la pregunta."
MSG_RESET = "Listo, conversación nueva."
MSG_TEXT_ONLY = "Solo entiendo mensajes de texto."
MSG_DIGEST_FAILED = "No pude armar el resumen en este momento."
MSG_WATCH_FAILED = "No pude leer o cambiar los seguimientos en este momento."
DIGEST_DEFAULT_DAYS = 7
DIGEST_MAX_DAYS = 92
WATCH_USAGE = (
    "Seguimientos (lo que informa /digest):\n"
    "- /watch list\n"
    "- /watch add TIPO VALOR\n"
    "- /watch remove ID\n"
    "Tipos: entity (id o nombre de empresa u organismo), rut, padron, expediente, matricula "
    "(solo multas de tránsito, nunca un nombre), tema, tipo_acto, text (palabras o expresión de "
    "búsqueda), semantic (una frase). No se siguen cédulas ni personas particulares."
)


class TelegramError(Exception):
    pass


def parse_allowed(value: str | None) -> set[int]:
    """'123, -100456' -> {123, -100456}. Anything that is not an integer is an error."""
    out: set[int] = set()
    for part in (value or "").replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            out.add(int(part))
        except ValueError:
            raise TelegramError(f"RESO_TELEGRAM_ALLOWED: {part!r} is not a numeric id") from None
    return out


# ------------------------------------------------------------------ formatting

def split_message(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """Cut on paragraph, then line, then word boundaries so every piece is <= limit."""
    text = text.strip()
    chunks: list[str] = []
    while len(text) > limit:
        window = text[:limit]
        cut = -1
        for separator in ("\n\n", "\n", " "):
            cut = window.rfind(separator)
            if cut >= limit // 3:
                break
            cut = -1
        if cut == -1:
            cut = limit
        chunks.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        chunks.append(text)
    return chunks


_MD_LINK = re.compile(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)")
_CODE = re.compile(r"`([^`\n]+)`")
_BOLD = re.compile(r"\*\*([^*\n]+)\*\*")
_HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.M)
_BULLET = re.compile(r"^(\s*)[-*]\s+", re.M)
_FENCE = re.compile(r"^```.*$\n?", re.M)


def to_html(text: str) -> str:
    """The model's light Markdown as Telegram HTML. Everything is escaped first, so no text
    from a resolution or from the model can open a tag; only the tags added here exist."""
    text = _FENCE.sub("", text)
    text = html.escape(text, quote=False)
    stash: list[str] = []

    def keep(fragment: str) -> str:
        stash.append(fragment)
        return f"\x00{len(stash) - 1}\x00"

    text = _CODE.sub(lambda m: keep(f"<code>{m.group(1)}</code>"), text)
    text = _MD_LINK.sub(
        lambda m: keep('<a href="{}">{}</a>'.format(m.group(2).replace('"', "%22"), m.group(1))), text
    )
    text = _HEADING.sub(lambda m: f"<b>{m.group(1).replace('**', '')}</b>", text)
    text = _BOLD.sub(r"<b>\1</b>", text)
    text = _BULLET.sub(r"\1• ", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: stash[int(m.group(1))], text)


# ------------------------------------------------------------------ bot

class _Chat:
    def __init__(self):
        self.conversation = Conversation()
        self.busy = False
        self.asked: collections.deque[float] = collections.deque()
        self.last_used = 0.0


class TelegramBot:
    def __init__(self, token: str, allowed: set[int], engine, *, client: httpx.Client | None = None,
                 stats=None, digest=None, watch=None, workers: int = 3, rate_limit: tuple[int, float] = (10, 600.0),
                 question_timeout: float = 300.0, idle_reset: float = 6 * 3600.0, clock=time.monotonic):
        if not token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is not set")
        if not allowed:
            raise TelegramError(
                "RESO_TELEGRAM_ALLOWED is empty: refusing to start a bot that would answer anyone. "
                "Set it to your numeric Telegram user id (comma-separated for several)."
            )
        self._token = token
        silence_http_logging()   # before the first request: httpx logs URLs, the URL has the token
        self.allowed = set(allowed)
        self.engine = engine
        self.client = client or httpx.Client(timeout=httpx.Timeout(POLL_TIMEOUT + 15, connect=15))
        self.stats = stats or default_stats
        self.digest = digest or default_digest      # (days) -> text, no LLM
        self.watch = watch or default_watch         # (arguments) -> text, no LLM
        self.workers = workers
        self.rate_limit = rate_limit
        self.question_timeout = question_timeout
        self.idle_reset = idle_reset
        self.clock = clock
        self.typing_every = TYPING_EVERY
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="reso-tg")
        self._active = 0
        self._chats: dict[int, _Chat] = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self.offset: int | None = None

    def __repr__(self) -> str:   # the token must not leak through a repr in a traceback
        return f"<TelegramBot allowed={sorted(self.allowed)} workers={self.workers}>"

    # -- Bot API -----------------------------------------------------------

    def api(self, method: str, http_timeout: float | None = None, **params):
        url = f"{API_BASE}/bot{self._token}/{method}"
        try:
            response = self.client.post(url, json=params, **({"timeout": http_timeout} if http_timeout else {}))
        except httpx.HTTPError as exc:
            # str(exc) may contain the URL, and the URL contains the token.
            raise TelegramError(f"{method}: transport error {type(exc).__name__}") from None
        try:
            data = response.json()
        except ValueError:
            raise TelegramError(f"{method}: HTTP {response.status_code}, not JSON") from None
        if not data.get("ok"):
            error = TelegramError(f"{method}: {data.get('error_code')} {data.get('description')}")
            error.code = data.get("error_code")
            error.retry_after = (data.get("parameters") or {}).get("retry_after")
            raise error
        return data.get("result")

    def send(self, chat_id: int, text: str) -> None:
        """Send text of any length: split, format as HTML, fall back to plain text if
        Telegram rejects the markup."""
        for chunk in split_message(text) or [MSG_EMPTY]:
            try:
                self.api("sendMessage", chat_id=chat_id, text=to_html(chunk)[:TELEGRAM_LIMIT],
                         parse_mode="HTML", link_preview_options={"is_disabled": True})
            except TelegramError as exc:
                if getattr(exc, "code", None) != 400:
                    raise
                log.warning("HTML rejected (%s); resending as plain text", exc)
                self.api("sendMessage", chat_id=chat_id, text=chunk[:TELEGRAM_LIMIT],
                         link_preview_options={"is_disabled": True})

    def _send_safe(self, chat_id: int, text: str) -> None:
        try:
            self.send(chat_id, text)
        except TelegramError as exc:
            log.error("could not send to chat %s: %s", chat_id, exc)

    # -- lifecycle ---------------------------------------------------------

    def check_token(self) -> dict:
        """getMe + getWebhookInfo. Refuses a token that has a webhook: it belongs to another bot."""
        me = self.api("getMe", http_timeout=20)
        info = self.api("getWebhookInfo", http_timeout=20)
        if info.get("url"):
            raise TelegramError(
                f"the token of @{me.get('username')} has a webhook configured: it is in use by another "
                "service. Refusing to poll it. Create a new bot in BotFather for this program."
            )
        return me

    def run_forever(self) -> None:
        log.warning(STARTUP_WARNING)
        me = self.check_token()
        log.info("bot @%s (id %s) polling; engine %s; allowed ids: %s",
                 me.get("username"), me.get("id"), getattr(self.engine, "name", "?"), sorted(self.allowed))
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self.poll_once()
                backoff = 1.0
            except TelegramError as exc:
                if getattr(exc, "code", None) in (401, 404, 409):
                    # 401/404: bad token. 409: a webhook or another poller owns this token.
                    raise
                wait = getattr(exc, "retry_after", None) or backoff
                log.error("polling failed (%s); retrying in %.0fs", exc, wait)
                self._stop.wait(wait)
                backoff = min(backoff * 2, 60.0)

    def stop(self) -> None:
        self._stop.set()
        self.pool.shutdown(wait=False, cancel_futures=True)

    def poll_once(self, timeout: int = POLL_TIMEOUT) -> int:
        params = {"timeout": timeout, "allowed_updates": ["message"]}
        if self.offset is not None:
            params["offset"] = self.offset
        updates = self.api("getUpdates", http_timeout=timeout + 15, **params)
        for update in updates:
            self.offset = update["update_id"] + 1
            try:
                self.handle_update(update)
            except Exception:
                log.exception("update %s failed", update.get("update_id"))
        return len(updates)

    # -- updates -----------------------------------------------------------

    def handle_update(self, update: dict) -> None:
        message = update.get("message")
        if not message:
            return
        chat_id = (message.get("chat") or {}).get("id")
        user_id = (message.get("from") or {}).get("id")
        if chat_id is None:
            return
        if user_id not in self.allowed and chat_id not in self.allowed:
            log.warning("ignored message from user id %s in chat id %s (not in RESO_TELEGRAM_ALLOWED)",
                        user_id, chat_id)
            return
        text = (message.get("text") or "").strip()
        if not text:
            self._send_safe(chat_id, MSG_TEXT_ONLY)
            return
        if text.startswith("/"):
            command = text.split()[0][1:].split("@")[0].lower()
            handler = {"start": self._cmd_help, "help": self._cmd_help,
                       "stats": self._cmd_stats, "reset": self._cmd_reset}.get(command)
            if handler:
                handler(chat_id)
                return
            with_arguments = {"digest": self._cmd_digest, "watch": self._cmd_watch}.get(command)
            if with_arguments:
                with_arguments(chat_id, text.split()[1:])
                return
        self._submit(chat_id, user_id, text)

    def _chat(self, chat_id: int) -> _Chat:
        chat = self._chats.get(chat_id)
        if chat is None:
            chat = self._chats[chat_id] = _Chat()
        return chat

    def _cmd_help(self, chat_id: int) -> None:
        lines = ["Respondo preguntas sobre las resoluciones de la Intendencia de Montevideo, "
                 "consultando una base local. Por ejemplo:", ""]
        lines += [f"- {question}" for question in prompt_mod.EXAMPLE_QUESTIONS[:6]]
        lines += ["", "Comandos: /stats (qué cubre la base), /digest [días] (novedades y seguimientos), "
                      "/watch (qué seguir), /reset (conversación nueva), /help."]
        self._send_safe(chat_id, "\n".join(lines))

    def _cmd_stats(self, chat_id: int) -> None:
        try:
            text = self.stats()
        except Exception:
            log.exception("/stats failed")
            text = "No pude leer la base en este momento."
        self._send_safe(chat_id, text)

    def _cmd_digest(self, chat_id: int, arguments: list[str]) -> None:
        """/digest [días]: what is new, read-only (it does not mark anything as reported)."""
        days = DIGEST_DEFAULT_DAYS
        if arguments:
            try:
                days = int(arguments[0])
            except ValueError:
                self._send_safe(chat_id, f"Uso: /digest [días], por ejemplo /digest 7 (máximo {DIGEST_MAX_DAYS}).")
                return
        days = max(1, min(days, DIGEST_MAX_DAYS))
        try:
            text = self.digest(days)
        except Exception:
            log.exception("/digest failed")
            text = MSG_DIGEST_FAILED
        self._send_safe(chat_id, text)

    def _cmd_watch(self, chat_id: int, arguments: list[str]) -> None:
        try:
            text = self.watch(arguments)
        except Exception:
            log.exception("/watch failed")
            text = MSG_WATCH_FAILED
        self._send_safe(chat_id, text)

    def _cmd_reset(self, chat_id: int) -> None:
        with self._lock:
            chat = self._chat(chat_id)
            busy = chat.busy
            if not busy:
                chat.conversation = Conversation()
        self._send_safe(chat_id, MSG_BUSY if busy else MSG_RESET)

    def _submit(self, chat_id: int, user_id, text: str) -> None:
        now = self.clock()
        count, window = self.rate_limit
        with self._lock:
            chat = self._chat(chat_id)
            if chat.busy:
                refusal = MSG_BUSY
            else:
                while chat.asked and now - chat.asked[0] > window:
                    chat.asked.popleft()
                if len(chat.asked) >= count:
                    refusal = MSG_RATE
                elif self._active >= self.workers * 2:   # bounded queue: workers + as many waiting
                    refusal = MSG_FULL
                else:
                    refusal = None
                    if chat.last_used and now - chat.last_used > self.idle_reset:
                        chat.conversation = Conversation()
                    chat.asked.append(now)
                    chat.last_used = now
                    chat.busy = True
                    self._active += 1
        if refusal:
            log.info("chat %s refused: %s", chat_id, refusal)
            self._send_safe(chat_id, refusal)
            return
        self.pool.submit(self._work, chat_id, user_id, chat, text)

    def _work(self, chat_id: int, user_id, chat: _Chat, question: str) -> None:
        started = time.perf_counter()
        conversation = chat.conversation
        box: dict = {}

        def run():
            try:
                box["answer"] = self.engine.answer(question, conversation)
            except BaseException as exc:   # reported below, in the worker
                box["error"] = exc

        def typing():
            try:
                self.api("sendChatAction", http_timeout=10, chat_id=chat_id, action="typing")
            except TelegramError:
                pass

        try:
            typing()
            runner = threading.Thread(target=run, name=f"reso-tg-engine-{chat_id}", daemon=True)
            runner.start()
            deadline = started + self.question_timeout
            while True:
                runner.join(min(self.typing_every, max(0.0, deadline - time.perf_counter())))
                if not runner.is_alive() or time.perf_counter() >= deadline:
                    break
                typing()
            if runner.is_alive():
                # The engine ignored its own deadline. Its thread is abandoned and this
                # conversation with it, so a late answer cannot land in a later question.
                log.error("chat %s: hard timeout after %.0fs; conversation dropped", chat_id, self.question_timeout)
                with self._lock:
                    chat.conversation = Conversation()
                self._send_safe(chat_id, EngineTimeout.user_message)
                return
            error = box.get("error")
            if error is not None:
                if isinstance(error, EngineError):
                    log.error("chat %s user %s: %s: %s", chat_id, user_id, type(error).__name__, error)
                    self._send_safe(chat_id, error.user_message)
                else:
                    log.error("chat %s user %s: unexpected error", chat_id, user_id, exc_info=error)
                    self._send_safe(chat_id, EngineError.user_message)
                return
            answer = box["answer"]
            log.info("chat %s user %s: answered in %.1fs with %d tool call(s) [%s]", chat_id, user_id,
                     answer.seconds, len(answer.tool_calls), ", ".join(c.name for c in answer.tool_calls))
            self._send_safe(chat_id, answer.text or MSG_EMPTY)
        except Exception:
            log.exception("chat %s: worker failed", chat_id)
        finally:
            with self._lock:
                chat.busy = False
                self._active -= 1


# ------------------------------------------------------------------ /stats (no LLM)

def default_stats() -> str:
    from pipeline.tools import core

    schema = core.call_tool("describe_schema", {"top_n": 8})
    if "error" in schema:
        raise TelegramError(f"describe_schema: {schema['error']}")
    reso = schema.get("resoluciones") or {}
    lines = [
        f"**Resoluciones en la base:** {reso.get('count', 0)}",
        f"**Fechas cubiertas:** {reso.get('fecha_min') or '?'} a {reso.get('fecha_max') or '?'}",
    ]
    years = ", ".join(f"{row['value']}: {row['count']}" for row in schema.get("by_year") or [])
    if years:
        lines.append(f"**Por año:** {years}")
    semantic = schema.get("semantic_index") or {}
    if semantic:
        lines.append(f"**Con búsqueda semántica:** {semantic.get('resoluciones_embedded', 0)} resoluciones")
    tipos = ", ".join(f"{row['value']} {row['count']}" for row in (schema.get("entity_tipos") or [])[:6])
    if tipos:
        lines.append(f"**Entidades:** {tipos}")
    departamentos = schema.get("departamentos") or []
    if departamentos:
        lines += ["", "**Departamentos con más resoluciones:**"]
        lines += [f"- {row['value']}: {row['count']}" for row in departamentos[:8]]
    return "\n".join(lines)


# ------------------------------------------------------------------ /digest, /watch (no LLM)

def default_digest(days: int = DIGEST_DEFAULT_DAYS) -> str:
    """The digest of the last `days` days in Telegram form. Read-only replay: what the scheduled
    `reso digest --send` has or has not reported is left untouched."""
    from pipeline import db
    from pipeline.alerts import digest as digest_mod

    since, until = digest_mod.period(days=days)
    conn = db.connect()
    try:
        _data, text = digest_mod.run(conn, since, until, "telegram", replay=True, record=False)
    finally:
        conn.close()
    return text


def default_watch(arguments: list[str]) -> str:
    """/watch list | add TIPO VALOR | remove ID. Privacy rules are enforced by pipeline.alerts.watches."""
    from pipeline import db
    from pipeline.alerts import watches

    action = arguments[0].lower() if arguments else "list"
    if action in ("help", "ayuda"):
        return WATCH_USAGE
    conn = db.connect()
    try:
        if action in ("list", "ls"):
            rows = watches.list_all(conn, active_only=True)
            if not rows:
                return "No hay seguimientos.\n\n" + WATCH_USAGE
            return "\n".join(["**Seguimientos activos:**"] + [f"- {watches.describe(row)}" for row in rows])
        if action == "add" and len(arguments) >= 3:
            try:
                watch = watches.add(conn, arguments[1], " ".join(arguments[2:]))
            except watches.WatchError as exc:
                return f"No lo agregué: {exc}"
            return f"Listo: {watches.describe(watch)}"
        if action in ("remove", "rm", "del") and len(arguments) == 2 and arguments[1].lstrip("#").isdigit():
            watch_id = int(arguments[1].lstrip("#"))
            return f"Listo, quité el seguimiento #{watch_id}." if watches.remove(conn, watch_id) \
                else f"No hay un seguimiento #{watch_id}."
    finally:
        conn.close()
    return WATCH_USAGE


def send_text(token: str, chat_ids, text: str, *, client: httpx.Client | None = None) -> int:
    """Post one text (split and formatted like any answer) to each chat, outside the polling
    loop: sendMessage does not interfere with a bot that is polling. Returns the chats reached;
    raises TelegramError (never carrying the token) if one of them fails."""
    bot = TelegramBot(token, set(chat_ids), engine=None, client=client)
    try:
        for chat_id in sorted(bot.allowed):
            bot.send(chat_id, text)
    finally:
        bot.stop()
    return len(bot.allowed)


def silence_http_logging() -> None:
    """httpx logs every request URL at INFO, and the Bot API URL contains the token."""
    for noisy in ("httpx", "httpcore"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def configure_logging(level: int = logging.INFO) -> None:
    logging.basicConfig(level=level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    silence_http_logging()
