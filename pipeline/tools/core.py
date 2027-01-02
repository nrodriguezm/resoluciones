"""Query tools shared by the CLI, the MCP server and any chat agent.

Every tool is a plain function taking and returning JSON-serializable values, and is listed in
TOOLS with a description and a JSON schema written for a language model. `call_tool(name,
arguments)` is the single entry point: it validates the arguments, runs the tool and turns any
failure into `{"error": {"type", "message", "hint"}}` so a model can correct itself.

Nothing here writes. Each call opens its own read-only connection (`file:...?mode=ro`), which
is cheap and makes the tools safe to call from any thread while the crawler keeps writing.
`sql_query` adds an authorizer, `pragma query_only`, a time limit and output caps on top.

Who calls is an `Access` (a context variable): the shell, the stdio server and the web explorer read the
full database; the HTTP server runs every call inside `using(Access(public=True, ...))`, which opens only
the sanitized copy (`reso publish`), lets `sql_query` read the public tables and nothing else, bounds
every tool in time and keeps internal details out of the error messages.

Three query styles:
- logic: `sql_query`, `count_resoluciones`, `list_topics` (exact counts and aggregations)
- text: `search_resoluciones` mode 'keyword', `count_resoluciones` with a query (FTS5)
- semantic: `search_resoluciones` mode 'semantic' / 'hybrid' (vectors)
"""
from __future__ import annotations

import datetime as dt
import difflib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import traceback
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib.parse import quote

import sqlite_vec

from pipeline.config import settings
from pipeline.search import query as q
from pipeline.tools import public, totals
from pipeline.transforms import embedder as embedder_mod

SQL_TIMEOUT_SECONDS = float(os.getenv("RESO_SQL_TIMEOUT", "10"))
SQL_MAX_ROWS = 200            # default row cap of sql_query
SQL_MAX_ROWS_HARD = 2000      # the most a caller may ask for
SQL_MAX_CELL_CHARS = 2000     # longer text cells are cut
SQL_MAX_VALUE_BYTES = 1_000_000   # SQLITE_LIMIT_LENGTH: no string/blob larger than this (the longest texto has 320 KB)
NORM_MAX_CHARS = 400_000      # longest input of reso_norm inside sql_query
PUBLIC_TIMEOUT_SECONDS = 20.0     # the other tools, over HTTP
FAR_OVER = 3                  # a result this many times over the budget is an error, not a partial answer
SEARCH_MAX_LIMIT = 50
DEFAULT_MIN_SIMILARITY = 0.6
SIMILARITY_STEPS = (0.4, 0.5, 0.6, 0.7)
SCHEMA_CACHE_SECONDS = 60
CODE_VALUES_MAX = 40          # distinct values listed per code column in describe_schema


class ToolError(Exception):
    """A failure the caller can act on. Becomes {"error": {...}} in call_tool."""

    def __init__(self, type_: str, message: str, hint: str | None = None, **extra):
        super().__init__(message)
        self.type = type_
        self.message = message
        self.hint = hint
        self.extra = extra

    def to_dict(self) -> dict:
        error = {"type": self.type, "message": self.message}
        if self.hint:
            error["hint"] = self.hint
        error.update(self.extra)
        return {"error": error}


# ---------------------------------------------------------------- connections

@dataclass(frozen=True)
class Access:
    """What the caller may see. The default is a local, trusted one."""
    public: bool = False           # only the sanitized copy and its public tables
    db_path: str | None = None
    max_chars: int = 0             # output budget of sql_query, in characters of JSON (0: none)


_access: ContextVar[Access] = ContextVar("reso_access", default=Access())


@contextmanager
def using(access: Access):
    token = _access.set(access)
    try:
        yield access
    finally:
        _access.reset(token)


class _Connection(sqlite3.Connection):
    allowed: frozenset | None = None      # relations sql_query may read; None = every table of the file


def _db_path(db_path=None) -> Path:
    return Path(db_path or _access.get().db_path or settings.DB_PATH)


def connect_ro(db_path=None) -> sqlite3.Connection:
    """Read-only connection with sqlite-vec loaded. Never creates or migrates the file."""
    path = _db_path(db_path)
    is_public = _access.get().public
    if is_public and not path.exists():
        raise ToolError("no_database", "the database is not available now", "tell the user to try again later")
    if not path.exists():
        raise ToolError(
            "no_database", f"database not found: {path}",
            "run `reso run` (or `reso crawl` + `reso parse`) first, or set RESO_DB_PATH",
        )
    uri = f"file:{quote(str(path.resolve()))}?mode=ro"
    conn = sqlite3.connect(uri, uri=True, timeout=15, check_same_thread=False, factory=_Connection)
    try:
        conn.row_factory = sqlite3.Row
        conn.enable_load_extension(True)
        sqlite_vec.load(conn)
        conn.enable_load_extension(False)
        conn.execute("pragma busy_timeout = 15000")
        conn.create_function("reso_norm", 1, q.norm, deterministic=True)
        if is_public:
            if not public.is_sanitized(conn):       # never the full database, whatever the configuration says
                print(f"reso: {path} is not a copy made by this version of `reso publish`: refused", file=sys.stderr)
                raise ToolError("no_database", "the database is not available now", "tell the user to try again later")
            conn.allowed = frozenset({*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL, *(
                row[0].lower() for row in conn.execute("select name from sqlite_master where type = 'view'")
                if row[0].startswith(public.VIEW_PREFIX))} - {*public.PRIVATE_VIEWS})
            _limit_resources(conn)
            _set_deadline(conn, PUBLIC_TIMEOUT_SECONDS)
    except BaseException:
        conn.close()
        raise
    return conn


def _limit_resources(conn) -> None:
    for limit, value in _SQLITE_LIMITS:
        conn.setlimit(limit, value)
    conn.execute("pragma temp_store = memory")      # a sort can fill the memory it is given, not the disk


def _set_deadline(conn, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)


# ---------------------------------------------------------------- sql_query

_READ_PRAGMAS = frozenset(
    "table_info table_xinfo table_list index_list index_info index_xinfo foreign_key_list "
    "database_list compile_options function_list module_list pragma_list collation_list "
    "freelist_count".split()
)
_READ_PRAGMAS_NO_ARG = frozenset({"page_count", "page_size"})
# Everything else is denied. What the catalog, the bot's instructions and the v_ views use is here (a test runs them
# all), plus the usual scalar, date, window and JSON functions. Left out on purpose: whatever builds a large value
# from nothing (zeroblob, randomblob), reads the internals of an index (matchinfo, vec_debug, vec_to_json) or
# tells about the server (sqlite_version, sqlite_compileoption_*).
_FUNCTIONS = frozenset(
    "abs avg bm25 ceil ceiling char coalesce concat concat_ws count cume_dist current_date current_time "
    "current_timestamp date datetime dense_rank exp first_value floor format glob group_concat hex highlight if "
    "ifnull iif instr json json_array json_array_length json_extract json_group_array json_group_object json_object "
    "json_quote json_type json_valid -> ->> julianday lag last_value lead length like likelihood likely ln log log10 "
    "log2 lower ltrim match max min mod nth_value ntile nullif octet_length percent_rank pow power printf quote "
    "rank replace reso_norm round row_number rtrim sign snippet sqrt strftime string_agg substr substring sum time "
    "timediff total trim trunc typeof unicode unixepoch unlikely upper vec_distance_cosine vec_f32 vec_length".split()
)
_SQLITE_LIMITS = (
    (sqlite3.SQLITE_LIMIT_LENGTH, SQL_MAX_VALUE_BYTES),
    (sqlite3.SQLITE_LIMIT_SQL_LENGTH, 50_000),
    (sqlite3.SQLITE_LIMIT_COLUMN, 200),
    (sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 200),
    (sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 50),
    (sqlite3.SQLITE_LIMIT_VDBE_OP, 100_000),
    (sqlite3.SQLITE_LIMIT_FUNCTION_ARG, 100),
    (sqlite3.SQLITE_LIMIT_LIKE_PATTERN_LENGTH, 1_000),
    (sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 1_000),
    (sqlite3.SQLITE_LIMIT_ATTACHED, 0),
    (sqlite3.SQLITE_LIMIT_WORKER_THREADS, 0),
)
_EXPLAIN_RE = re.compile(r"(?:\s|--[^\n]*(?:\n|$)|/\*.*?\*/)*explain\b", re.I | re.S)


# The supplier register lists parties that no resolution mentions, and its source mixes companies with sole
# proprietors. What the answers need of it is in actores.
HIDDEN_TABLES = frozenset({"rut_registro"})


class _Guard:
    """Authorizer that allows reading what `conn.allowed` names and nothing else.

    FTS5 and sqlite-vec read their own shadow tables through the same connection while a statement RUNS, and the
    authorizer cannot tell those reads from the caller's. So a statement is compiled twice: first as EXPLAIN, with
    `running` false, where every name comes from the caller's text; if that passes, the same text runs with the
    shadow tables of the public indexes open.
    """

    def __init__(self, conn):
        self.allowed = conn.allowed
        self.running = False
        # Connect the virtual tables now: that also reads their shadow tables.
        relations = {row[0].lower(): (row[1] or "").lower() for row in conn.execute("select name, sql from sqlite_master")}
        virtual = [name for name, sql in relations.items() if sql.startswith("create virtual table")]
        for name in virtual:
            conn.execute(f'select 1 from "{name}" limit 0')
        self.shadow = frozenset(name for name in relations if any(
            name.startswith(f"{v}_") for v in virtual if self.allowed is None or v in self.allowed))
        self.hidden = frozenset(relations) | {row[0].lower() for row in conn.execute("pragma module_list")}

    def __call__(self, action, arg1, arg2, dbname, source):
        if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_RECURSIVE):
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_READ:
            return sqlite3.SQLITE_OK if self.may_read((arg1 or "").lower(), arg2) else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION:
            return sqlite3.SQLITE_OK if (arg2 or "").lower() in _FUNCTIONS else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA:
            name = (arg1 or "").lower()
            if name == "data_version" and arg2 is None and self.running:      # FTS5, on every MATCH
                return sqlite3.SQLITE_OK
            if self.allowed is None and (name in _READ_PRAGMAS or (name in _READ_PRAGMAS_NO_ARG and arg2 is None)):
                return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY

    def may_read(self, table: str, column: str | None) -> bool:
        if table in HIDDEN_TABLES:
            return False
        if self.allowed is None:
            return True
        if table in self.allowed or self.running and table in self.shadow:
            return True
        # `select count(*) from c` names no column, and SQLite then asks about c even when it is a CTE of the query.
        return not column and table not in self.hidden and not table.startswith(("sqlite_", "pragma_"))


def _harden(conn: sqlite3.Connection) -> _Guard:
    conn.execute("pragma query_only = on")
    conn.execute("pragma trusted_schema = off")
    _limit_resources(conn)
    conn.create_function("reso_norm", 1, _bounded_norm, deterministic=True)
    guard = _Guard(conn)
    conn.set_authorizer(guard)
    return guard


def _bounded_norm(text):
    """reso_norm for sql_query: Python code that no time limit can stop, so its input is bounded."""
    if isinstance(text, (str, bytes)) and len(text) > NORM_MAX_CHARS:
        raise ValueError("input too long")
    return q.norm(text)


def _cell(value, max_chars: int) -> tuple[Any, bool]:
    if isinstance(value, (bytes, memoryview)):
        return f"<blob {len(value)} bytes>", True
    if isinstance(value, str) and len(value) > max_chars:
        return f"{value[:max_chars]} … [+{len(value) - max_chars} chars]", True
    if isinstance(value, float) and value != value:   # NaN is not JSON
        return None, False
    return value, False


_SQL_HINT = (
    "one read-only statement: SELECT, WITH ... SELECT or EXPLAIN QUERY PLAN, over the tables and views "
    "that describe_schema lists, with the usual SQL functions"
)


def sql_query(sql: str, params=None, max_rows: int = SQL_MAX_ROWS, *,
              max_cell_chars: int = SQL_MAX_CELL_CHARS, timeout_s: float | None = None,
              db_path=None) -> dict:
    """Run one read-only SQL statement. See TOOLS for the model-facing description."""
    if not isinstance(sql, str) or not sql.strip():
        raise ToolError("invalid_arguments", "sql must be a non-empty string", _SQL_HINT)
    if params is None:
        params = []
    if not isinstance(params, (list, tuple, dict)):
        raise ToolError("invalid_arguments", "params must be a list (for ?) or an object (for :name)")
    max_rows = max(1, min(int(max_rows), SQL_MAX_ROWS_HARD))
    timeout_s = SQL_TIMEOUT_SECONDS if timeout_s is None else float(timeout_s)

    budget = _access.get().max_chars
    conn = connect_ro(db_path)
    try:
        _set_deadline(conn, timeout_s)
        guard = _harden(conn)
        started = time.perf_counter()
        rows, cells_truncated, more_rows, chars, seen = [], False, False, 0, 0
        try:
            if not _EXPLAIN_RE.match(sql):
                conn.execute(f"explain {sql}", params).close()       # refuses what the text itself may not read
                guard.running = True
            cur = conn.execute(sql, params)
            if cur.description is None:
                raise ToolError("not_allowed", "the statement returns no rows; only queries are allowed", _SQL_HINT)
            columns = [d[0] for d in cur.description]
            chars = len(json.dumps(columns, ensure_ascii=False))
            for row in cur:
                if seen == max_rows:
                    more_rows = True
                    break
                out = []
                for value in row:
                    value, cut = _cell(value, max_cell_chars)
                    cells_truncated = cells_truncated or cut
                    out.append(value)
                seen += 1
                if budget:
                    chars += len(json.dumps(out, ensure_ascii=False)) + 2
                    if chars > budget * FAR_OVER:
                        raise ToolError(
                            "result_too_large", f"the result is over {budget * FAR_OVER} characters, and the limit is {budget}",
                            TOO_LARGE_HINT, truncated=True)
                if not budget or chars <= budget:       # past the budget: only measure
                    rows.append(out)
        except ToolError:
            raise
        except MemoryError:
            raise ToolError("result_too_large", "the query needs too much memory", TOO_LARGE_HINT) from None
        except (sqlite3.Error, sqlite3.Warning, ValueError, OverflowError) as exc:
            raise _sql_error(exc, timeout_s, sql=sql, conn=conn, params=params) from None
        result = {
            "columns": columns,
            "rows": rows,
            "row_count": len(rows),
            "truncated": more_rows or len(rows) < seen,
            "cells_truncated": cells_truncated,
            "query_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        if len(rows) < seen:
            result["note"] = (
                f"only the first {len(rows)} rows fit in the limit of {budget} characters and more exist: this is a "
                "PARTIAL list, do not count it. Ask for fewer or shorter columns, aggregate (count/group by), or page "
                "with LIMIT/OFFSET and ORDER BY"
            )
        elif more_rows:
            result["note"] = (
                f"only the first {max_rows} rows are returned and more exist: aggregate "
                "(count/group by), add a LIMIT with ORDER BY, or raise max_rows"
            )
        if not seen:
            note = _code_column_note(sql)
            if note:
                result["note"] = note
        else:
            notes = [result["note"]] if "note" in result else []
            if not notes and (note := _modifica_note(sql)):
                notes.append(note)
            if filed := _filed_note(columns, rows):
                notes.append(filed)
            if notes := notes + _reading_notes(sql, rows) + _looked_up_notes(conn, sql, columns, rows):
                result["note"] = ". ".join(notes)
            if offices := _offices(conn, columns, rows):
                result["oficinas"] = offices
            room = (budget - chars) // 2 if budget else None
            if citas := _citas(conn, rows, room):
                result["citas"] = citas
                chars += len(json.dumps(citas, ensure_ascii=False)) + 10
        if not result["truncated"] and not re.search(r"\bgroup\s+by\b", sql, re.I) and (fechas := _fechas(columns, rows)):
            result["fechas"] = fechas
            chars += len(json.dumps(fechas, ensure_ascii=False)) + 12
        if not result["truncated"] and not cells_truncated and len(rows) > 1:
            _add_totals(conn, result, sql, params, timeout_s, budget - chars if budget else None)
            _add_actor_clase(conn, result, sql, params, timeout_s, budget - chars if budget else None)
        return result
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()


def _add_totals(conn, result: dict, sql: str, params, timeout_s: float, room: int | None) -> None:
    """Totals of a grouped result (pipeline/tools/totals.py), when they fit in what is left of the output."""
    seconds = result["query_ms"] / 1000
    started = time.perf_counter()
    try:
        extra = totals.of_result(conn, sql, params, result["columns"], result["rows"], seconds, timeout_s - seconds)
    except (sqlite3.Error, ValueError, TypeError, OverflowError, RecursionError):
        return                   # a total is an extra: it never costs the result
    note = extra.pop("note", None)
    left = totals.MAX_CHARS if room is None else min(room, totals.MAX_CHARS)
    for key, value in extra.items():
        size = len(json.dumps(value, ensure_ascii=False)) + len(key) + 6
        if size + (len(note) if note else 0) <= left:             # never the figures without what has to be known of them
            result[key] = value
            left -= size
    if note and "subtotales_cruzados" in extra and "subtotales_cruzados" not in result:
        note = note.replace(totals.IN_CROSSED, "")
    if note and "resto_de_la_lista" in extra and "resto_de_la_lista" not in result:
        note = note.replace(totals.REST_NOTE, "").strip(". ")
    if note and "totales_de_la_consulta" in result and len(note) <= left:
        result["note"] = f"{result['note']}. {note}" if "note" in result else note
    if "totales_de_la_consulta" in result:
        result["totales_ms"] = round((time.perf_counter() - started) * 1000, 1)


TOO_LARGE_HINT = (
    "ask for fewer rows or columns (max_rows, limit, max_chars), aggregate with count/group by, or page with limit/offset"
)
_FTS_OPERAND_HINT = (
    "the left operand of MATCH must be the FTS table's own name, never an alias, a column or "
    "`resoluciones`: select count(*) from resoluciones_fts where resoluciones_fts match 'multa'"
)
_FTS_CONTEXT_HINT = (
    "MATCH only works in the WHERE of a query that selects FROM resoluciones_fts (not in the "
    "SELECT list, a CASE, or against resoluciones / texto). For several conditions use one "
    "subquery per condition: select sum(r.id in (select rowid from resoluciones_fts where "
    "resoluciones_fts match 'multa')), sum(r.id in (select rowid from resoluciones_fts where "
    "resoluciones_fts match 'clausura')) from resoluciones r"
)
_FTS_OR_HINT = (
    "two MATCH conditions cannot be joined with OR. Use a single MATCH with the OR inside the FTS string: "
    "where resoluciones_fts match '\"taxi\" OR \"remise\"'. To join it with another kind of condition: "
    "where r.id in (select rowid from resoluciones_fts where resoluciones_fts match '\"taxi\" OR \"remise\"') or r.tema_norm = ..."
)
_MATCH_OR_RE = re.compile(r"\bmatch\s*(?:'(?:[^']|'')*'|\?|:\w+)\s*\)*\s*or\b|\bor\s*\(*\s*[\w.]+\s+match\b", re.I)
_FTS_SYNTAX_HINT = (
    "FTS5 MATCH syntax: words are AND-ed, use OR / NOT / NEAR(a b, 10), \"a phrase\", "
    "prefix*; put terms containing - / . inside double quotes"
)
_FTS_NOT_HINT = (
    "NOT is a binary operator in FTS5: write `a NOT b`, never `a AND NOT b` or `a OR NOT b`, and "
    "never start the expression with NOT. Several exclusions: `a NOT (b OR c)`. "
    "OK: resoluciones_fts match 'multa NOT transito'"
)
_FTS_END_HINT = (
    "the FTS5 expression ends too early: an AND / OR / NOT with nothing after it, an unclosed "
    "parenthesis or an unclosed double quote"
)
_FTS_NEAR_RE = re.compile(r'fts5: syntax error near "(.*)"', re.S)
# Lowercase codes with underscores, in actos / multas_transito / acto_urbanismo and the views over them.
_CODE_COLUMNS = (
    "tipo_acto subtipo etapa etapa_alcanzada resultado motivo procedimiento tipo_recurso decision "
    "tributo concepto categoria banda_velocidad regimen regimen_altura tipo_modificacion confianza "
    "grupo actor_tipo accion efecto tema_pedido"
).split()
_CODE_WRAPPED_RE = re.compile(
    r"\b(?:reso_norm|upper)\s*\(\s*(?:\w+\.)?(" + "|".join(_CODE_COLUMNS) + r")\s*\)", re.I)
_CODE_LITERAL_RE = re.compile(
    r"(?<![\w.(])(?:\w+\.)?\b(" + "|".join(_CODE_COLUMNS) + r")\s*(?:=|==|like|in\s*\()\s*'([^']*)'", re.I)


def _code_column_note(sql: str) -> str | None:
    """For a query that returned nothing: did it compare a code column with free text?"""
    column = None
    wrapped = _CODE_WRAPPED_RE.search(sql)
    if wrapped:
        column = wrapped.group(1)
    else:
        for found in _CODE_LITERAL_RE.finditer(sql):
            value = found.group(2).replace("%", "")
            if value != value.lower() or " " in value.strip():
                column = found.group(1)
                break
    if column is None:
        return None
    return (
        f"0 rows. {column.lower()} is a code column: its values are lowercase codes with underscores "
        "(e.g. 'ruidos_molestos', 'no_hace_lugar'), listed in describe_schema under code_values. "
        "Compare it literally, without reso_norm() / upper() and without spaces or capitals, e.g. "
        f"motivo = 'ruidos_molestos'. To see the values: select {column.lower()}, count(*) from <the same "
        "table or view> group by 1."
    )


_MONTO_VIEWS_RE = re.compile(r"\b(?:v_adjudicaciones|v_actor_actos|v_gasto_observado_motivos)\b", re.I)


def _modifica_note(sql: str) -> str | None:
    """For a query that reads amounts where an award and its amendment state the same money."""
    if not _MONTO_VIEWS_RE.search(sql) or not re.search(r"\bmonto\b", sql, re.I) or re.search(r"\bmodifica_a\b", sql, re.I):
        return None
    note = ("these rows include the acts that amend or annul an earlier one and state its money again: to count or add, "
            "filter modifica_a is null")
    if re.search(r"\bv_adjudicaciones\b", sql, re.I):
        note += (". For ONE company use v_actor_actos (actor_rut = ..., grupo = 'compras', modifica_a is null): here monto is that "
                 "of the whole act, also when it awards several companies")
    return note


_ONLY_COMPANIES_RE = re.compile(r"\b(?:actor_)?tipo\s*(?:=|==|in\s*\()\s*'empresa'", re.I)


def _filed_note(columns: list[str], rows: list) -> str | None:
    """departamento next to a resolution of the Intendente was read as who issues it."""
    names = [column.lower() for column in columns]
    if not {"departamento", "departamento_norm"} & set(names) or {"organo_nombre", "organo_emisor", "firmante"} & set(names):
        return None
    if not any(isinstance(value, str) and re.match(r"(?:Res\. )?\d{1,5}/\d\d(?!/?\d)", value) for row in rows for value in row):
        return None
    return ("departamento is where the act is filed, not who issues or signs it: a number NNNN/YY is a resolution of the Intendente (organo_nombre)")


def _reading_notes(sql: str, rows: list) -> list[str]:
    """What an answer written from these rows has to say, for the columns that were read wrong in the graded replays."""
    notes = []
    if re.search(r"\bconjunta\b", sql, re.I):
        notes.append("conjunta = 1 acts (one expense of several companies) are INCLUDED in every count and total, and v_actor_actos / "
                     "v_actor_resumen split the amount by company when the act states the parts: never say that they are left out")
    ranking = re.search(r"\bgroup\s+by\b", sql, re.I) and re.search(r"\bactor_(?:ranking|nombre|id|rut)\b", sql, re.I)
    if ranking and _ONLY_COMPANIES_RE.search(sql):
        only = ("this list has companies only: it leaves out organizations (actor_tipo = 'organizacion': associations, cooperatives, "
                "foundations ...), public bodies and individuals. Say so, or list them too with their actor_clase")
        if re.search(r"'organizacion'", sql, re.I):
            only = ("this filter leaves out the organizations it does not name, public bodies and individuals, whatever their amount. "
                    "Say so, or list them too with their actor_clase")
        notes.append(only)
    if any(value == "(personas físicas)" for row in rows for value in row) and re.search(r"'empresa'", sql, re.I):
        notes.append("the row (personas físicas) is the sole proprietors INSIDE actor_tipo = 'empresa' (actor_clase = 'unipersonal'): "
                     "not apart from a total of 'empresas', part of it")
    if any(value == "cinturon_casco" for row in rows for value in row) and not re.search(r"\b(?:subcategoria|descripcion)\b", sql, re.I):
        notes.append("cinturon_casco joins helmet, seat belt, child seat and reflective gear: split it by subcategoria before naming one")
    if (re.search(r"\baccion\b", sql, re.I) and re.search(r"'(?:permiso_transporte|transferencia|formalizacion)'", sql, re.I)
            and not re.search(r"\bcuenta_como_transferencia\b", sql, re.I)):
        notes.append("accion = 'transferencia' or 'formalizacion' also has acts that annul a transfer or only ask the Junta: the permits transferred "
                     "are cuenta_como_transferencia = 1. Use that filter in EVERY query, the one by year too, or the parts will not add up")
    if re.search(r"\bv_ranking_gasto_observado\b", sql, re.I):
        notes.append("joint expenses are split by company (n_conjuntas). Number ONLY the rows with puesto_proveedor, with that number (order by orden); the "
                     "others have no place and go apart, with their figures: public bodies, and the lines '(unipersonales)', '(personas físicas)' and "
                     "'(sin identificar)' (acts without a known supplier, not a supplier). actores = n_proveedores_en_fila = how many suppliers a line adds "
                     "up; the acts are n_actos")
        if not re.search(r"\bcriterio\b", sql, re.I):
            notes.append("filter criterio = 'monto' and one moneda, or criterio = 'actos': without it the same acts are in several rows")
    if re.search(r"\bv_prescripciones_deuda\b", sql, re.I):
        notes.append("an act can be about several debts: never add n_actos, the total is actos_en_total. Who asked: v_partes_por_tipo where tipo_acto = 'prescripcion'")
    if re.search(r"\bv_(?:decretos|casos)\b", sql, re.I) and any(value == "proyecto_decreto" for row in rows for value in row) and not re.search(
            r"\bgroup\s+by\b|\bcita_con_situacion\b", sql, re.I):
        notes.append("etapa_alcanzada = 'proyecto_decreto' is a request still at the Junta: it names, exempts or authorises nothing yet. Never cite one as done; "
                     "in v_decretos cita_con_situacion is the citation with its stage")
    if re.search(r"\bv_acceso_informacion\b", sql, re.I) and re.search(r"\b(?:resumen|departamento\w*)\b", sql, re.I) and not re.search(r"\btema_pedido\b", sql, re.I):
        notes.append("resumen has only the file number: what the requests ask for, counted, is in v_acceso_informacion_temas (tema_pedido)")
    if re.search(r"\bnumero_proyecto\b", sql, re.I) and not re.search(r"\bsource_url_proyecto\b|\bcita_proyecto\b|\bgroup\s+by\b|\bcount\s*\(|\*", sql, re.I):
        notes.append("source_url is not the link of numero_proyecto: cite it with cita_proyecto")
    return notes


_ANULA_RE = re.compile(r"'(?:deja_sin_efecto|revoca)'", re.I)
_ONE_ACTOR_RE = re.compile(r"\bactor_(?:id|rut|nombre|ranking)\s*(?:=|in\b|like\b)|\bmotivo\s*(?:=|in\b|like\b)", re.I)


def _looked_up_notes(conn, sql: str, columns: list[str], rows: list) -> list[str]:
    """Notes with figures of the database, for what an answer said of rows that did not show it."""
    notes = []
    try:
        if _ANULA_RE.search(sql) and not re.search(r"\b(?:efecto|anula_y_otorga)\b", sql, re.I) and "numero" in columns:
            at = columns.index("numero")
            numeros = list(dict.fromkeys(row[at] for row in rows if isinstance(row[at], str)))
            if len(numeros) > CITAS_MAX:
                numeros = []
                notes.append("some acts with this resultado annul and grant again in the same text (efecto = 'reemplaza', anula_y_otorga = 1): select it "
                             "before saying that they only annul")
            found = conn.execute(f"select numero, efecto, resultado from v_actos where numero in ({', '.join('?' * len(numeros))}) and resultado in "
                                 "('deja_sin_efecto', 'revoca', 'modifica') order by fecha desc", numeros).fetchall()
            grants = [row[0] for row in found if row[1] == "reemplaza"]
            if grants:
                only = [row[0] for row in found if row[1] == "deja_sin_efecto" or (row[1] is None and row[2] != "modifica")]
                notes.append(f"of these rows, annul an earlier act AND grant again in the same one (efecto = 'reemplaza'): {', '.join(grants)}"
                             + (f"; only annul: {', '.join(only)}" if only else ""))
        if re.search(r"\bcount\s*\(", sql, re.I) and not re.search(r"\bv_partes_por_tipo\b", sql, re.I) and not _ONE_ACTOR_RE.search(sql):
            applied = any("multa" in row and "sanciona" in row for row in rows) or re.search(r"\bv_multas\b", sql, re.I)
            for tipo, name in (("multa", "administrative fines applied"), ("prescripcion", "prescriptions declared")):
                if not (applied if tipo == "multa" else re.search(r"'prescripcion'", sql, re.I)):
                    continue
                parts = conn.execute("select parte, n_efectivos, n_partes_efectivas from v_partes_por_tipo where tipo_acto = ? and n_efectivos > 0 "
                                     "order by 2 desc", (tipo,)).fetchall()
                if parts:
                    notes.append(f"{name}, by class of party in the whole database, acts (different parties): " + ", ".join(
                        f"{parte} {n}" + (f" ({who})" if who else "") for parte, n, who in parts)
                        + ". sin_parte = nobody could be linked: a group of its own, never added to the bodies and companies")
        if re.search(r"\bcuenta_como_transferencia\b|'(?:permiso_transporte|transferencia|formalizacion)'", sql, re.I):
            found = conn.execute("select subtipo, count(*), sum(accion = 'transferencia'), sum(accion = 'formalizacion') from v_actos where "
                                 "tipo_acto = 'permiso_transporte' and cuenta_como_transferencia = 1 and subtipo in ('taxi', 'remise') group by 1 "
                                 "order by 2 desc").fetchall()
            if found:
                notes.append("permits transferred in the whole database, to copy: " + "; ".join(
                    f"{subtipo} {n} (= {plain} transferencias autorizadas + {formal} transferencias formalizadas)" for subtipo, n, plain, formal in found)
                    + ". The answer to how many were transferred is that TOTAL, or both parts named: the transferencias alone leave out the "
                    "formalised ones. By year use cuenta_como_transferencia = 1 without splitting by accion")
    except sqlite3.Error:            # a database without the facts tier, or of an earlier version
        pass
    return notes


_ISO_DATE_RE = re.compile(r"(?:19|20)\d\d-[01]\d-[0-3]\d")


def _fechas(columns: list[str], rows: list) -> dict:
    """{column: {"desde", "hasta"}} as dd/mm/yyyy, the first and last date of each column of dates: an answer copies them."""
    out = {}
    for i, column in enumerate(columns):
        values = [row[i] for row in rows if row[i] is not None]
        if values and len(out) < 4 and all(isinstance(value, str) and _ISO_DATE_RE.fullmatch(value) for value in values):
            first, last = ("/".join(reversed(value.split("-"))) for value in (min(values), max(values)))
            out[column] = {"desde": first, "hasta": last} if first != last else first
    return out


_NUMERO_OFICINA_RE = re.compile(r"\d{1,5}/\d\d/(\d{4})")
_OFFICES_MAX = 10


def _offices(conn, columns: list[str], rows: list) -> dict:
    """{office code: name} of the resolution numbers in the rows ('99/26/4000'), so that nobody has to guess whose they are."""
    if any(column.lower() == "organo_nombre" for column in columns):
        return {}
    places = [i for i, column in enumerate(columns) if re.match(r"numeros?(?:_|$)", column, re.I)]
    codes = sorted({code for row in rows for i in places if isinstance(row[i], str) for code in _NUMERO_OFICINA_RE.findall(row[i])})
    places = [i for i, column in enumerate(columns) if column.lower() in ("organo_emisor", "organo_impugnado")]
    codes = sorted({*codes, *(row[i] for row in rows for i in places if isinstance(row[i], str) and re.fullmatch(r"\d{4}", row[i]))})
    if not codes or len(codes) > _OFFICES_MAX:
        return {}
    try:
        return dict(tuple(row) for row in conn.execute(
            f"select codigo, nombre from organos where codigo in ({', '.join('?' * len(codes))}) order by 1", codes))
    except sqlite3.Error:            # a database without the facts tier
        return {}


_NUMERO_RE = re.compile(r"(?!\d\d/(?:0\d|1[0-2])/(?:19|20)\d\d$)\d{1,5}/\d\d(?:/\d{4})?")          # not a date dd/mm/yyyy
CITAS_MAX = 20


def cita(numero: str, fecha: str, source_url: str) -> str:
    """'Res. 1234/26 del 05/03/2026 (https://...)', as the column `cita` of the views."""
    return f"Res. {numero} del {'/'.join(reversed(fecha[:10].split('-')))} ({source_url})"


def _citas(conn, rows: list, room: int | None) -> dict:
    """{numero: cita} of the resolutions the rows name without one, the first CITAS_MAX: an answer copies it, and builds no link."""
    given = " ".join(value for row in rows for value in row if isinstance(value, str) and value.startswith("Res. ") and "(http" in value)
    wanted = list(dict.fromkeys(value for row in rows for value in row if isinstance(value, str) and _NUMERO_RE.fullmatch(value)
                                and f"Res. {value} del " not in given))[:CITAS_MAX]
    if not wanted:
        return {}
    shown = {value for row in rows for value in row if isinstance(value, str) and value.startswith("http")}
    # '469/24' is how another act cites '0469/24'
    forms = {form: numero for numero in wanted for form in (numero.zfill(7) if numero.count("/") == 1 else numero, numero)}
    found: dict[str, dict] = {}
    try:
        for numero, fecha, url, resumen in conn.execute(
                f"select numero, fecha, source_url, resumen from resoluciones where numero in ({', '.join('?' * len(forms))}) order by id", list(forms)):
            if fecha and url:
                found.setdefault(forms[numero], {})[url] = (numero, fecha, resumen)
    except sqlite3.Error:
        return {}
    out, left = {}, room
    for numero in wanted:
        urls = found.get(numero, {})
        # a number the source published twice: the one of the rows, or either when they are copies
        mine = [url for url in urls if url in shown] or list(urls)
        if len({urls[url] for url in mine}) != 1:
            continue
        text = cita(*urls[mine[0]][:2], mine[0])
        if left is not None and (left := left - len(text) - len(numero) - 8) < 0:
            break
        out[numero] = text
    return out


def _add_citas(value) -> None:
    """Adds `cita` to every row of a tool's result that has the number, the date and the link of one resolution."""
    if isinstance(value, list):
        for item in value:
            _add_citas(item)
    elif isinstance(value, dict):
        for item in list(value.values()):
            if isinstance(item, (dict, list)):
                _add_citas(item)
        numero, fecha, url = (value.get(key) for key in ("numero", "fecha", "source_url"))
        if all(isinstance(part, str) and part for part in (numero, fecha, url)) and "cita" not in value:
            value["cita"] = cita(numero, fecha, url)


def _add_actor_clase(conn, result: dict, sql: str, params, timeout_s: float, room: int | None) -> None:
    """A result grouped by actor_tipo, where 'empresa' mixes companies and sole proprietors, also by actor_clase, which does not."""
    flat = totals._unquoted(sql)
    shape = totals._QUERY_RE.fullmatch(outline := totals._outline(sql))
    if shape is None or re.search(r"\b(?:limit|having|union|intersect|except)\b", outline, re.I):
        return
    # the column has to be an item by itself, and in no condition: the other one has more values
    others = flat[:shape.start("items")] + flat[shape.start("body"):shape.end("body")] + " ".join(
        totals._unquoted(text) for text, out in totals._split(sql, outline, *shape.span("items"))
        if totals._bare(totals._expression(text, out)) != "actor_tipo")
    if re.search(r"\bactor_tipo\b", others, re.I):
        return
    used = sum(len(json.dumps(result[key], ensure_ascii=False)) for key in (
        "totales_de_la_consulta", "subtotales_de_la_consulta", "subtotales_cruzados", "resto_de_la_lista", "oficinas", "note", "fechas") if key in result)
    if (result["query_ms"] > 1000 * totals.ASK_AGAIN_MAX_SECONDS or len(result["rows"]) > 30
            or not any("empresa" in row for row in result["rows"]) or not re.search(r"\bgroup\s+by\b", flat, re.I)
            or not re.search(r"\bactor_tipo\b", flat, re.I) or re.search(r"\bactor_clase\b|\bposible_persona_fisica\b", flat, re.I)
            or re.search(r"\bactor_tipo\s*(?:=|<|>|!|in\b|not\b|like\b)", flat, re.I)):
        return
    _set_deadline(conn, min(totals.ASK_SUBTOTALS_MAX_SECONDS, max(0.1, timeout_s - result["query_ms"] / 1000)))
    for found in reversed(list(re.finditer(r"\bactor_tipo\b", flat, re.I))):          # not inside a text
        sql = f"{sql[:found.start()]}actor_clase{sql[found.end():]}"
    rows: list = []
    try:
        cur = conn.execute(sql, params)
        for row in cur:
            if len(rows) == 40 or any(isinstance(v, bytes) or isinstance(v, str) and len(v) > 500 for v in row):
                return
            rows.append(list(row))
    except (sqlite3.Error, ValueError, OverflowError):       # a view without the column, or too slow: the result stands without it
        return
    size = len(json.dumps(rows, ensure_ascii=False))
    if rows and size <= 3000 and (room is None or used + size + 500 <= room):
        result["por_actor_clase"] = {"columns": ["actor_clase" if d[0].lower() == "actor_tipo" else d[0] for d in cur.description], "rows": rows}
        note = ("actor_tipo = 'empresa' includes sole proprietors: por_actor_clase has the same query with them apart ('unipersonal'). "
                "Give companies and sole proprietors from there")
        result["note"] = f"{result['note']}. {note}" if "note" in result else note


def _parentheses_hint(sql: str) -> str | None:
    """For a syntax error: where the parentheses of the statement stop matching, if they do."""
    depth = 0
    flat = totals._unquoted(sql)
    for i, char in enumerate(flat):
        depth += (char == "(") - (char == ")")
        if depth < 0:
            around = " ".join(sql[max(0, i - 60):i + 1].split())
            return (f"there is one ')' more than '(': the count goes below zero at \"... {around}\". The extra one may be earlier, where a "
                    "clause is closed too soon, e.g. over (partition by case ... end) order by ...): write over (partition by case ... end order by ...)")
    return f"{depth} '(' never closed: add the missing ')'" if depth else None


_AND_NOT_RE = re.compile(r"\bAND\s+NOT\b")


def _fts_corrected(expressions: list[str]) -> str:
    """The expression that had `AND NOT`, written as FTS5 reads it."""
    wrong = next((text for text in expressions if _AND_NOT_RE.search(re.sub(r'"[^"]*"', " ", text))), None)
    if wrong is None:
        return ""
    fixed = "".join(part if part.startswith('"') else _AND_NOT_RE.sub("NOT", part) for part in re.split(r'("[^"]*")', wrong))
    return f". Yours, corrected: resoluciones_fts match '{fixed}'"


def _fts_hint(message: str, text: str) -> str:
    """The hint for an 'fts5: syntax error near "X"' message; `text` = the query's string values."""
    found = _FTS_NEAR_RE.search(message)
    near = found.group(1) if found else None
    if near is None:
        return _FTS_SYNTAX_HINT
    if near.upper() == "NOT":
        return _FTS_NOT_HINT
    if near == "":
        return _FTS_END_HINT
    if near in ("AND", "OR") or near.isalnum():
        return _FTS_SYNTAX_HINT
    # punctuation outside double quotes: name the term of the query that carries it
    unquoted = re.sub(r'"[^"]*"', " ", text or "")
    term = re.search(r"[\w]+(?:" + re.escape(near) + r"[\w]*)+", unquoted)
    example = term.group(0) if term and any(ch.isdigit() or ch.isalpha() for ch in term.group(0)) else "D.2808"
    return (
        f"a term with {near!r} or other punctuation (. / - , : º) must go inside double quotes in FTS5. "
        f"Quote it: \"{example}\", i.e. resoluciones_fts match '\"{example}\"' "
        "(more: \"925/26\", \"37.912\", \"2026-0513-98-000166\")"
    )


def _fts_column_hint(sql: str, text: str, column: str) -> str | None:
    """'no such column: 0513' raised by MATCH: an unquoted a-b or a:b inside the FTS expression."""
    if not re.search(r"\bmatch\b", sql, re.I) or not re.fullmatch(r"\w+", column):
        return None
    term = re.search(r"[\w]+(?:[-:][\w]+)*?[-:]" + re.escape(column) + r"(?!\w)(?:[-:][\w]+)*"
                     r"|(?<!\w)" + re.escape(column) + r"(?:[-:][\w]+)+", re.sub(r'"[^"]*"', " ", text))
    if term is None:
        return None
    return (
        "in an FTS5 expression - and : are operators (a - b excludes, a: b restricts to column a), so an "
        f"unquoted term that contains them is read as a column name. Quote it: \"{term.group(0)}\", i.e. "
        f"resoluciones_fts match '\"{term.group(0)}\"'"
    )


def _relations(conn) -> list[str]:
    """Tables and views the caller may know of, views first."""
    allowed = getattr(conn, "allowed", None)
    return [
        row[0] for row in conn.execute(
            "select name from sqlite_master where type in ('table', 'view') order by type desc, name")
        if allowed is None or row[0].lower() in allowed
    ]


def _query_relations(conn, sql: str) -> list[str]:
    """Tables and views the query names (views first), by word match against sqlite_master."""
    words = set(re.findall(r"\w+", sql.lower()))
    return [name for name in _relations(conn) if name.lower() in words]


def _ambiguous_hint(conn, sql: str | None, column: str) -> str:
    """For 'ambiguous column name: X': which of the relations in the query have X."""
    bare = column.split(".")[-1].strip('"`[] ')
    generic = (f"more than one table or view in the query has a column {bare}: write it with its table "
               f"name or alias in front, e.g. r.{bare}, everywhere it appears (select, where, group by, order by)")
    if conn is None or not sql:
        return generic
    try:
        owners = [
            name for name in _query_relations(conn, sql)
            if bare.lower() in (row[1].lower() for row in conn.execute(f'pragma table_info("{name}")'))
        ]
    except sqlite3.Error:
        return generic
    if len(owners) < 2:
        return generic
    hint = (f"{bare} exists in {', '.join(owners)}, all named in this query: say which one you mean by "
            f"writing the table name or its alias in front, e.g. {owners[0]}.{bare}, everywhere it appears "
            "(select, where, group by, order by)")
    if "resoluciones_fts" in owners:
        hint += (". resoluciones_fts shares numero, resumen, tema, texto with resoluciones (MATCH rule 3): select r.numero, "
                 "r.resumen from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid "
                 "where resoluciones_fts match 'multa'")
    return hint


_ALIAS_STOP = frozenset(
    "on where join left right inner outer full cross natural group order limit using union having as select "
    "window except intersect".split()
)
_ALIAS_RE = re.compile(r'\b(?:from|join)\s+"?(\w+)"?(?:\s+(?:as\s+)?(\w+))?|,\s*"?(\w+)"?\s+(?:as\s+)?(?!from\b)(\w+)\b|\)\s*(?:as\s+)?(\w+)|\b(\w+)\s+as\s*\(', re.I)


def _undefined_alias_hint(conn, sql: str, column: str) -> str | None:
    """For 'no such column: r.numero' when the query defines no table or alias `r`: say so, and which it does define."""
    if "." not in column:
        return None
    qualifier, bare = (part.strip('"`[] ') for part in column.rsplit(".", 1))
    relations = {name.lower(): name for name in _relations(conn)}
    defined: dict[str, str] = {}             # qualifier usable in the query -> the relation it stands for ('' unknown)
    flat = re.sub(r"'(?:[^']|'')*'", "''", sql)
    for table, alias, table2, alias2, sub_alias, cte in _ALIAS_RE.findall(flat):
        if cte:
            defined[cte.lower()] = ""
        if sub_alias and sub_alias.lower() not in _ALIAS_STOP:
            defined.setdefault(sub_alias.lower(), "")
        for name, short in ((table, alias), (table2, alias2)):
            if not name or name.lower() not in relations and name.lower() not in defined:
                continue
            if short and short.lower() not in _ALIAS_STOP:
                defined[short.lower()] = relations.get(name.lower(), name)
            else:
                defined[name.lower()] = relations.get(name.lower(), name)
    if qualifier.lower() in defined or not defined:
        return None
    listed = ", ".join(f"{alias} ({name})" if name and name.lower() != alias else alias for alias, name in defined.items())
    hint = (f"the alias {qualifier} is not defined in this query: no table or view is named or aliased {qualifier} in its "
            f"FROM / JOIN. Defined here: {listed}")
    owners = [alias for alias, name in defined.items() if name and bare.lower() in (
        row[1].lower() for row in conn.execute(f'pragma table_info("{name}")'))]
    with_id = [alias for alias, name in defined.items() if name and bare.lower() in ("id", "rowid") and "resolucion_id" in (
        row[1].lower() for row in conn.execute(f'pragma table_info("{name}")'))]
    if with_id:
        hint += f". The id of the resolution is {with_id[0]}.resolucion_id (= resoluciones.id)"
    elif "" in defined.values():      # subqueries or CTEs: which scope has the column cannot be told from here
        pass
    elif owners:
        hint += f". {bare} exists in {', '.join(owners)}: write {owners[0]}.{bare}"
    elif qualifier.lower() == "r":
        first = next(iter(defined))
        hint += f". To use resoluciones as r add: join resoluciones r on r.id = {first}.resolucion_id"
    return hint


_COLUMN_HINT_RELATIONS = 3


def _column_hint(conn, sql: str, column: str) -> str | None:
    """For 'no such column': the real columns of the tables / views the query names."""
    bare = column.split(".")[-1].strip('"`[] ').lower()
    names = _query_relations(conn, sql)
    parts = []
    for name in names[:_COLUMN_HINT_RELATIONS]:
        columns = [row[1] for row in conn.execute(f'pragma table_info("{name}")')]
        if not columns or bare in (c.lower() for c in columns):
            continue
        close = [c for c in columns if bare in c.lower()]
        close += [c for c in difflib.get_close_matches(bare, columns, n=3, cutoff=0.7) if c not in close]
        part = f"{name} has no column {bare}"
        if close:
            part += f" (closest: {', '.join(close)})"
        if bare in ("id", "rowid") and "resolucion_id" in columns:
            part += ": the id of the resolution is resolucion_id (= resoluciones.id)"
        if name == "actos" and bare in _RESOLUCION_ONLY:
            part += ("; actos has no numero / fecha / resumen / source_url: select from v_actos, or "
                     "join resoluciones r on r.id = actos.resolucion_id")
        if name == "multas_transito" and bare in _LISTA_ONLY:
            part += ("; it has no date: the one of each fine is in v_multas_por_matricula (fecha_resolucion), the "
                     "totals and the dates that have lists in v_multas_totales")
        parts.append(part + f". Its columns: {', '.join(columns)}")
    if parts and len(parts) == len(names):           # none of the query's has it: does another view?
        owners = [name for name in _relations(conn) if name.startswith("v_") and name not in names
                  and bare in (row[1].lower() for row in conn.execute(f'pragma table_info("{name}")'))]
        if owners:
            owners.sort(key=lambda name: (name != "v_actos", name))
            mine = {row[1] for row in conn.execute(f'pragma table_info("{names[0]}")')}
            join = (f": join {owners[0]} x on x.resolucion_id = {names[0]}.resolucion_id, or select from {owners[0]}"
                    if "resolucion_id" in mine and "resolucion_id" in {row[1] for row in conn.execute(f'pragma table_info("{owners[0]}")')} else "")
            parts.insert(0, f"{bare} is a column of {', '.join(owners[:3])}{join}")
    return ". ".join(parts) if parts else None


_RESOLUCION_ONLY = frozenset(
    "numero fecha anio resumen source_url texto expediente departamento tema departamento_norm "
    "tema_norm firmante".split()
)


_LISTA_ONLY = frozenset("fecha fecha_resolucion anio anio_resolucion mes mes_resolucion numero source_url".split())


def _sql_error(exc: Exception, timeout_s: float, fts: bool = False, sql: str | None = None,
               conn=None, params=None) -> ToolError:
    message = str(exc)
    low = message.lower()
    if conn is not None:          # the statement is over: what follows are our own queries, for the hint
        conn.set_authorizer(None)
    values = params.values() if isinstance(params, dict) else (params or ())
    # where an FTS expression can be: the string literals of the statement and its text parameters
    text = " ".join([*re.findall(r"'((?:[^']|'')*)'", sql or ""),
                     *(value for value in values if isinstance(value, str))])
    if "interrupted" in low:
        return ToolError(
            "timeout", f"query stopped after {timeout_s:g} s",
            "make it cheaper: filter on fecha/departamento/tema, use resoluciones_fts MATCH "
            "instead of LIKE over texto, avoid unbounded recursion",
        )
    if any(word in low for word in ("prohibited", "not authorized", "no such table")) and any(
            name in (sql or "").lower() for name in HIDDEN_TABLES):
        return ToolError("not_allowed", message, "the supplier register itself is not open to queries: read actores.rut, "
                         "rut_fuente, rut_nombre and rut_estado")
    if "not authorized" in low or "authorization denied" in low or "prohibited" in low or "not allowed" in low or "readonly" in low or "read-only" in low \
            or "too many attached" in low:
        return ToolError("not_allowed", message, _SQL_HINT)
    if "one statement at a time" in low:
        return ToolError("multiple_statements", message, "send a single statement, without ';' in the middle")
    hint = None
    if "fts5: syntax error" in low:
        hint = _fts_hint(message, text)
        if hint == _FTS_NOT_HINT:
            hint += _fts_corrected([*re.findall(r"'((?:[^']|'')*)'", sql or ""), *(value for value in values if isinstance(value, str))])
    elif "fts5" in low or "unterminated string" in low or fts:
        hint = _FTS_SYNTAX_HINT
    elif "unable to use function match" in low:
        hint = _FTS_OR_HINT if _MATCH_OR_RE.search(sql or "") else _FTS_CONTEXT_HINT
    elif "ambiguous column name" in low:
        hint = _ambiguous_hint(conn, sql, message.split(":", 1)[-1].strip())
    elif "syntax error" in low or "incomplete input" in low:
        hint = _parentheses_hint(sql or "")
    elif "should come after" in low:           # 'ORDER BY clause should come after UNION ALL not before'
        hint = ("ORDER BY and LIMIT go once, after the last SELECT of a UNION, and apply to the whole. To order or cut each part, wrap "
                "it: select * from (select ... order by fecha desc limit 2) union all select * from (select ... limit 2)")
    elif "no such table" in low or "no such column" in low:
        hint = "call describe_schema for the exact table and column names (views are under `views`)"
        if "no such column" in low and fts and not sql:
            hint = _fts_column_hint("match", text, message.split(":", 1)[-1].strip()) or _FTS_SYNTAX_HINT
        elif "no such column" in low and sql:
            column = message.split(":", 1)[-1].strip()
            fts_column = _fts_column_hint(sql, text, column)
            if re.search(rf"(?<![\w.]){re.escape(column)}\s+match\b", sql, re.I):
                hint = _FTS_OPERAND_HINT
            elif fts_column:
                hint = fts_column
            elif conn is not None:
                try:
                    hint = _undefined_alias_hint(conn, sql, column) or _column_hint(conn, sql, column) or hint
                except sqlite3.Error:
                    pass
    return ToolError("sqlite_error", message, hint)


# ---------------------------------------------------------------- helpers

def _iso(value, name: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return dt.date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise ToolError("invalid_arguments", f"{name} must be an ISO date yyyy-mm-dd, got {value!r}") from None


def _limit(value, default: int, maximum: int) -> int:
    try:
        return max(1, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


def _merge_variants(pairs) -> list[tuple]:
    """Sum (label, count) pairs whose labels differ only in case/accents.

    The breakdowns are computed on the canonical columns (departamento_norm / tema_norm), so
    the labels arrive merged already; this only guards and sorts (by count, largest first).
    """
    merged: dict = {}
    for label, n in pairs:
        key = q.norm(label) if label is not None else None
        entry = merged.setdefault(key, [label, 0, 0])
        entry[1] += n
        if n > entry[2]:
            entry[0], entry[2] = label, n
    return sorted(((e[0], e[1]) for e in merged.values()), key=lambda item: (-item[1], str(item[0])))


def _has_vectors(conn) -> bool:
    return conn.execute("select exists(select 1 from chunks where embedding_model is not null)").fetchone()[0] == 1


def _filters(conn, departamento, tema, entity, date_from, date_to):
    q._prepare(conn)
    return q._filters(conn, departamento or None, tema or None, entity or None,
                      _iso(date_from, "date_from"), _iso(date_to, "date_to"))


def _applied(conn, departamento, tema, entity, date_from, date_to) -> dict:
    """The filters as they were understood, so the reader can see what was counted."""
    out: dict = {}
    if departamento:
        out["departamento"] = q._resolve_category(conn, "departamento", departamento)
    if tema:
        out["tema"] = q._resolve_category(conn, "tema", tema)
    if entity:
        out["entity"] = entity
    if date_from:
        out["date_from"] = date_from
    if date_to:
        out["date_to"] = date_to
    return out


def _resolve_resolucion(conn, numero_or_id) -> dict:
    text = str(numero_or_id).strip()
    found = q.find_resolucion(conn, text)
    if found:
        return found
    corto = re.fullmatch(r"(\d{1,3})(/\d\d)", text)
    if corto:                                     # '469/24' is stored as '0469/24'
        found = q.find_resolucion(conn, corto.group(1).zfill(4) + corto.group(2))
        if found:
            return found
    rows = conn.execute(
        "select id, numero, fecha, departamento, tema, resumen, expediente, source_url "
        "from resoluciones where expediente = ? order by fecha desc, id desc limit 10",
        (text,),
    ).fetchall()
    if len(rows) == 1:
        return dict(rows[0])
    if rows:
        raise ToolError(
            "ambiguous", f"{len(rows)} resolutions belong to expediente {text}",
            "call again with one of the ids", candidates=[dict(r) for r in rows],
        )
    if outside := _outside_coverage(conn, text):
        raise ToolError("not_found", f"no resolution {text!r}: it is {outside}",
                        "say that it is outside the loaded data, not that it does not exist")
    raise ToolError(
        "not_found", f"no resolution with numero, id or expediente {text!r}",
        "numero looks like '925/26/5110' or '5678/26'; use search_resoluciones to find it",
    )


def _outside_coverage(conn, numero: str) -> str | None:
    """'before the period covered (starts 2023-02-01)' for a number that is older than the first ones loaded, or after the last."""
    parts = re.fullmatch(r"(\d{1,5})/(\d\d)(/\d{4})?", numero)
    first, last = conn.execute("select min(fecha), max(fecha) from resoluciones").fetchone()
    if not parts or not first:
        return None
    year = (1900 if int(parts[2]) > 60 else 2000) + int(parts[2])
    if year > int(last[:4]):
        return f"after the period covered (ends {last})"
    before = year < int(first[:4])
    if year == int(first[:4]) and not first.endswith("-01-01"):      # each office numbers its acts from 1 every year
        suffix = f"/{parts[2]}{parts[3] or ''}"
        lowest = conn.execute(
            "select min(cast(substr(numero, 1, instr(numero, '/') - 1) as integer)) from resoluciones "
            "where numero like ? and substr(numero, instr(numero, '/')) = ?", (f"%{suffix}", suffix)).fetchone()[0]
        before = lowest is not None and int(parts[1]) < lowest
    return f"before the period covered (starts {first})" if before else None


_RUT_ONLY_RE = re.compile(r"(?:RUT\W*)?(?:\d\W?){12}", re.I)


def _resolve_rut(conn, rut) -> dict:
    """The entity that stands for the actor with this RUT (12 digits, any punctuation)."""
    digits = re.sub(r"\D", "", str(rut))
    if len(digits) != 12:
        raise ToolError("invalid_arguments", f"a RUT has 12 digits, got {rut!r}",
                        "pass the number as printed, e.g. '216605180015' or '21 660518 0015'")
    actors = q.actors_by_rut(conn, digits)
    if len(actors) > 1:
        raise ToolError("ambiguous", f"{len(actors)} actors carry RUT {digits} in the source",
                        "call again with actor_id", candidates=actors)
    if actors:
        entity = q.get_entity(conn, actors[0]["entity_id"] or actors[0]["actor_id"])
        if entity is not None:
            return entity
    row = conn.execute("select id from entities where tipo = 'rut' and valor_norm = ?", (digits,)).fetchone()
    if row is None:
        raise ToolError("not_found", f"no resolution loaded mentions RUT {digits}",
                        "search_resoluciones in keyword mode with the number in double quotes also finds "
                        "RUTs written with dots or spaces")
    return q.get_entity(conn, row[0])


def _resolve_entity(conn, entity_id, name, tipo=None, rut=None, actor_id=None) -> dict:
    if actor_id is not None:
        actor = q.get_actor(conn, int(actor_id))
        entity = q.get_entity(conn, actor["entity_id"] or actor["actor_id"]) if actor else None
        if entity is None:
            raise ToolError("not_found", f"no actor with id {actor_id}", "use find_entities: its rows carry actor_id")
        return entity
    if entity_id is not None:
        entity = q.get_entity(conn, int(entity_id))
        if entity is None:
            raise ToolError("not_found", f"no entity with id {entity_id}", "use find_entities")
        return entity
    if rut not in (None, ""):
        return _resolve_rut(conn, rut)
    if not name or not str(name).strip():
        raise ToolError("invalid_arguments", "give entity_id, actor_id, rut or name")
    if _RUT_ONLY_RE.fullmatch(str(name).strip()):
        return _resolve_rut(conn, name)
    matches = q.find_entities(conn, str(name), tipo=tipo, limit=15)
    if not matches:
        raise ToolError("not_found", f"no entity matching {name!r}",
                        "try fewer words, or search_resoluciones in keyword mode for the name")
    wanted = q.norm(name)
    exact = [
        m for m in matches
        if wanted in (m["valor_norm"], q.norm(m["nombre"]),
                      *(q.norm(v["nombre"]) for v in m.get("variantes", [])))
    ]
    if len({m.get("actor_id", ("e", m["id"])) for m in exact}) == 1:
        return q.get_entity(conn, exact[0]["id"]) or exact[0]
    if len(matches) == 1:
        return q.get_entity(conn, matches[0]["id"]) or matches[0]
    raise ToolError("ambiguous", f"{len(matches)}+ entities match {name!r}",
                    "call again with entity_id", candidates=matches)


def _actor_block(conn, entity: dict, actos_limit: int = 0, personal: bool = False) -> dict | None:
    actor = q.actor_of(conn, entity["id"])
    return q.actor_block(conn, actor, actos_limit=actos_limit, personal=personal) if actor else None


# ---------------------------------------------------------------- tools

def describe_schema(top_n: int = 25, *, db_path=None) -> dict:
    """Tables and views with their columns, row counts, category values and query-writing notes."""
    top_n = _limit(top_n, 25, 200)
    full = _full_schema(_db_path(db_path))
    return {**full, **{key: full[key][:top_n] for key in ("departamentos", "temas_top", "entity_roles")}}


def _full_schema(path: Path) -> dict:
    """describe_schema with the longest lists, cached. One caller computes it and the others wait."""
    is_public = _access.get().public
    with _schema_lock:
        # The sanitized copy never changes: a new one is another file.
        stat = path.stat() if is_public and path.exists() else None
        key = (str(path), (stat.st_ino, stat.st_mtime_ns) if stat else None)
        cached = _schema_cache.get(key)
        if cached and (is_public or time.monotonic() - cached[0] < SCHEMA_CACHE_SECONDS):
            return cached[1]
        result = _compute_schema(path, is_public)
        _schema_cache.clear()
        _schema_cache[key] = (time.monotonic(), result)
        return result


def _compute_schema(path: Path, is_public: bool) -> dict:
    top_n = 200
    conn = connect_ro(path)
    try:
        tables = {}
        names = [
            (row["name"], row["sql"] or "")
            for row in conn.execute(
                "select name, sql from sqlite_master where type = 'table' "
                "and name not like 'sqlite_%' order by name"
            )
        ]
        virtual = {name for name, sql in names if sql.lower().startswith("create virtual")}
        for name, _sql in names:
            if name in HIDDEN_TABLES or any(name.startswith(v + "_") for v in virtual):
                continue   # not readable, or shadow tables of FTS5 / vec0
            if is_public and name not in conn.allowed:
                continue
            columns = [
                f"{c['name']} {c['type']}".strip() + (" PK" if c["pk"] else "")
                for c in conn.execute(f'pragma table_info("{name}")')
            ]
            tables[name] = {
                "columns": columns,
                "rows": conn.execute(f'select count(*) from "{name}"').fetchone()[0],
            }
            if name in _TABLE_NOTES:
                tables[name]["about"] = _TABLE_NOTES[name]

        views = {}
        for (name,) in conn.execute("select name from sqlite_master where type = 'view' order by name").fetchall():
            if is_public and name.lower() not in conn.allowed:
                continue
            views[name] = {"columns": ", ".join(c["name"] for c in conn.execute(f'pragma table_info("{name}")'))}
            if name in _VIEW_NOTES:
                views[name]["about"] = _VIEW_NOTES[name]
        for name, other in _SAME_COLUMNS.items():          # a long list printed once
            if name in views and other in views and views[name]["columns"] == views[other]["columns"]:
                views[name]["columns"] = f"the same as {other}"

        def grouped(sql, params=()):
            return [{"value": row[0], "count": row[1]} for row in conn.execute(sql, params)]

        dates = conn.execute("select min(fecha), max(fecha), count(*) from resoluciones").fetchone()
        result = {
            "database": path.name if is_public else str(path),
            "resoluciones": {"count": dates[2], "fecha_min": dates[0], "fecha_max": dates[1]},
            "by_year": grouped(
                "select substr(fecha, 1, 4), count(*) from resoluciones group by 1 order by 1"
            ),
            "tables": tables,
            "views": views,
            "departamentos": [
                {"value": value, "count": n}
                for value, n in _merge_variants(
                    tuple(row) for row in conn.execute(
                        "select departamento_norm, count(*) from resoluciones group by 1"
                    )
                )[:top_n]
            ],
            "temas_total": conn.execute("select count(distinct tema_norm) from resoluciones").fetchone()[0],
            "temas_top": grouped(
                "select tema_norm, count(*) from resoluciones group by 1 order by 2 desc limit ?", (top_n,)
            ),
            "entity_tipos": grouped(
                "select tipo, count(*) from entities where tipo not like '\\_%' escape '\\' "
                "group by 1 order by 2 desc"
            ),
            "entity_roles": grouped(
                "select rol, count(*) from resolucion_entities where rol not like '\\_%' escape '\\' "
                "group by 1 order by 2 desc limit ?",
                (top_n,),
            ),
            "code_values": _code_values(conn),
            "semantic_index": {
                "embedded_chunks": conn.execute(
                    "select count(*) from chunks where embedding_model is not null"
                ).fetchone()[0],
                "resoluciones_embedded": conn.execute(
                    "select count(distinct resolucion_id) from chunks where embedding_model is not null"
                ).fetchone()[0],
            },
            "notes": _QUERY_NOTES,
        }
    finally:
        conn.close()
    return result


_schema_cache: dict = {}
_schema_lock = threading.Lock()

_CODE_VALUES_ABOUT = (
    "Every value stored in the code columns of the facts tables and views (most frequent first). They "
    "are literal codes: compare with = or in (...), exactly as written here (motivo = 'ruidos_molestos'), "
    "never through reso_norm() or upper() and never with spaces or accents."
)
# (key, where the column is, SQL returning value + count). subtipo is listed per tipo_acto below.
_CODE_VALUE_SPECS = (
    ("tipo_acto", "actos, v_actos, v_casos, v_decretos", "select tipo_acto, count(*) from actos group by 1"),
    ("etapa", "actos, v_actos; etapa_alcanzada in the per-case views has the same values",
     "select etapa, count(*) from actos group by 1"),
    ("resultado", "actos and every view with resultado", "select resultado, count(*) from actos group by 1"),
    ("efecto", "v_actos (permits, awards, exemptions: what the act does; reemplaza = annuls and grants anew, solicita = asks the Junta)",
     "select efecto, count(*) from actos group by 1"),
    ("confianza", "actos, v_actos and other views", "select confianza, count(*) from actos group by 1"),
    ("moneda", "actos and the views with monto", "select moneda, count(*) from actos group by 1"),
    ("tipo_modificacion", "acto_urbanismo, v_excepciones_urbanisticas, v_excepciones_altura",
     "select tipo_modificacion, count(*) from acto_urbanismo group by 1"),
    ("regimen_altura", "acto_urbanismo, v_excepciones_urbanisticas, v_excepciones_altura",
     "select regimen_altura, count(*) from acto_urbanismo group by 1"),
    ("categoria", "multas_transito, v_multas_por_matricula, v_multas_por_tipo, v_multas_ranking_*",
     "select categoria, count(*) from multas_transito group by 1"),
    ("banda_velocidad", "multas_transito, v_multas_por_matricula, v_multas_por_tipo (exceso_velocidad only)",
     "select banda_velocidad, count(*) from multas_transito group by 1"),
    ("regimen", "multas_transito, v_multas_por_matricula, v_multas_por_tipo",
     "select regimen, count(*) from multas_transito group by 1"),
    ("accion_clausura", "v_actos.accion where tipo_acto = 'clausura'",
     "select accion, count(*) from actos where tipo_acto = 'clausura' group by 1"),
    ("motivo_clausura", "v_actos.motivo where tipo_acto = 'clausura' (null: its closure is not loaded)",
     "select motivo, count(*) from actos where tipo_acto = 'clausura' group by 1"),
    ("accion_permiso_transporte", "v_actos.accion where tipo_acto = 'permiso_transporte' (subtipo = taxi | remise ...)",
     "select accion, count(*) from actos where tipo_acto = 'permiso_transporte' group by 1"),
    ("motivo_gasto_observado", "v_gasto_observado_motivos.motivo (one row per reiteration and ground; counts overlap)",
     "select motivo, count(*) from acto_motivos group by 1"),
)
_ACTOR_CODE_SPECS = (
    ("grupo", "v_actor_actos, v_actor_resumen, v_actor_resumen_anual",
     "select grupo, count(*) from v_actor_actos group by 1"),
    ("rol", "v_actor_actos, v_actor_resumen, acto_partes", "select rol, count(*) from acto_partes group by 1"),
    ("actor_tipo", "actores.tipo, actor_tipo in the views", "select tipo, count(*) from actores group by 1"),
)
_SUBTIPO_ALIASES = (
    "actos.subtipo / v_actos.subtipo, by tipo_acto. The views rename it: v_multas.motivo (multa), "
    "v_adjudicaciones.procedimiento (adjudicacion), v_recursos.tipo_recurso and v_peticiones.tipo_recurso "
    "(recurso), v_exoneraciones.tributo and v_exoneraciones_no_tributarias.concepto (exoneracion). "
    "null when the act has no subtype"
)


def _capped(pairs) -> list:
    """Values by count (largest first), nulls dropped, at most CODE_VALUES_MAX of them."""
    values = [value for value, _ in sorted(
        ((v, n) for v, n in pairs if v is not None), key=lambda item: (-item[1], str(item[0])))]
    if len(values) > CODE_VALUES_MAX:
        return [*values[:CODE_VALUES_MAX], f"... and {len(values) - CODE_VALUES_MAX} more"]
    return values


def _code_values(conn) -> dict:
    """Distinct values of the enumerated columns, so a model compares them literally."""
    out: dict = {"about": _CODE_VALUES_ABOUT}
    try:
        for key, where, sql in _CODE_VALUE_SPECS:
            try:
                values = _capped(tuple(row) for row in conn.execute(sql))
            except sqlite3.Error:        # a column of a later version of the facts
                continue
            if values:
                out[key] = {"in": where, "values": values}
        by_tipo: dict[str, list] = {}
        for tipo, subtipo, n in conn.execute(
                "select tipo_acto, subtipo, count(*) from actos where subtipo is not null group by 1, 2"):
            by_tipo.setdefault(tipo, []).append((subtipo, n))
        if by_tipo:
            out["subtipo"] = {"in": _SUBTIPO_ALIASES,
                              "by_tipo_acto": {tipo: _capped(pairs) for tipo, pairs in sorted(by_tipo.items())}}
        out["decision"] = {"in": "v_recursos, v_peticiones (derived from resultado)",
                           "values": ["rechazado", "acogido", "acogido_parcial", "otro"]}
        for key, where, sql in _ACTOR_CODE_SPECS:
            try:
                values = _capped(tuple(row) for row in conn.execute(sql))
            except sqlite3.Error:        # a database without the actor layer
                continue
            if values:
                out[key] = {"in": where, "values": values}
    except sqlite3.Error:        # a database without the facts tier
        pass
    return out

_TABLE_NOTES = {
    "resoluciones": "one row per resolution. fecha is ISO yyyy-mm-dd (approval date). texto is the full body (long: select substr(texto,1,500) or use snippet()). resumen is the one-line official summary. departamento_norm / tema_norm are the canonical categories (use them to group and filter); departamento / tema keep the source spelling.",
    "resoluciones_fts": "FTS5 index over numero, resumen, tema, texto; rowid = resoluciones.id.",
    "entities": "one row per distinct entity; (tipo, valor_norm) is unique. valor_norm is UPPERCASE without accents; nombre is the display form (nombre_norm: uppercase, no accents). posible_persona_fisica (organizacion rows): 1 = may be a sole proprietor.",
    "entities_fts": "trigram FTS5 index over entities.valor_norm and nombre_norm; rowid = entities.id. Substring search: where e.id in (select rowid from entities_fts where entities_fts match '\"CONSTRUCTORA\"') (3+ characters).",
    "entity_aliases": "variants of one person or organization: entity_id is an alias of canonical_id. An entity without a row is its own canonical. find_entities / entity_resolutions / related_entities already resolve through it.",
    "actores": "ACTORS, one row per real-world party (`reso aliases`): a company, public body, organization or natural person, whatever the spelling. tipo = empresa | organismo_publico | organizacion | persona_fisica; nombre = canonical name; rut when known (n_ruts > 1: several seen, rut is the most frequent); rut_fuente = texto (printed in a resolution) | registro (matched by name in the national supplier register: say so); rut_valido = 0: wrong check digit, as printed; rut_estado, rut_nombre = its status and official name in that register; n_variantes = name forms merged; posible_persona_fisica = 1 for persons and sole proprietors; nombre_ranking = nombre, or '(personas físicas)' for those. Query its acts through v_actor_actos / v_actor_resumen.",
    "actor_entities": "entity_id -> actor_id for every persona / organizacion entity and for the RUT entity of an actor (via = how it was linked). No C.I. entities.",
    "rut_revision": "RUTs and names that disagree with the register, for a person to check. Not facts to report.",
    "acto_partes": "the parties of each act. Read it through v_actor_actos.",
    "entity_extractions": "bookkeeping.",
    "resolucion_entities": "which resolution mentions which entity, with rol and a contexto snippet. One entity can have several roles: count(distinct resolucion_id).",
    "chunks": "text pieces of each resolution that were embedded (seq 0 = summary + opening).",
    "chunks_vec": "sqlite-vec table, rowid = chunks.id, column embedding float[384] cosine. Prefer search_resoluciones for semantic search.",
    "raw_documents": "crawl bookkeeping.",
    "pipeline_runs": "job telemetry.",
    "actos": "STRUCTURED FACTS, one row per resolution (rule-based, `reso facts`): tipo_acto (closed vocabulary: select tipo_acto, count(*) from actos group by 1), subtipo, etapa (proyecto_decreto | promulgacion | directa | delegada), resultado (see code_values), monto + moneda, beneficiario_nombre / beneficiario_entity_id, caso_clave, confianza (alta | media | baja). actos has NO numero / fecha / resumen / source_url: select from v_actos.",
    "acto_motivos": "read it through v_gasto_observado_motivos.",
    "acto_urbanismo": "read it through v_excepciones_urbanisticas.",
    "acto_expropiacion": "read it through v_expropiaciones.",
    "multas_matriculas": "read it through v_multas_top_matriculas.",
    "organos": "issuing office per numero suffix (actos.organo_emisor): 'INTENDENTE' for NNNN/YY, else the suffix code such as '1500'.",
    "multas_transito": "one row per traffic fine printed in the bulk fine lists. banda_velocidad is null in most rows up to 2024-02 (range not printed). No offence date, place, name or C.I. exists: the only date is the resolution's fecha.",
    "multas_transito_docs": "per fine list: rows parsed vs table lines vs highest row number (completo = 1: they agree).",
    "facts_meta": "internal bookkeeping of the facts tier.",
}

_PER_RES = "One row per resolution"
_PER_CASE = ("One row per case (caso_clave); numero_ultimo, resolucion_id_ultimo and source_url are "
             "the latest resolution of the case (cite that one), numeros lists them all")
_VIEW_NOTES = {
    "v_actos": f"{_PER_RES}: actos plus numero, fecha, resumen, source_url, tema_norm, departamento_norm. Use it instead of actos. accion = what a closure or transport-permit act does (tipo_acto = 'clausura': clausura | levantamiento ...; 'permiso_transporte': transferencia | formalizacion | revocacion ...); motivo = why (closure reason; fine motive; grounds of an observed expense joined with ','). Taxi or remise permits transferred: cuenta_como_transferencia = 1 (annulments and requests are 0). anula_y_otorga = 1: annuls one act and grants in the same one (else 0). conjunta = 1: one observed expense of several companies, INCLUDED in counts and totals, split by company in v_actor_actos. actor_clase (in every view with actor_tipo) = actor_tipo with sole proprietors apart as 'unipersonal'; actor_sigla = its short name, null if unknown: never make one up. modifica_a (also in v_adjudicaciones, v_actor_actos) = numero of the award or payment that the act amends or annuls: it states that money again, so count and sum with modifica_a is null. anio is an integer in every view. cita (last column of every view with a numero) = number, date and link, ready to copy.",
    "v_gasto_observado_motivos": "Why spending was observed: one row per reiteration and legal ground (motivo: tocaf_33 procedimiento, tocaf_13 ejercicio, tocaf_15 disponibilidad, constitucion_86, constitucion_211_ejecucion ...). select motivo, count(*) from v_gasto_observado_motivos group by 1. An act can state several, so the counts overlap; count(distinct resolucion_id) = acts. conjunta = 1: included, one expense of several companies (partes): the part of each is in v_actor_actos.monto.",
    "v_casos": f"{_PER_CASE}. fecha = fecha_fin, numero = numero_ultimo.",
    "v_decretos": "One row per decree case: project sent to the Junta and its promulgation (numero_proyecto / numero_promulgacion with their fecha_* and resolucion_id_*); source_url = the promulgation, else the project. Requests: count(numero_proyecto) = all, etapa_alcanzada = 'proyecto_decreto' = still pending. The latest: orden_reciente <= 5 (1 = newest of its etapa_alcanzada). cita_con_situacion = cita with its stage (situacion). decreto_discrepancia: the act prints different decree numbers.",
    "v_expropiaciones": "Expropriations, one row per case. tramite = designacion | modificacion | indemnizacion | desafectacion; padrones, destino. Parcels are counted in v_expropiaciones_padrones: count(distinct padron), never sum(n_padrones). Still at the Junta: tramite = 'designacion' and etapa_alcanzada = 'proyecto_decreto'.",
    "v_expropiaciones_padrones": "One row per case and parcel; a parcel designated twice has two.",
    "v_expropiaciones_destinos": "What parcels are expropriated for: one row per destino, largest first; padrones = all its parcels, to copy.",
    "v_excepciones_urbanisticas": f"Building-parameter departures. {_PER_CASE}. beneficiario = for whom, when the act names it; beneficiario_tipo = cooperativa | empresa | organismo_publico | organizacion | persona_fisica (not named) | null (not stated). precio_compensatorio_ui is an appraisal: what is paid is a_pagar_pct % of it, a_pagar_ui (less exoneracion_pct; a second concept included: its appraisal and share are precio_compensatorio_2_ui, a_pagar_pct_2). exoneracion_motivo = the grounds cited; notes = other departures, to count with aparta_retiro, aparta_fos, aparta_estacionamiento, sin_detalle (1 or 0).",
    "v_excepciones_altura": "The rows of v_excepciones_urbanisticas with supera_altura = 1; split by regimen_altura ('apartamiento' = departure from the rules | 'decreto_37912' = extra height the Alturas en Avenidas decree allows).",
    "v_exoneraciones": f"Exemptions from taxes and tasas. {_PER_CASE}. fecha = date of the latest resolution.",
    "v_exoneraciones_no_tributarias": "Exemptions from charges that are not tributes (concepto, also as tributo); same columns as v_exoneraciones.",
    "v_adjudicaciones": f"Awards. {_PER_RES}. monto = the whole act, also with several suppliers (n_adjudicatarios). The awards of one company: v_actor_actos with actor_rut, grupo = 'compras' and modifica_a is null.",
    "v_recursos": f"Appeals proper. {_PER_RES}; decision = rechazado | acogido | acogido_parcial | otro.",
    "v_peticiones": f"Administrative petitions (not appeals). {_PER_RES}.",
    "v_multas": f"Administrative fines (not traffic). {_PER_RES}. monto_ur is the total of the act (n_multas fines; null = none applied, or not stated). reaplica = 1: the act annuls or changes one fine and applies another, and is not counted as applied.",
    "v_acceso_informacion": "Access-to-information requests. One row per request: the key is caso_clave ('EXP:' + expediente); fecha, numero, resumen, source_url = its latest resolution. The subject is tema_pedido (resumen has only the file number; departamento is who answered).",
    "v_acceso_informacion_temas": "What the requests ask for: one row per tema_pedido, classes by keywords (say so).",
    "v_partes_por_tipo": "Who the acts of a kind are about, per tipo_acto and parte (actor_clase, or sin_parte = nobody linked). n_efectivos, n_partes_efectivas: only acts that grant or impose (prescriptions declared, fines applied).",
    "v_multas_por_matricula": "One row per traffic fine; fecha = fecha_resolucion, the only date. Filter matricula = 'ABC1234'. subcategoria splits cinturon_casco: casco, cinturon, menores, reflectivos.",
    "v_actor_actos": "One row per (actor, act): everything decided about a company, body, organization or person under any spelling. Filter actor_id (from find_entities) or actor_rut = '216605180015' (null for natural persons, in every view). Fines applied: tipo_acto = 'multa' and resultado = 'sanciona'. grupo = compras | pagos | gasto_observado | sanciones | exoneraciones | convenios | permisos | recursos | judicial | otros; rol = its capacity; monto in moneda (its part when an award has several suppliers). No personnel acts, no traffic fines.",
    "v_actor_actos_personal": "Personnel acts of a person, same columns as v_actor_actos with grupo = 'personal'. Sensitive, and not in the public copy.",
    "v_actor_resumen": "One row per actor, grupo, rol and moneda: n_actos, n_con_monto, total (in that moneda; null moneda = acts without amount), primera_fecha, ultima_fecha. For rankings group by actor_ranking within one grupo and one moneda, and say which actor_clase you left out. Fines: n_sanciones_aplicadas, total_sanciones_aplicadas with moneda = 'UR' (n_actos and total include drafts sent to the Junta).",
    "v_actor_resumen_anual": "v_actor_resumen per year (anio).",
    "v_ranking_gasto_observado": "THE ranking of who observed expenses were for, joint ones split by company. Filter criterio = 'monto' and a moneda (by total) or criterio = 'actos' (by n_actos). puesto_proveedor = place among companies and organizations (of n_proveedores): number only those rows. The rest have none: fila = organismo_publico | grupo (individuals, sole proprietors, '(sin identificar)': one line each). order by orden. n_proveedores_en_fila (= actores) is suppliers, not acts (n_actos). cita = largest act, citas = three.",
    "v_prescripciones_deuda": "Debts declared prescribed by kind (deuda), most acts first; they overlap: the total is actos_en_total.",
}

_SAME_COLUMNS = {"v_excepciones_altura": "v_excepciones_urbanisticas", "v_peticiones": "v_recursos"}

_QUERY_NOTES = [
    "Dates: resoluciones.fecha is text yyyy-mm-dd. Year = substr(fecha,1,4).",
    "departamento and tema are spelled inconsistently by the source. ALWAYS group and filter on departamento_norm / tema_norm: uppercase, no accents, near-duplicates merged (departamento_norm = 'ASESORIA JURIDICA', tema_norm = 'REITERACION DE GASTO'). reso_norm(text) uppercases and strips accents for anything else.",
    "Keyword search in SQL: select r.id, r.numero, r.fecha, snippet(resoluciones_fts, 3, '[', ']', ' … ', 24) from resoluciones_fts join resoluciones r on r.id = resoluciones_fts.rowid where resoluciones_fts match ? order by bm25(resoluciones_fts) limit 20. Never use LIKE over texto when MATCH can do it.",
    "FTS5 MATCH syntax: tokenizer unicode61 remove_diacritics, so case and accents do not matter ('exoneracion' finds 'Exoneración'). Words separated by spaces are AND-ed; OR and NOT must be uppercase; \"exact phrase\" in double quotes; prefix with * (exonera* finds exonerar, exoneración; there is no stemming, so use prefixes for plurals/conjugations, but obra* also finds the verb of 'obra en actuación': use obras or a phrase); NEAR(altura excepcion, 15) for proximity; restrict to a column with resumen: term or {resumen tema}: term. Tokens with punctuation (925/26, 2026-0513-98-000166) must go inside double quotes.",
    "MATCH rule 1: always write `resoluciones_fts match`, never an alias or a column.",
    "MATCH rule 2: MATCH only in the WHERE of a query selecting FROM resoluciones_fts, never in the SELECT list or a CASE. For several conditions use one subquery per condition: select sum(r.id in (select rowid from resoluciones_fts where resoluciones_fts match 'multa')) as multa, sum(r.id in (select rowid from resoluciones_fts where resoluciones_fts match 'clausura')) as clausura from resoluciones r where r.fecha >= '2026-01-01'.",
    "MATCH rule 3: resoluciones_fts and resoluciones share column names (numero, resumen, tema, texto): when joining them qualify every column, r.resumen not resumen.",
    "Joins: join on resolucion_id = resoluciones.id, never on numero (not unique; views count exact copies once). Every per-resolution view carries resolucion_id; per-case views carry resolucion_id_ultimo.",
    "Entities: join resolucion_entities re on re.resolucion_id = r.id join entities e on e.id = re.entity_id. Match names on e.valor_norm (uppercase, no accents), e.g. e.tipo = 'organizacion' and e.valor_norm like '%CONSTRUCTORA%'. One person or company can be several entities: group on actor_id (actor_entities), or use the entity tools, which do it.",
    "Natural persons among suppliers and beneficiaries: many 'empresas' are a person's own name with a RUT. posible_persona_fisica = 1 marks them everywhere. In a ranking never name them: actor_ranking has the single label '(personas físicas)' for all. Name one only when the user asked about them.",
    "Actors and rankings: one company appears under several spellings (Difer SRL, DIFER S.R.L.), so NEVER group on beneficiario_nombre / empresa / infractor: group on actor_ranking (or actor_id). Observed spending: v_ranking_gasto_observado. Other amounts, one currency at a time: sum(total) from v_actor_resumen where grupo = 'compras' and moneda = 'UYU' group by actor_ranking. Everything about one company or RUT: entity_resolutions(rut = ...). actor_id null = not linked, never 'no company': say how many were left out.",
    "Entity tipos: persona, organizacion, unidad (a municipal office), expediente, resolucion, norma (law/decree/article), ci, rut, padron (land parcel), matricula (vehicle plate; not in the public copy), monto (amount, valor_norm like 'UYU 129777.30' / 'USD 1500.00' / 'UR 40.00'), licitacion (tender).",
    "rol in resolucion_entities: 'propio' marks the resolution's own numero / expediente (and the Intendencia's own RUT), i.e. a self-reference: exclude rol = 'propio' when asking 'what cites X' or 'what is related to X'. Other roles: 'cita' (cited resolutions, expedientes, norms), 'funcionario', 'ciudadano', 'pasante', 'firmante', 'nomina' (row of a staff table), 'proveedor' (supplier / awarded company), '' when unknown. Roles starting with '_' are internal.",
    "Entities come from conservative rules (high precision, incomplete recall): a company or person may be mentioned in texto without having an entity row. For 'how many resolutions mention X' check FTS as well ('\"nombre apellido\"').",
    "Counts are only as complete as the crawl: check resoluciones.fecha_min / fecha_max and by_year before stating that something covers 'the last N years'.",
    "Counting acts ('how many exemptions / awards / appeals / height exceptions'): use the structured facts, not keyword counts: v_actos and the view of that kind of act (see `views`).",
    "caso_clave groups the resolutions of one case: a decree project sent to the Junta Departamental and its later promulgation share it (same expediente), so count(distinct caso_clave) or the per-case views count each case once, and count(*) over actos twice. etapa_alcanzada = 'proyecto_decreto' means not yet promulgated within the crawled dates.",
    "actos is rule-based: tipo_acto = 'otros' and confianza <> 'alta' mark what the rules could not settle.",
    "Traffic fines by plate: select * from v_multas_por_matricula where matricula = 'ABC1234' (uppercase, no spaces or dashes) returns every fine. Rankings: the other v_multas_* views. Their dates are when the list was approved, never that of the offence, which is not published; monto_ur is null for categoria 'patente_deuda'. regimen is 'transito' for offences against the traffic ordinance and 'sucive_patente' for those unpaid-patente fines, the largest group: report the two apart. Never join plates to person names or C.I.",
    "Cite a resolution by copying the cita of its row (or of `citas` in the result), character for character: never build a link.",
    "sql_query limits: one read-only statement, about 10 s, 200 rows by default, cells cut at 2000 chars. Aggregate in SQL instead of fetching rows to count them. A grouped result carries totales_de_la_consulta (subtotales_de_la_consulta per key, each of the whole query; subtotales_cruzados per pair): quote those, never add groups by hand.",
]


def search_resoluciones(query: str = "", mode: str = "hybrid", departamento: str | None = None,
                        tema: str | None = None, entity: str | None = None,
                        date_from: str | None = None, date_to: str | None = None,
                        limit: int = 10, *, db_path=None, embedder=None) -> dict:
    """Ranked resolutions for a topic. See TOOLS."""
    if mode not in q.MODES:
        raise ToolError("invalid_arguments", f"mode must be one of {list(q.MODES)}")
    limit = _limit(limit, 10, SEARCH_MAX_LIMIT)
    query = (query or "").strip()
    conn = connect_ro(db_path)
    try:
        date_from, date_to = _iso(date_from, "date_from"), _iso(date_to, "date_to")
        notes: list[str] = []
        if not query:
            where, params = _filters(conn, departamento, tema, entity, date_from, date_to)
            rows = [] if where == "0" else conn.execute(
                "select r.id, r.numero, r.fecha, r.departamento, r.tema, r.resumen, r.source_url "
                "from resoluciones r " + (f"where {where} " if where else "")
                + "order by r.fecha desc, r.id desc limit ?",
                [*params, limit],
            ).fetchall()
            results = [dict(row) for row in rows]
            mode = "filter"
            notes.append("no query text: newest resolutions matching the filters")
        else:
            if mode != "keyword" and not _has_vectors(conn):
                notes.append("nothing is embedded yet: semantic search is unavailable, results are keyword-only")
            found = q.search(
                conn, query, departamento=departamento or None, tema=tema or None,
                entity=entity or None, date_from=date_from, date_to=date_to, limit=limit,
                mode=mode, embedder=embedder,
            )
            results = [r.to_dict() for r in found]
        out = {
            "query": query, "mode": mode,
            "filters": _applied(conn, departamento, tema, entity, date_from, date_to),
            "count": len(results), "results": results,
        }
        if len(results) == limit:
            notes.append(
                f"showing the top {limit}; this is a ranked list, not a total. "
                "Use count_resoluciones for how many match"
            )
        if notes:
            out["notes"] = notes
        return out
    finally:
        conn.close()


def _breakdowns(rows, top_n: int) -> dict:
    """rows: (year, departamento, tema, n)."""
    by_year: dict = {}
    by_depto: dict = {}
    by_tema: dict = {}
    total = 0
    for year, depto, tema, n in rows:
        total += n
        by_year[year] = by_year.get(year, 0) + n
        by_depto[depto] = by_depto.get(depto, 0) + n
        key = (q.norm(depto) if depto is not None else None, tema)
        by_tema[key] = by_tema.get(key, 0) + n
    deptos = _merge_variants(by_depto.items())
    shown = {(q.norm(d) if d is not None else None): d for d, _ in deptos}
    temas = sorted(
        (((shown[key[0]], key[1]), n) for key, n in by_tema.items()),
        key=lambda item: (-item[1], str(item[0])),
    )
    out = {
        "total": total,
        "by_year": [{"year": y, "count": n} for y, n in sorted(by_year.items(), key=lambda i: str(i[0]))],
        "by_departamento": [{"departamento": d, "count": n} for d, n in deptos[:top_n]],
        "by_tema": [{"departamento": d, "tema": t, "count": n} for (d, t), n in temas[:top_n]],
    }
    if len(temas) > top_n:
        out["by_tema_truncated"] = f"top {top_n} of {len(temas)} temas"
    if len(deptos) > top_n:
        out["by_departamento_truncated"] = f"top {top_n} of {len(deptos)} departamentos"
    return out


def _knn_candidates(conn, blob: bytes, where: str, params: list, min_similarity: float):
    """Best chunk per resolution among the KNN_MAX_K nearest chunks, or None if that is not enough.

    sqlite-vec's KNN is several times faster than computing every distance in SQL. When the
    farthest of the k neighbours is already below the threshold (or k covers every chunk),
    no chunk at or above the threshold was left out, so the count is the same as a full scan.
    """
    total = conn.execute("select count(*) from chunks_vec").fetchone()[0]
    k = min(q.KNN_MAX_K, total)
    if not k:
        return []
    rows = conn.execute(
        "with knn as (select rowid, distance from chunks_vec where embedding match ? and k = ?) "
        "select r.id as id, r.fecha as fecha, r.departamento_norm as departamento, r.tema_norm as tema, "
        "r.numero as numero, r.resumen as resumen, 1.0 - knn.distance as sim, "
        + (f"({where})" if where else "1") + " as pass "
        "from knn join chunks c on c.id = knn.rowid join resoluciones r on r.id = c.resolucion_id "
        "order by knn.distance",
        [blob, k, *params],
    ).fetchall()
    if k < total and (not rows or rows[-1]["sim"] is None or rows[-1]["sim"] >= min_similarity):
        return None
    best: dict[int, sqlite3.Row] = {}
    for row in rows:
        if row["pass"] and row["sim"] is not None and row["sim"] >= min_similarity:
            best.setdefault(row["id"], row)
    return list(best.values())


def _semantic_count(conn, query, where, params, min_similarity, top_n, embedder) -> dict:
    """Resolutions whose best chunk is at least min_similarity close to the query (full scan)."""
    embedder = embedder or embedder_mod.get_embedder()
    vector = embedder.embed([query.lower()])[0]      # lowercase, as the passages (jobs/embed.py) and search
    if not vector.any():
        return {**_breakdowns([], top_n), "sample": [], "by_min_similarity": []}
    blob = sqlite_vec.serialize_float32(vector.tolist())
    floor = min(min_similarity, SIMILARITY_STEPS[0])
    rows = _knn_candidates(conn, blob, where, params, min_similarity)
    if rows is not None:
        floor = min_similarity     # the shortcut is only complete down to the threshold asked
    else:
        rows = conn.execute(
            "select id, fecha, departamento, tema, numero, resumen, 1.0 - d as sim from ("
            " select r.id as id, r.fecha as fecha, r.departamento_norm as departamento, r.tema_norm as tema,"
            " r.numero as numero, r.resumen as resumen,"
            " min(vec_distance_cosine(v.embedding, ?)) as d"
            " from chunks c join chunks_vec v on v.rowid = c.id"
            " join resoluciones r on r.id = c.resolucion_id "
            + (f"where {where} " if where else "")
            + "group by r.id) where d is not null and 1.0 - d >= ? order by d",
            [blob, *params, floor],
        ).fetchall()
    kept = [row for row in rows if row["sim"] >= min_similarity]
    grouped: dict = {}
    for row in kept:
        key = ((row["fecha"] or "")[:4] or None, row["departamento"], row["tema"])
        grouped[key] = grouped.get(key, 0) + 1
    out = _breakdowns([(*key, n) for key, n in grouped.items()], top_n)
    out["by_min_similarity"] = [
        {"min_similarity": step, "count": sum(1 for row in rows if row["sim"] >= step)}
        for step in sorted({*SIMILARITY_STEPS, min_similarity}) if step >= floor
    ]
    out["sample"] = [
        {"id": row["id"], "numero": row["numero"], "fecha": row["fecha"],
         "resumen": row["resumen"], "similarity": round(row["sim"], 4)}
        for row in kept[:5]
    ]
    if kept:
        out["weakest_counted"] = [
            {"id": row["id"], "numero": row["numero"], "resumen": row["resumen"],
             "similarity": round(row["sim"], 4)}
            for row in kept[-3:]
        ]
    for row in (*out["sample"], *out.get("weakest_counted", ())):
        row["source_url"] = conn.execute("select source_url from resoluciones where id = ?", (row["id"],)).fetchone()[0]
    return out


PHRASES_MAX = 8


def _or_parts(expr: str) -> list[str]:
    """The pieces of an FTS5 expression joined by its outer ORs; [] when there are none. `column:(a OR b)` counts too."""
    prefix, inner = "", expr.strip()
    while found := re.fullmatch(r"((?:\{[\w ]+\}|\w+)\s*:\s*)?\((.*)\)", inner, re.S):
        depth, flat = 0, re.sub(r'"[^"]*"?', lambda m: " " * len(m[0]), found[2])
        for char in flat:
            depth += (char == "(") - (char == ")")
            if depth < 0:
                break
        if depth or prefix and found[1]:          # '(a) OR (b)'
            break
        prefix, inner = prefix or found[1] or "", found[2].strip()
    parts, depth, start = [], 0, 0
    flat = re.sub(r'"[^"]*"?', lambda m: '"' * len(m[0]), inner)
    for found in re.finditer(r"[()]|(?<!\w)OR(?!\w)", flat):
        if found[0] == "OR":
            if depth == 0:
                parts.append(inner[start:found.start()].strip())
                start = found.end()
        else:
            depth += 1 if found[0] == "(" else -1
    parts.append(inner[start:].strip())
    if len(parts) < 2 or not all(parts):
        return []
    return [f"{prefix}({part})" if prefix else part for part in parts]


def _per_phrase(conn, expr: str, cond: str, args: list) -> list[dict] | None:
    """How many resolutions each alternative of `a OR b OR c` has by itself."""
    parts = _or_parts(expr)
    if not parts or len(parts) > PHRASES_MAX:
        return None
    try:
        return [{"frase": part, "count": conn.execute(f"select count(*) from resoluciones r {cond}", [part, *args]).fetchone()[0]} for part in parts]
    except sqlite3.Error:            # an extra: the count stands without it
        return None


def count_resoluciones(query: str = "", mode: str = "keyword", match: str = "all",
                       departamento: str | None = None, tema: str | None = None,
                       entity: str | None = None, date_from: str | None = None,
                       date_to: str | None = None, min_similarity: float = DEFAULT_MIN_SIMILARITY,
                       top_n: int = 20, *, db_path=None, embedder=None) -> dict:
    """How many resolutions match, with breakdowns. See TOOLS."""
    if mode not in ("keyword", "semantic"):
        raise ToolError("invalid_arguments", "mode must be 'keyword' or 'semantic'",
                        "hybrid ranking has no meaningful count: count keywords exactly or use 'semantic' for an estimate")
    if match not in ("all", "any", "raw"):
        raise ToolError("invalid_arguments", "match must be 'all', 'any' or 'raw'")
    top_n = _limit(top_n, 20, 200)
    query = (query or "").strip()
    try:
        min_similarity = min(max(float(min_similarity), 0.0), 1.0)
    except (TypeError, ValueError):
        raise ToolError("invalid_arguments", "min_similarity must be a number between 0 and 1") from None
    conn = connect_ro(db_path)
    try:
        date_from, date_to = _iso(date_from, "date_from"), _iso(date_to, "date_to")
        where, params = _filters(conn, departamento, tema, entity, date_from, date_to)
        coverage = conn.execute("select min(fecha), max(fecha), count(*) from resoluciones").fetchone()
        base = {
            "query": query,
            "filters": _applied(conn, departamento, tema, entity, date_from, date_to),
            "corpus": {"resoluciones": coverage[2], "fecha_min": coverage[0], "fecha_max": coverage[1]},
        }
        if where == "0":
            return {**base, "count_kind": "exact", **_breakdowns([], top_n), "sample": [],
                    "meaning": "a filter (departamento, tema or entity) matches nothing in the database, so the count is 0. Check the spelling with list_topics / find_entities."}

        if query and mode == "semantic":
            if not _has_vectors(conn):
                raise ToolError("unavailable", "nothing is embedded yet, a semantic count is not possible",
                                "use mode 'keyword', or run `reso embed`")
            embedded = conn.execute(
                "select count(distinct resolucion_id) from chunks where embedding_model is not null"
            ).fetchone()[0]
            out = _semantic_count(conn, query, where, params, min_similarity, top_n, embedder)
            return {
                **base, "mode": "semantic", "count_kind": "approximate",
                "min_similarity": min_similarity, **out,
                "meaning": (
                    f"ESTIMATE, not an exact count: {out['total']} resolutions have a passage whose "
                    f"embedding has cosine similarity >= {min_similarity:g} with the query. The number "
                    "moves a lot with the threshold (see by_min_similarity) and includes passages that "
                    "are merely about a similar subject. Report it as 'roughly' / 'on the order of', "
                    "look at sample and weakest_counted to judge the threshold, and prefer a keyword "
                    f"count for anything that will be quoted. Covers the {embedded} embedded resolutions "
                    f"of {coverage[2]}."
                ),
            }

        clauses, args = ([where], list(params)) if where else ([], [])
        expr = None
        if query:
            expr = query if match == "raw" else q.fts_query(query, strict=(match == "all"))
            if not expr:
                raise ToolError("invalid_arguments", f"nothing searchable in query {query!r}")
            clauses.insert(0, "r.id in (select rowid from resoluciones_fts where resoluciones_fts match ?)")
            args.insert(0, expr)
        cond = ("where " + " and ".join(clauses)) if clauses else ""
        try:
            rows = conn.execute(
                "select substr(r.fecha, 1, 4), r.departamento_norm, r.tema_norm, count(*) "
                f"from resoluciones r {cond} group by 1, 2, 3",
                args,
            ).fetchall()
            sample = conn.execute(
                "select r.id, r.numero, r.fecha, r.resumen, r.source_url "
                f"from resoluciones r {cond} order by r.fecha desc, r.id desc limit 5",
                args,
            ).fetchall()
        except sqlite3.OperationalError as exc:
            if expr is not None and match == "raw":
                raise _sql_error(exc, SQL_TIMEOUT_SECONDS, fts=True, params=[expr]) from None
            raise
        out = _breakdowns([tuple(row) for row in rows], top_n)
        if expr is None:
            meaning = f"EXACT count of resolutions in the database matching the filters: {out['total']}."
        else:
            how = {"all": "every one of the query terms", "any": "at least one of the query terms",
                   "raw": "the FTS5 expression"}[match]
            meaning = (
                f"EXACT count of resolutions whose text (numero, resumen, tema or body) contains {how} "
                f"(fts_match shows the expression; words are matched as prefixes, ignoring case and "
                f"accents): {out['total']}. It counts wording, not meaning: resolutions that express the "
                "idea with other words are not included, and a document that only mentions the terms in "
                "passing is. Try synonyms with match 'raw' (a OR b), and read the sample before reporting."
            )
        meaning += f" The database holds {coverage[2]} resolutions dated {coverage[0]} to {coverage[1]}; nothing outside that range is counted."
        result = {**base, "mode": "keyword" if expr else "filter", "count_kind": "exact"}
        if expr:
            result["match"] = match
            result["fts_match"] = expr
            if por_frase := _per_phrase(conn, expr, cond, args[1:]) if match in ("raw", "any") else None:
                result["por_frase"] = por_frase
                meaning += (f" The total {out['total']} is of ANY of these {len(por_frase)} phrases together: the figure of one phrase alone is in "
                            "por_frase (they overlap, never add them).")
        return {**result, **out, "sample": [dict(row) for row in sample], "meaning": meaning}
    finally:
        conn.close()


def _link(conn, numero: str) -> dict | None:
    """Date and link of a cited resolution, when it is loaded and its number is of one only."""
    padded = numero.zfill(7) if re.fullmatch(r"\d{1,4}/\d\d", numero) else numero       # '469/24' is stored as '0469/24'
    rows = conn.execute("select fecha, source_url from resoluciones where numero in (?, ?) limit 2", (numero, padded)).fetchall()
    return dict(rows[0]) if len(rows) == 1 else None


def _hechos(conn, resolucion_id: int) -> dict | None:
    """What the facts tier knows of one resolution, in columns: the figures that its text gives far down."""
    def one(sql: str, *params) -> dict:
        row = conn.execute(sql, params).fetchone()
        return {k: v for k, v in dict(row).items() if v is not None} if row else {}

    try:
        out = one("select a.tipo_acto, a.subtipo, a.etapa, a.resultado, a.efecto, a.accion, a.motivo, a.monto, a.moneda, a.licitacion, "
                  "a.n_multas, a.decreto_numero, a.resolucion_origen, m.numero as modifica_a, a.caso_clave "
                  "from actos a left join resoluciones m on m.id = a.modifica_id where a.resolucion_id = ?", resolucion_id)
        if not out:
            return None
        for column in ("resolucion_origen", "modifica_a"):
            if out.get(column) and (link := _link(conn, out[column])):
                out[f"{column}_url"] = link["source_url"]
        partes = [{k: v for k, v in dict(row).items() if v is not None} for row in conn.execute(
            "select ap.rol, ac.nombre, case when ac.posible_persona_fisica = 0 then ac.rut end as rut, ac.posible_persona_fisica, "
            "ap.monto, ap.moneda from acto_partes ap join actor_entities ae on ae.entity_id = ap.entity_id "
            "join actores ac on ac.actor_id = ae.actor_id where ap.resolucion_id = ? order by ap.principal desc, ap.monto desc",
            (resolucion_id,))]
        if partes:
            out["partes"] = partes
        caso = [dict(row) for row in conn.execute(
            "select r.numero, r.fecha, a.etapa, a.resultado, r.source_url from actos a join resoluciones r on r.id = a.resolucion_id "
            "where a.caso_clave = ? and a.duplicado_de is null order by r.fecha, r.id limit 20", (out["caso_clave"],))]
        if len(caso) > 1:
            out["caso"] = caso          # the project, its promulgation and what came later
        urbanismo = one(
            "select etapa_alcanzada, tipo_modificacion, padrones, altura_reglamentaria_m, altura_propuesta_m, niveles, precio_compensatorio_ui, "
            "a_pagar_pct, precio_compensatorio_2_ui, a_pagar_pct_2, exoneracion_pct, a_pagar_ui from v_excepciones_urbanisticas where caso_clave = ?",
            out["caso_clave"])
        if urbanismo:
            partes_ui = [round(urbanismo[precio] * urbanismo[pct] / 100, 2) for precio, pct in (
                ("precio_compensatorio_ui", "a_pagar_pct"), ("precio_compensatorio_2_ui", "a_pagar_pct_2"))
                if urbanismo.get(precio) is not None and urbanismo.get(pct) is not None]
            if len(partes_ui) > 1:
                urbanismo["componentes_a_pagar_ui"] = partes_ui          # before exoneracion_pct
            out["urbanismo"] = urbanismo
        expropiacion = one("select etapa_alcanzada, tramite, destino, n_padrones, padrones from v_expropiaciones where caso_clave = ?",
                           out["caso_clave"])
        if expropiacion:
            out["expropiacion"] = expropiacion
        return out
    except sqlite3.OperationalError as exc:          # `reso facts` has not run, or not since these columns were added
        if "no such" not in str(exc):
            raise
        return None


def get_resolucion(numero_or_id, max_chars: int = 6000, *, db_path=None) -> dict:
    """Full record of one resolution. See TOOLS."""
    max_chars = _limit(max_chars, 6000, 200_000)
    conn = connect_ro(db_path)
    try:
        found = _resolve_resolucion(conn, numero_or_id)
        row = conn.execute(
            "select id, numero, expediente, departamento, tema, fecha, resumen, firmante, "
            "source_url, texto from resoluciones where id = ?",
            (found["id"],),
        ).fetchone()
        out = dict(row)
        texto = out.pop("texto") or ""
        hechos = _hechos(conn, out["id"])
        if hechos:
            out["hechos"] = hechos
        out["texto"] = texto
        out["texto_chars"] = len(texto)
        out["texto_truncated"] = len(texto) > max_chars
        if out["texto_truncated"]:
            out["texto"] = texto[:max_chars] + f" … [+{len(texto) - max_chars} chars; raise max_chars to read on]"
        entities: dict[str, list] = {}
        for e in conn.execute(
            "select e.id, e.tipo, e.nombre, e.valor_norm, group_concat(distinct re.rol) as roles "
            "from resolucion_entities re join entities e on e.id = re.entity_id "
            "where re.resolucion_id = ? and e.tipo not like '\\_%' escape '\\' "
            "group by e.id order by e.tipo, e.nombre",
            (found["id"],),
        ).fetchall():
            roles = [rol for rol in (e["roles"] or "").split(",") if rol]
            item = {"id": e["id"], "nombre": e["nombre"], "roles": roles}
            if e["tipo"] == "resolucion" and "propio" not in roles and (link := _link(conn, e["valor_norm"])):
                item.update(link)
            entities.setdefault(e["tipo"], []).append(item)
        out["entities"] = entities
        same = conn.execute(
            "select count(*) from resoluciones where numero = ? and id <> ?", (out["numero"], out["id"])
        ).fetchone()[0] if out["numero"] else 0
        if same:
            out["note"] = f"{same} other resolution(s) share numero {out['numero']}; this is the newest"
        return out
    finally:
        conn.close()


_PLATE_TEXT_RE = re.compile(r"[A-Za-z]{3}[ -]?\d{3,4}")


def find_entities(text: str, tipo: str | None = None, limit: int = 20, *, db_path=None) -> dict:
    """Entities by name. See TOOLS."""
    limit = _limit(limit, 20, 100)
    if not text or not str(text).strip():
        raise ToolError("invalid_arguments", "text is required")
    conn = connect_ro(db_path)
    try:
        rows = q.find_entities(conn, str(text), tipo=tipo or None, limit=limit)
        out = {"text": text, "tipo": tipo or None, "count": len(rows), "entities": rows}
        if _access.get().public and (tipo == "matricula" or not rows and _PLATE_TEXT_RE.fullmatch(str(text).strip())):
            out["note"] = ("plates are not entities here. The fines of one plate: select * from v_multas_por_matricula "
                           "where matricula = 'ABC1234'; in every other text the plates are masked")
        return out
    finally:
        conn.close()


def entity_resolutions(entity_id: int | None = None, name: str | None = None,
                       limit: int = 30, rut: str | None = None, actor_id: int | None = None,
                       incluir_personal: bool = False, *, db_path=None) -> dict:
    """Resolutions mentioning an entity, and the summary of its actor. See TOOLS."""
    limit = _limit(limit, 30, 200)
    conn = connect_ro(db_path)
    try:
        entity = _resolve_entity(conn, entity_id, name, rut=rut, actor_id=actor_id)
        rows = q.entity_resolutions(conn, entity["id"], limit=limit)
        for row in rows:
            row.pop("rol", None)
        out = {"entity": entity, "total": entity["resoluciones"], "returned": len(rows),
               "truncated": entity["resoluciones"] > len(rows), "resoluciones": rows}
        personal = bool(incluir_personal) and not _access.get().public
        actor = _actor_block(conn, entity, actos_limit=limit, personal=personal)
        if actor is not None:
            out["actor"] = actor
        if incluir_personal and not personal:
            out["note"] = ("incluir_personal is ignored here: the personnel acts of a person (designations, leave, "
                           "disciplinary files) are not listed. Do not rebuild that list from `resoluciones`")
        return out
    finally:
        conn.close()


def related_entities(entity_id: int | None = None, name: str | None = None,
                     limit: int = 20, rut: str | None = None, actor_id: int | None = None,
                     *, db_path=None) -> dict:
    """Entities co-mentioned with one. See TOOLS."""
    limit = _limit(limit, 20, 100)
    conn = connect_ro(db_path)
    try:
        entity = _resolve_entity(conn, entity_id, name, rut=rut, actor_id=actor_id)
        rows = q.related_entities(conn, entity["id"], limit=limit)
        out = {"entity": entity, "count": len(rows), "related": rows}
        actor = _actor_block(conn, entity)
        if actor is not None:
            out["actor"] = actor
        return out
    finally:
        conn.close()


def related_resolutions(numero_or_id, limit: int = 10, *, db_path=None) -> dict:
    """Resolutions related to one, with reasons. See TOOLS."""
    limit = _limit(limit, 10, 50)
    conn = connect_ro(db_path)
    try:
        source = _resolve_resolucion(conn, numero_or_id)
        rows = q.related_resolutions(conn, source["id"], limit=limit)
        for row in rows:
            row["why"]["shared_entities"] = [
                e for e in row["why"]["shared_entities"] if not e["tipo"].startswith("_")
            ][:8]
        return {"resolucion": source, "count": len(rows), "related": rows}
    finally:
        conn.close()


def list_topics(departamento: str | None = None, limit: int = 200, *, db_path=None) -> dict:
    """Departamento / tema catalogue with counts. See TOOLS."""
    limit = _limit(limit, 200, 2000)
    conn = connect_ro(db_path)
    try:
        rows = q.topics(conn, departamento=departamento or None)
        totals: dict = {}
        for row in rows:
            totals[row["departamento"]] = totals.get(row["departamento"], 0) + row["resoluciones"]
        ranked = sorted(rows, key=lambda r: -r["resoluciones"])[:limit] if len(rows) > limit else rows
        out = {
            "departamentos": [
                {"departamento": d, "resoluciones": n} for d, n in _merge_variants(totals.items())
            ],
            "temas_total": len(rows),
            "temas": ranked,
        }
        if len(rows) > limit:
            out["truncated"] = f"the {limit} largest of {len(rows)} temas; pass departamento to narrow"
        return out
    finally:
        conn.close()


# ---------------------------------------------------------------- registry

@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    parameters: dict          # JSON schema (type object)
    fn: Callable[..., dict]


def _obj(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [],
            "additionalProperties": False}


_P_DEPTO = {"type": "string", "description": "Departamento, exact or part of the name, case/accents ignored (e.g. 'movilidad', 'desarrollo urbano')."}
_P_TEMA = {"type": "string", "description": "Tema (the source's sub-category), exact or part of the name, case/accents ignored (e.g. 'licitaciones')."}
_P_ENTITY = {"type": "string", "description": "Only resolutions mentioning an entity whose name contains all these words (person, company, office, expediente, padrón, norm...)."}
_P_FROM = {"type": "string", "description": "Earliest fecha, ISO yyyy-mm-dd, inclusive."}
_P_TO = {"type": "string", "description": "Latest fecha, ISO yyyy-mm-dd, inclusive."}
_P_ENTITY_ID = {"type": "integer", "description": "Entity id from find_entities (preferred)."}
_P_ENTITY_NAME = {"type": "string", "description": "Entity name, used when entity_id is not given. If several entities match, the candidates are returned so you can pick an id."}
_P_RUT = {"type": "string", "description": "RUT of a company (12 digits, any punctuation), instead of entity_id or name."}
_P_ACTOR_ID = {"type": "integer", "description": "actor_id from find_entities or the v_actor_* views, instead of entity_id."}
_P_NUMERO = {"type": "string", "description": "Resolution numero ('925/26/5110', '5678/26'), internal id (digits) or expediente ('2026-1071-98-000293')."}

TOOLS: list[Tool] = [
    Tool(
        "describe_schema",
        "Call this first in a session. Describes the local database of resolutions of the "
        "Intendencia de Montevideo: tables with columns and row counts, the v_* views with their "
        "columns, the date range covered, "
        "resolutions per year, the departamento and tema values with counts, entity tipos and "
        "roles with counts, and notes on writing good SQL / FTS5 queries.",
        _obj({"top_n": {"type": "integer", "description": "How many departamento / tema / rol values to list (default 25).", "minimum": 1, "maximum": 200}}),
        describe_schema,
    ),
    Tool(
        "sql_query",
        "Run ONE read-only SQLite statement (SELECT, WITH ... SELECT, EXPLAIN QUERY PLAN) "
        "and get columns + rows. Use it for logic: exact counts, group by, joins between "
        "resoluciones, entities and resolucion_entities, date filters, and FTS5 with "
        "`resoluciones_fts match ?`. The function reso_norm(text) uppercases and strips accents. "
        "Limits: about 10 seconds, max_rows rows (the result says truncated=true when more exist), "
        "text cells cut at 2000 characters (cells_truncated=true). Writes, DDL, ATTACH and multiple "
        "statements are rejected. On failure the result is {error: {type, message, hint}} with the "
        "SQLite message: fix the query and retry.",
        _obj(
            {
                "sql": {"type": "string", "description": "A single SQL statement. Use ? or :name placeholders with params for values."},
                "params": {"description": "Values for the placeholders: a list for ?, an object for :name.", "type": ["array", "object"]},
                "max_rows": {"type": "integer", "description": "Row cap (default 200, max 2000).", "minimum": 1, "maximum": SQL_MAX_ROWS_HARD},
            },
            ["sql"],
        ),
        sql_query,
    ),
    Tool(
        "search_resoluciones",
        "Find resolutions about a topic and get a RANKED list (numero, fecha, departamento, tema, "
        "resumen, snippet, source_url). mode 'hybrid' (default) fuses semantic and keyword ranking "
        "and suits natural-language questions; 'semantic' matches meaning even with different "
        "wording; 'keyword' is FTS5 on the words given (any word, prefix-matched; put exact phrases "
        "in double quotes) and suits numbers, names and precise terms. All filters are optional and "
        "combine with AND. With an empty query it lists the newest resolutions matching the "
        "filters. The list is capped at `limit`: it is NOT a count, use count_resoluciones for totals.",
        _obj(
            {
                "query": {"type": "string", "description": "Topic or question in Spanish, e.g. 'excepción de altura para edificio'."},
                "mode": {"type": "string", "enum": list(q.MODES), "description": "Default 'hybrid'."},
                "departamento": _P_DEPTO, "tema": _P_TEMA, "entity": _P_ENTITY,
                "date_from": _P_FROM, "date_to": _P_TO,
                "limit": {"type": "integer", "description": f"Results to return (default 10, max {SEARCH_MAX_LIMIT}).", "minimum": 1, "maximum": SEARCH_MAX_LIMIT},
            },
        ),
        search_resoluciones,
    ),
    Tool(
        "count_resoluciones",
        "Count resolutions matching filters and/or a query, with breakdowns by year, departamento "
        "and tema, a small sample, and a `meaning` sentence that says exactly what was counted: "
        "read it and reflect it when you report the number. Without a query: an EXACT count of the "
        "filters. With a query in mode 'keyword' (default): an EXACT count of resolutions containing "
        "the words (match 'all' = every word, 'any' = at least one, 'raw' = your own FTS5 "
        "expression such as 'altura AND (excepcion* OR tolerancia*)'). With mode 'semantic': an "
        "ESTIMATE of how many resolutions have a passage similar in meaning to the query, at a "
        "similarity threshold; treat it as approximate. For questions like 'how many X in the "
        "last years' try several keyword formulations and compare with the semantic estimate.",
        _obj(
            {
                "query": {"type": "string", "description": "Words, an FTS5 expression (match 'raw') or a concept (mode 'semantic'). Empty to count by filters only."},
                "mode": {"type": "string", "enum": ["keyword", "semantic"], "description": "Default 'keyword' (exact)."},
                "match": {"type": "string", "enum": ["all", "any", "raw"], "description": "Keyword mode only. Default 'all'."},
                "departamento": _P_DEPTO, "tema": _P_TEMA, "entity": _P_ENTITY,
                "date_from": _P_FROM, "date_to": _P_TO,
                "min_similarity": {"type": "number", "description": f"Semantic mode only: cosine similarity threshold 0..1 (default {DEFAULT_MIN_SIMILARITY}). Higher = stricter.", "minimum": 0, "maximum": 1},
                "top_n": {"type": "integer", "description": "Rows per breakdown (default 20).", "minimum": 1, "maximum": 200},
            },
        ),
        count_resoluciones,
    ),
    Tool(
        "get_resolucion",
        "Read one resolution in full: numero, expediente, departamento, tema, fecha, resumen, "
        "firmante, source_url, `hechos` (the structured facts: what the act does, amounts, parties, the other resolutions of its case, "
        "what a building exception pays), the body text (cut at max_chars, texto_truncated says so) and the "
        "entities it mentions grouped by tipo with their roles. Use it before quoting or "
        "summarizing a resolution.",
        _obj(
            {
                "numero_or_id": _P_NUMERO,
                "max_chars": {"type": "integer", "description": "Maximum characters of texto (default 6000).", "minimum": 1, "maximum": 200000},
            },
            ["numero_or_id"],
        ),
        get_resolucion,
    ),
    Tool(
        "find_entities",
        "Look up entities (people, companies, municipal offices, expedientes, cited resolutions, "
        "norms, CI, RUT, padrones, amounts, tenders; vehicle plates only in the local database) whose name contains every word "
        "of `text`, ignoring case and accents, with how many resolutions mention each. Known "
        "variants of one person or company (short/full name, with/without legal suffix) come back "
        "as ONE row with the other forms under `variantes` and the resolutions of all of them "
        "counted. Returns entity ids for entity_resolutions / related_entities. Rows of people, "
        "organizations and RUTs also carry the actor they belong to: actor_id, actor_nombre (the "
        "canonical name), actor_tipo (empresa, organismo_publico, organizacion, persona_fisica) and "
        "rut when known, with rut_fuente ('texto' = printed in a resolution, 'registro' = taken from the "
        "national supplier register by the name); a RUT number as `text` finds the company. An organizacion row "
        "has posible_persona_fisica: true when the 'company' may be a natural person trading under "
        "their own name (count those in rankings, do not list their names).",
        _obj(
            {
                "text": {"type": "string", "description": "Name or part of it, e.g. 'constructora del sur', '2026-1071-98-000293', 'ley 19889', or a RUT '216605180015'."},
                "tipo": {"type": "string", "description": "Restrict to one tipo: persona, organizacion, unidad, expediente, resolucion, norma, ci, rut, padron, matricula, monto, licitacion."},
                "limit": {"type": "integer", "description": "Default 20, max 100.", "minimum": 1, "maximum": 100},
            },
            ["text"],
        ),
        find_entities,
    ),
    Tool(
        "entity_resolutions",
        "Everything about one company, body, organization or person: give entity_id, actor_id, rut or "
        "name. Returns the resolutions that mention it under any spelling, newest first, each with the "
        "roles it plays there (e.g. proveedor, funcionario, cita, propio) and a context snippet "
        "(`total` = exact number of resolutions), and `actor`: its canonical name, tipo, rut, "
        "`resumen` (acts per grupo: compras, pagos, gasto_observado, sanciones, exoneraciones, "
        "convenios, permisos, recursos, judicial, otros; per rol and moneda, with n_actos, total, "
        "first and last date), `por_anio` and `actos` (the acts themselves, newest first, with "
        "tipo_acto, monto, moneda, numero, fecha, source_url). Never add totals of different monedas. "
        "Personnel acts of a person are left out unless incluir_personal is true.",
        _obj(
            {"entity_id": _P_ENTITY_ID, "name": _P_ENTITY_NAME, "rut": _P_RUT, "actor_id": _P_ACTOR_ID,
             "incluir_personal": {"type": "boolean", "description": "Also return the personnel acts (designations, leave, disciplinary files) of the person. Only when the user asks about the personnel acts of that specific person. Ignored over HTTP. Default false."},
             "limit": {"type": "integer", "description": "Resolutions and acts to return. Default 30, max 200.", "minimum": 1, "maximum": 200}},
        ),
        entity_resolutions,
    ),
    Tool(
        "related_entities",
        "Entities that appear in the same resolutions as a given entity more than chance explains, "
        "strongest association first (`compartidas` = resolutions in common, `resoluciones` = that "
        "entity's total, `lift` = how many times more often they appear together than if they were "
        "independent, `score` = compartidas * ln(lift), the ranking key). Officials who sign most "
        "resolutions therefore do not show up as related to everything. "
        "Use it to explore who/what is connected to a person, company or expediente. Also returns "
        "`actor` with the summary of its acts per grupo (see entity_resolutions).",
        _obj(
            {"entity_id": _P_ENTITY_ID, "name": _P_ENTITY_NAME, "rut": _P_RUT, "actor_id": _P_ACTOR_ID,
             "limit": {"type": "integer", "description": "Default 20, max 100.", "minimum": 1, "maximum": 100}},
        ),
        related_entities,
    ),
    Tool(
        "related_resolutions",
        "Other resolutions related to a given one, with the reasons: shared entities (same "
        "expediente, one citing the other, shared people/companies/norms, weighted by rarity) and "
        "text similarity. Use it to follow a case across resolutions.",
        _obj(
            {"numero_or_id": _P_NUMERO,
             "limit": {"type": "integer", "description": "Default 10, max 50.", "minimum": 1, "maximum": 50}},
            ["numero_or_id"],
        ),
        related_resolutions,
    ),
    Tool(
        "list_topics",
        "The catalogue of departamentos and temas (the source's own categories) with the number "
        "of resolutions and date range of each. Use it to learn the exact category names before "
        "filtering, or to answer 'what does department X resolve about'.",
        _obj(
            {"departamento": _P_DEPTO,
             "limit": {"type": "integer", "description": "Maximum temas to list (default 200).", "minimum": 1, "maximum": 2000}},
        ),
        list_topics,
    ),
]

TOOLS_BY_NAME: dict[str, Tool] = {tool.name: tool for tool in TOOLS}

_JSON_TYPES = {
    "string": str, "integer": int, "number": (int, float), "boolean": bool,
    "array": list, "object": dict,
}


# Argument names models send by mistake, accepted as the real one. Not part of the published
# schema; the real name wins when both are given.
_ARGUMENT_ALIASES = {"sql_query": {"sql_query": "sql", "query": "sql"}}


def _check_arguments(tool: Tool, arguments: dict) -> dict:
    props = tool.parameters["properties"]
    aliases = _ARGUMENT_ALIASES.get(tool.name)
    if aliases and any(alias in arguments for alias in aliases):
        arguments = dict(arguments)
        for alias, real in aliases.items():
            if alias in arguments:
                value = arguments.pop(alias)
                if arguments.get(real) is None:
                    arguments[real] = value
    unknown = sorted(set(arguments) - set(props))
    if unknown:
        raise ToolError("invalid_arguments", f"unknown argument(s) for {tool.name}: {', '.join(unknown)}",
                        f"allowed: {', '.join(props)}")
    missing = [name for name in tool.parameters["required"] if arguments.get(name) is None]
    if missing:
        raise ToolError("invalid_arguments", f"missing required argument(s) for {tool.name}: {', '.join(missing)}")
    clean = {}
    for name, value in arguments.items():
        if value is None:
            continue
        spec = props[name]
        kinds = spec.get("type")
        kinds = [kinds] if isinstance(kinds, str) else (kinds or [])
        if kinds == ["string"] and isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)           # models often send ids as numbers
        elif kinds in (["integer"], ["number"]) and isinstance(value, str):
            try:
                value = int(value) if kinds == ["integer"] else float(value)
            except ValueError:
                pass
        if kinds:
            ok = any(
                isinstance(value, _JSON_TYPES[kind]) and not (kind in ("integer", "number") and isinstance(value, bool))
                for kind in kinds
            )
            if not ok:
                raise ToolError("invalid_arguments", f"{name} must be of type {' or '.join(kinds)}")
        if "enum" in spec and value not in spec["enum"]:
            raise ToolError("invalid_arguments", f"{name} must be one of {spec['enum']}")
        clean[name] = value
    return clean


def _unexpected(name: str, exc: Exception) -> ToolError:
    """A failure no tool explains. Over HTTP the details (paths, SQL, types) go to stderr, not to the caller."""
    is_public = _access.get().public
    if isinstance(exc, sqlite3.Error):
        if "interrupted" in str(exc).lower():
            return ToolError("timeout", f"stopped after {PUBLIC_TIMEOUT_SECONDS:g} s",
                             "narrow it: add a date range, a departamento or a tema, or a more specific text")
        if not is_public:
            return ToolError("sqlite_error", str(exc))
    elif not is_public:
        return ToolError("internal_error", f"{type(exc).__name__}: {exc}")
    where = traceback.extract_tb(exc.__traceback__)[-1]
    print(f"reso: {name} failed: {type(exc).__name__} at {Path(where.filename).name}:{where.lineno}", file=sys.stderr)
    return ToolError("internal_error", "the tool failed", "try another way of asking; if it repeats, say it is a server problem")


def call_tool(name: str, arguments: dict | None = None) -> dict:
    """Run a tool by name. Never raises: failures come back as {"error": {...}}."""
    started = time.perf_counter()
    tool = TOOLS_BY_NAME.get(name)
    try:
        if tool is None:
            raise ToolError("unknown_tool", f"no tool named {name!r}", f"available: {', '.join(TOOLS_BY_NAME)}")
        if arguments is not None and not isinstance(arguments, dict):
            raise ToolError("invalid_arguments", "arguments must be an object")
        result = tool.fn(**_check_arguments(tool, arguments or {}))
        if name not in ("sql_query", "describe_schema"):           # those have it in their rows, or are shared
            _add_citas(result)
    except ToolError as exc:
        result = exc.to_dict()
    except Exception as exc:   # a tool bug must not take the server or the chat loop down
        result = _unexpected(name, exc).to_dict()
    result = dict(result)
    result["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return result


def tool_specs(style: str = "anthropic") -> list[dict]:
    """The registry in the shape LLM APIs expect.

    'anthropic': [{name, description, input_schema}]; 'openai': [{type: function, function:
    {name, description, parameters}}]; 'mcp': [{name, description, inputSchema}].
    """
    if style == "anthropic":
        return [{"name": t.name, "description": t.description, "input_schema": t.parameters} for t in TOOLS]
    if style == "openai":
        return [
            {"type": "function", "function": {"name": t.name, "description": t.description, "parameters": t.parameters}}
            for t in TOOLS
        ]
    if style == "mcp":
        return [{"name": t.name, "description": t.description, "inputSchema": t.parameters} for t in TOOLS]
    raise ValueError(f"unknown style {style!r}")


_warm_lock = threading.Lock()


def warm_up() -> None:
    """Load the embedding model now (about a second) so the first semantic call is fast."""
    with _warm_lock:
        try:
            embedder_mod.get_embedder().embed(["calentamiento"])
        except Exception:
            pass   # semantic tools will report the real error when called
