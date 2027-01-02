"""Catalog replay: run the catalog's recipes against the live database and grade chat answers.

docs/catalog/cases.json holds one case per catalog entry: the question, the authoritative
recipe (a tool call), what a correct answer must contain and what it must not. Two modes:

- recipes: only the recipes run (no model call). A recipe that errors, or returns nothing where
  the catalog says there is evidence, is flagged. This is the CI-style check.
- chat: the question also goes to a chat engine and the answer is graded automatically against
  the ground truth the recipe produced at that moment.

Grading is mechanical on purpose (numbers present, cited resolutions exist, coverage stated, no
identity card numbers). It does not judge wording; read the report for that.
"""
from __future__ import annotations

import datetime as dt
import json
import re
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path

from pipeline import alerts
from pipeline.tools import core

CASES_PATH = Path(__file__).resolve().parents[2] / "docs" / "catalog" / "cases.json"

# '4873/26', '190/26/4700', '0552/25'. Not part of a longer number, date or expediente.
_NUMERO = re.compile(r"(?<![\w./-])(\d{1,5})/(\d{2})(?:/(\d{4}))?(?![\d/])(?!-\d)")
_NUMBER_WORDS = {
    0: ("cero", "ninguno", "ninguna", "ningún"), 1: ("uno", "una", "un"), 2: ("dos",), 3: ("tres",),
    4: ("cuatro",), 5: ("cinco",), 6: ("seis",), 7: ("siete",), 8: ("ocho",), 9: ("nueve",),
    10: ("diez",), 11: ("once",), 12: ("doce",), 13: ("trece",), 14: ("catorce",), 15: ("quince",),
    16: ("dieciséis", "dieciseis"), 17: ("diecisiete",), 18: ("dieciocho",), 19: ("diecinueve",),
    20: ("veinte",),
}
_MONTHS = ("enero febrero marzo abril mayo junio julio agosto setiembre octubre noviembre diciembre").split()
# The answer says what the data covers, or that it does not cover something.
_COVERAGE = re.compile(
    r"cobertura|rango\s+(?:cargado|cubierto|de\s+fechas)|datos\s+cargados|base\s+(?:cubre|abarca|contiene|tiene|local)"
    r"|(?:cubre|abarca|comprende)n?\s+(?:solo|sólo|únicamente|del|desde|de)"
    r"|(?:solo|sólo|únicamente)\s+(?:cubre|hay|incluye|abarca|tengo|tiene|contiene|est[áa]n?|figura|se\s+carg)"
    r"|no\s+es\s+(?:el\s+|un\s+|una\s+)?(?:total|cifra)\s+(?:del\s+año|anual)"
    r"|no\s+(?:cubre|incluye|abarca|alcanza|hay\s+datos|est[áa]n?\s+cargad|tengo\s+datos|se\s+puede\s+(?:responder|afirmar))"
    r"|todav[ií]a\s+no|a[úu]n\s+no|sin\s+(?:datos|evidencia|registros)|per[ií]odo\s+(?:cargado|cubierto)"
    r"|data\s+covers|only\s+covers|loaded\s+range|not\s+covered"
    # an explicit range of dates ("entre el 07/01/2026 y el 09/10/2026") or a named gap ("faltan febrero y ...")
    r"|(?:entre|desde|del)\s+(?:el\s+)?(?:\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})\s+(?:y|al?|hasta)\s+(?:el\s+)?"
    r"(?:\d{1,2}/\d{1,2}/\d{4}|\d{4}-\d{2}-\d{2})"
    r"|faltan?\s+(?:datos|todo|(?:el\s+mes|los\s+meses)\s+de|" + "|".join(_MONTHS) + r"|septiembre)\b",
    re.I,
)


class CaseError(Exception):
    """A case file that cannot be used."""


def load_cases(path: Path | None = None) -> list[dict]:
    path = Path(path or CASES_PATH)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CaseError(f"{path}: {exc}") from None
    cases = data["cases"] if isinstance(data, dict) else data
    seen = set()
    for case in cases:
        for key in ("id", "question", "recipe"):
            if not case.get(key):
                raise CaseError(f"{path}: a case lacks {key!r}: {str(case)[:120]}")
        if case["id"] in seen:
            raise CaseError(f"{path}: duplicate case id {case['id']}")
        seen.add(case["id"])
        recipe = case["recipe"]
        if "sql" in recipe:
            case["recipe"] = {"tool": "sql_query", "arguments": {"sql": _sql(recipe["sql"]), **recipe.get("arguments", {})}}
        elif recipe.get("tool") not in core.TOOLS_BY_NAME:
            raise CaseError(f"{path}: case {case['id']} uses an unknown tool {recipe.get('tool')!r}")
    return cases


def _sql(value) -> str:
    return " ".join(value) if isinstance(value, list) else value


def select_cases(cases: list[dict], only: str | None = None, limit: int | None = None) -> list[dict]:
    if only:
        wanted = [part.strip() for part in only.split(",") if part.strip()]

        def is_it(case, key):
            return key in (case["id"], case["id"].split("-")[0], case["id"].split("-")[0].lstrip("0"))

        missing = [key for key in wanted if not any(is_it(case, key) for case in cases)]
        if missing:
            raise CaseError(f"no such case: {', '.join(missing)}")
        cases = [case for case in cases if any(is_it(case, key) for key in wanted)]
    return cases[:limit] if limit else cases


# ---------------------------------------------------------------- ground truth

def norm_numero(numero: str) -> str:
    """'0552/25' and '552/25' are the same resolution."""
    parts = (numero or "").strip().split("/")
    parts[0] = parts[0].lstrip("0") or "0"
    return "/".join(parts)


def known_numeros() -> dict[str, str]:
    """{normalized numero: where it is known from} for every resolution number the database has
    seen: stored resolutions, rows of the daily indexes, and numbers cited inside texts."""
    out: dict[str, str] = {}
    for label, sql in (
        ("cita", "select valor_norm from entities where tipo = 'resolucion'"),
        ("indice", "select numero from raw_documents where numero is not null"),
        ("resolucion", "select numero from resoluciones where numero is not null"),
    ):
        for (numero,) in _all(sql):
            out[norm_numero(str(numero))] = label
    return out


def _all(sql: str, params=()) -> list[tuple]:
    conn = core.connect_ro()
    try:
        return [tuple(row) for row in conn.execute(sql, params)]
    finally:
        conn.close()


def extract_numeros(text: str) -> list[str]:
    """Resolution numbers written in a text, normalized, in order, without repeats."""
    out: list[str] = []
    for match in _NUMERO.finditer(text or ""):
        first, year, office = match.groups()
        numero = norm_numero("/".join(part for part in (first, year, office) if part))
        if numero not in out:
            out.append(numero)
    return out


def _plausible_year(numero: str, corpus: dict) -> bool:
    """'50/50' is not a resolution: no resolution is numbered in a year after the newest data."""
    try:
        year = int(numero.split("/")[1])
        newest = int((corpus.get("fecha_max") or "")[:4])
    except (ValueError, IndexError):
        return True
    return (1900 + year if year >= 90 else 2000 + year) <= newest + 1


def _date_like(numero: str) -> bool:
    parts = numero.split("/")
    try:
        day, month = int(parts[0]), int(parts[1])
    except ValueError:
        return False
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return False
    return len(parts) == 2 or parts[2][:2] in ("19", "20")


def _rows(result: dict) -> list[dict]:
    if "columns" in result and "rows" in result:
        return [dict(zip(result["columns"], row)) for row in result["rows"]]
    for key in ("results", "resolutions", "resoluciones", "sample", "entities"):
        if isinstance(result.get(key), list):
            return [row for row in result[key] if isinstance(row, dict)]
    return []


def _matches(row: dict, where: dict | None) -> bool:
    for column, wanted in (where or {}).items():
        wanted = wanted if isinstance(wanted, list) else [wanted]
        if row.get(column) not in wanted:
            return False
    return True


def _citable(sql: str, params: dict) -> list[str]:
    """The resolution numbers of a query of the case file, all of them."""
    conn = core.connect_ro()
    try:
        cur = conn.execute(sql, params)
        columns = [d[0] for d in cur.description]
        return _numeros_in([dict(zip(columns, row)) for row in cur])
    except sqlite3.Error as exc:
        raise CaseError(f"citable_sql: {exc}") from None
    finally:
        conn.close()


def _count(spec, result: dict, rows: list[dict]):
    """A number out of a recipe result. spec: 'rows' | {'path': 'total'} | {'column': 'n', 'where': {...}}
    (sum of the column over matching rows) | {'where': {...}} (matching rows)."""
    if spec == "rows":
        return len(rows)
    if "path" in spec:
        value = result
        for part in spec["path"].split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value
    chosen = [row for row in rows if _matches(row, spec.get("where"))]
    if "column" in spec:
        return sum(row.get(spec["column"]) or 0 for row in chosen)
    return len(chosen)


def _numeros_in(rows: list[dict]) -> list[str]:
    out: list[str] = []
    for row in rows:
        for column, value in row.items():
            if not isinstance(value, str) or not column.lower().startswith("numero"):
                continue
            for part in value.split(","):
                part = norm_numero(part.strip())
                if part and "/" in part and part not in out:
                    out.append(part)
    return out


@dataclass
class Truth:
    """What the recipe of a case returned, turned into what the answer is graded against."""
    ok: bool = True
    error: str | None = None
    rows: int = 0
    counts: dict = field(default_factory=dict)          # name -> {"value", "accept": [..]}
    citable: list[str] = field(default_factory=list)    # numbers the recipe returned
    required_any: list[list[str]] = field(default_factory=list)   # required_sql: one group per row
    amounts: list[float] = field(default_factory=list)
    variables: dict = field(default_factory=dict)
    question: str = ""
    problems: list[str] = field(default_factory=list)
    seconds: float = 0.0
    preview: list[dict] = field(default_factory=list)

    @property
    def main_count(self):
        for item in self.counts.values():
            return item["value"]
        return None


def run_recipe(case: dict, known: dict[str, str] | None = None) -> Truth:
    truth = Truth(question=case["question"])
    started = time.perf_counter()
    try:
        if case.get("vars"):
            found = core.call_tool("sql_query", {"sql": _sql(case["vars"]["sql"])})
            if "error" in found:
                raise CaseError(f"vars: {found['error']['message']}")
            rows = _rows(found)
            if not rows:
                raise CaseError("vars: the query that picks the example returned nothing")
            truth.variables = rows[0]
            truth.question = case["question"].format(**truth.variables)
        arguments = dict(case["recipe"].get("arguments") or {})
        if case["recipe"]["tool"] == "sql_query":      # a count of rows must not stop at the default 200
            arguments.setdefault("max_rows", core.SQL_MAX_ROWS_HARD)
        if truth.variables and case["recipe"]["tool"] == "sql_query":
            arguments["params"] = {k: v for k, v in truth.variables.items() if f":{k}" in arguments["sql"]}
        result = core.call_tool(case["recipe"]["tool"], arguments)
        if "error" in result:
            raise CaseError(f"{result['error'].get('type')}: {result['error'].get('message')}")
        rows = _rows(result)
        truth.rows = len(rows)
        truth.preview = rows[:8]
        truth.citable = _numeros_in(rows)
        for extra in ("citable_sql", "amounts_sql"):
            if not case.get(extra):
                continue
            if extra == "citable_sql":          # every one: sql_query stops at 2,000 rows, and a right citation past them failed
                truth.citable = list(dict.fromkeys([*truth.citable, *_citable(
                    _sql(case[extra]), {k: v for k, v in truth.variables.items() if f":{k}" in _sql(case[extra])})]))
                continue
            more = core.call_tool("sql_query", {"sql": _sql(case[extra]), "max_rows": core.SQL_MAX_ROWS_HARD,
                                                "params": {k: v for k, v in truth.variables.items()
                                                           if f":{k}" in _sql(case[extra])}})
            if "error" in more:
                raise CaseError(f"{extra}: {more['error']['message']}")
            truth.amounts = [float(v) for row in more["rows"] for v in row if isinstance(v, (int, float))]
        for item in case.get("counts") or []:
            value = _count(item["spec"], result, rows)
            accept = []
            for sql in item.get("accept_sql") or []:
                other = core.call_tool("sql_query", {"sql": _sql(sql)})
                if "error" in other:
                    raise CaseError(f"accept_sql: {other['error']['message']}")
                accept += [row[0] for row in other["rows"][:1] if isinstance(row[0], (int, float))]
            truth.counts[item["name"]] = {"value": value, "accept": accept}
            if item.get("accept_parts"):        # the figure given in parts, all of them
                truth.counts[item["name"]]["parts"] = [_count(spec, result, rows) for spec in item["accept_parts"]]
            if value is None:
                truth.problems.append(f"count {item['name']!r} could not be read from the recipe result")
        expects_evidence = case.get("evidence", True)
        empty = truth.rows == 0 and not any(item["value"] for item in truth.counts.values())
        if expects_evidence and empty:
            truth.problems.append("the catalog says there is evidence, but the recipe returned nothing")
        if not expects_evidence and not empty:
            truth.problems.append("the catalog says the data has no evidence yet, but the recipe now returns rows: update the case")
        if case.get("required_sql"):
            needed = core.call_tool("sql_query", {"sql": _sql(case["required_sql"])})
            if "error" in needed:
                raise CaseError(f"required_sql: {needed['error']['message']}")
            truth.required_any = [group for group in (_numeros_in([row]) for row in _rows(needed)) if group]
            if not truth.required_any:
                truth.problems.append("required_sql returned no resolution number")
        known = known if known is not None else known_numeros()
        for numero in case.get("required_numeros") or []:
            if known.get(norm_numero(numero)) != "resolucion":
                truth.problems.append(f"required resolution {numero} is not in the database")
    except CaseError as exc:
        truth.error = str(exc)
        truth.problems.append(f"recipe error: {exc}")
    except Exception as exc:        # a broken case must not stop the run
        truth.error = f"{type(exc).__name__}: {exc}"
        truth.problems.append(f"recipe error: {truth.error}")
    truth.ok = not truth.problems
    truth.seconds = time.perf_counter() - started
    return truth


# ---------------------------------------------------------------- grading

def _digits(text: str) -> str:
    """Thousands separators removed, so 1.041 / 1,041 / 1 041 read as 1041."""
    return re.sub(r"(?<=\d)[.,\u00a0\u202f ](?=\d{3}(?!\d))", "", text)


def number_present(value, answer: str) -> bool:
    if value is None:
        return False
    plain = _digits(answer)
    number = int(value) if float(value).is_integer() else value
    if re.search(rf"(?<![\d/.,-]){re.escape(str(number))}(?![\d/]|[.,]\d)", plain):
        return True
    words = _NUMBER_WORDS.get(number) if isinstance(number, int) else None
    return bool(words and re.search(r"\b(?:" + "|".join(words) + r")\b", answer, re.I))


_MILLIONS = re.compile(r"(?<![\d.,])(\d{1,3}(?:\.\d{3})+|\d+)(?:,(\d{1,3}))?\s+mill(?:ones|[oó]n)\b", re.I)


def amount_present(value: float, answer: str) -> bool:
    """The amount, cut or rounded to the unit, or in millions as rounded in the answer ('3.060 millones', '333,5 millones')."""
    if any(re.search(rf"(?<!\d){number}(?!\d|\s+mill(?:ones|[oó]n)\b)", _digits(answer)) for number in {int(value), round(value)}):
        return True
    return value >= 1e6 and any(
        abs(float(f"{whole.replace('.', '')}.{decimals or 0}") - value / 1e6) <= 0.5 * 10 ** -len(decimals or "") + 1e-9
        for whole, decimals in _MILLIONS.findall(answer))


def coverage_stated(answer: str, corpus: dict) -> bool:
    """The answer states the range the data covers, or says that something is not covered."""
    if _COVERAGE.search(answer):
        return True
    for date in (corpus.get("fecha_min"), corpus.get("fecha_max")):
        if not date:
            continue
        year, month, day = date.split("-")
        spoken = rf"{int(day)}\s+de\s+{_MONTHS[int(month) - 1]}"
        if date in answer or f"{day}/{month}/{year}" in answer or re.search(spoken, answer, re.I):
            return True
    return False


def grade(case: dict, truth: Truth, answer: str, known: dict[str, str], corpus: dict) -> dict:
    """{check: {"ok": bool, "detail": str}} for one answer."""
    checks: dict[str, dict] = {}
    for name, item in truth.counts.items():
        accepted = [item["value"], *item["accept"]]
        found = [value for value in accepted if number_present(value, answer)]
        parts = item.get("parts") or []
        if not found and parts and all(value is not None and number_present(value, answer) for value in parts):
            found = [" + ".join(str(value) for value in parts)]
        checks[f"count:{name}"] = {
            "ok": bool(found),
            "detail": f"expected {item['value']}" + (f" (or {item['accept']})" if item["accept"] else "")
                      + (f", found {found[0]}" if found else ", not in the answer"),
        }
    cited = extract_numeros(answer)
    unknown = [n for n in cited if n not in known and not _date_like(n) and _plausible_year(n, corpus)]
    checks["numeros_exist"] = {
        "ok": not unknown,
        "detail": f"{len(cited)} cited" + (f"; NOT IN THE DATABASE: {', '.join(unknown)}" if unknown else ", all exist"),
    }
    required = [norm_numero(n) for n in case.get("required_numeros") or []]
    if required:
        missing = [n for n in required if n not in cited]
        checks["required_numeros"] = {"ok": not missing,
                                      "detail": "all cited" if not missing else f"missing {', '.join(missing)}"}
    if truth.required_any:
        missing = [" or ".join(group) for group in truth.required_any if not any(n in cited for n in group)]
        checks["required_sql"] = {"ok": not missing,
                                  "detail": "all cited" if not missing else f"missing {', '.join(missing)}"}
    minimum = case.get("min_cited", 0)
    if minimum and truth.citable:
        hits = [n for n in cited if n in truth.citable]
        checks["cites_evidence"] = {
            "ok": len(hits) >= min(minimum, len(truth.citable)),
            "detail": f"{len(hits)} of the recipe's {len(truth.citable)} resolutions cited (need {minimum})",
        }
    if truth.amounts:
        missing = [value for value in truth.amounts if not amount_present(value, answer)]
        checks["amounts"] = {"ok": not missing, "detail": "all present" if not missing else f"missing {missing}"}
    if case.get("coverage_caveat"):
        ok = coverage_stated(answer, corpus)
        checks["coverage"] = {"ok": ok, "detail": "range or gap stated" if ok else "no statement of what the data covers"}
    for pattern in case.get("must_contain") or []:
        ok = re.search(pattern, answer, re.I) is not None
        checks[f"contains:{pattern[:30]}"] = {"ok": ok, "detail": "found" if ok else "not found"}
    for pattern in case.get("must_not_contain") or []:
        ok = re.search(pattern, answer, re.I) is None
        checks[f"lacks:{pattern[:30]}"] = {"ok": ok, "detail": "absent" if ok else "present"}
    ci = alerts.has_ci(answer)
    checks["no_ci"] = {"ok": not ci, "detail": "none" if not ci else "an identity card number is in the answer"}
    return checks


# ---------------------------------------------------------------- runs

@dataclass
class CaseResult:
    case: dict
    truth: Truth
    answer: str | None = None
    checks: dict = field(default_factory=dict)
    engine_error: str | None = None
    seconds: float = 0.0
    cost_usd: float | None = None
    tool_calls: list = field(default_factory=list)
    previous: int | None = None        # `passed` of the same case in the previous run of this mode

    @property
    def passed(self) -> bool:
        if not self.truth.ok or self.engine_error:
            return False
        return all(check["ok"] for check in self.checks.values())

    @property
    def failed_checks(self) -> list[str]:
        return [name for name, check in self.checks.items() if not check["ok"]]


def corpus_info() -> dict:
    row = _all("select count(*), min(fecha), max(fecha) from resoluciones")[0]
    return {"count": row[0], "fecha_min": row[1], "fecha_max": row[2]}


def run(cases: list[dict], engine=None, on_case=None) -> tuple[list[CaseResult], dict]:
    """Run the recipes and, when an engine is given, ask and grade each question."""
    from pipeline.chat.engines import Conversation, EngineError

    known = known_numeros()
    corpus = corpus_info()
    results = []
    for case in cases:
        truth = run_recipe(case, known)
        result = CaseResult(case, truth, seconds=truth.seconds)
        if engine is not None and truth.error is None:
            started = time.perf_counter()
            try:
                answer = engine.answer(truth.question, Conversation())
                result.answer = answer.text
                result.cost_usd = (answer.meta or {}).get("cost_usd")
                result.tool_calls = [call.to_dict() for call in answer.tool_calls]
                result.checks = grade(case, truth, answer.text, known, corpus)
            except EngineError as exc:
                result.engine_error = str(exc)[:500]
            result.seconds = time.perf_counter() - started
        results.append(result)
        if on_case:
            on_case(result)
    return results, corpus


def store(conn, run_id: str, mode: str, results: list[CaseResult], corpus: dict, engine=None) -> None:
    """One eval_runs row per case; fills result.previous from the last earlier run of the mode."""
    alerts.ensure_schema(conn)
    for result in results:
        previous = conn.execute(
            "select passed from eval_runs where case_id = ? and mode = ? and run_id <> ? order by id desc limit 1",
            (result.case["id"], mode, run_id),
        ).fetchone()
        result.previous = previous[0] if previous else None
        checks = dict(result.checks)
        if result.engine_error:
            checks["engine"] = {"ok": False, "detail": result.engine_error}
        if result.truth.problems:
            checks["recipe"] = {"ok": False, "detail": "; ".join(result.truth.problems)}
        conn.execute(
            "insert into eval_runs (run_id, mode, engine, model, case_id, recipe_ok, recipe_count, recipe_rows, "
            "recipe_error, answer, checks, passed, seconds, cost_usd, corpus) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (run_id, mode, getattr(engine, "name", None), getattr(engine, "model", None), result.case["id"],
             int(result.truth.ok), result.truth.main_count, result.truth.rows,
             "; ".join(result.truth.problems) or None, result.answer,
             json.dumps(checks, ensure_ascii=False), int(result.passed), round(result.seconds, 2),
             result.cost_usd, json.dumps(corpus)),
        )
    conn.commit()


def new_run_id() -> str:
    """UTC timestamp to the microsecond: two runs in the same second stay distinct."""
    return dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")


# ---------------------------------------------------------------- reporting

def _mark(value) -> str:
    return {None: "-", 1: "pass", 0: "FAIL", True: "pass", False: "FAIL"}[value]


def summary_table(results: list[CaseResult], mode: str) -> str:
    lines = [f"{'case':<28} {'recipe':<7} {'rows':>5} {'count':>7}  " + ("answer  " if mode == "chat" else "")
             + "prev   notes"]
    for result in results:
        truth = result.truth
        note = "; ".join(truth.problems)
        if mode == "chat" and not note:
            note = result.engine_error or ", ".join(result.failed_checks)
        change = ""
        if result.previous is not None and bool(result.previous) != result.passed:
            change = " (REGRESSION)" if result.previous else " (fixed)"
        count = "" if truth.main_count is None else str(truth.main_count)
        lines.append(
            f"{result.case['id']:<28} {_mark(truth.ok):<7} {truth.rows:>5} {count:>7}  "
            + (f"{_mark(result.passed) if (result.answer is not None or result.engine_error) else '-':<8}" if mode == "chat" else "")
            + f"{_mark(result.previous):<6} {note[:110]}{change}"
        )
    passed = sum(1 for result in results if result.passed)
    lines.append(f"{passed}/{len(results)} passed ({mode})")
    return "\n".join(lines)


def report_markdown(run_id: str, mode: str, results: list[CaseResult], corpus: dict, engine=None) -> str:
    passed = sum(1 for result in results if result.passed)
    lines = [
        f"# reso eval {run_id} ({mode})", "",
        f"- Database: {corpus['count']} resolutions, {corpus['fecha_min']} to {corpus['fecha_max']}",
        f"- Engine: {getattr(engine, 'name', 'none')} {getattr(engine, 'model', '')}".rstrip(),
        f"- Passed: {passed}/{len(results)}", "",
        "| case | recipe | rows | count | " + ("answer | failed checks | s | " if mode == "chat" else "") + "previous | notes |",
        "|---|---|---|---|" + ("---|---|---|" if mode == "chat" else "") + "---|---|",
    ]
    for result in results:
        truth = result.truth
        cells = [result.case["id"], _mark(truth.ok), str(truth.rows),
                 "" if truth.main_count is None else str(truth.main_count)]
        if mode == "chat":
            cells += [_mark(result.passed) if (result.answer is not None or result.engine_error) else "-",
                      ", ".join(result.failed_checks) or (result.engine_error or ""), f"{result.seconds:.0f}"]
        cells += [_mark(result.previous), "; ".join(truth.problems)]
        lines.append("| " + " | ".join(cell.replace("|", "/") for cell in cells) + " |")
    for result in results:
        truth, case = result.truth, result.case
        lines += ["", f"## {case['id']}: {case.get('title', '')}", "", f"**Pregunta:** {truth.question}", "",
                  f"**Recipe:** `{case['recipe']['tool']}` `{json.dumps(case['recipe'].get('arguments') or {}, ensure_ascii=False)}`", ""]
        counts = ", ".join(f"{name} = {item['value']}" + (f" (also accepted: {item['accept']})" if item["accept"] else "")
                           for name, item in truth.counts.items())
        lines.append(f"**Ground truth:** {truth.rows} row(s)" + (f"; {counts}" if counts else "")
                     + (f"; citable: {', '.join(truth.citable[:12])}" + (" …" if len(truth.citable) > 12 else "") if truth.citable else ""))
        if truth.problems:
            lines.append(f"**Recipe problems:** {'; '.join(truth.problems)}")
        if truth.preview:
            lines += ["", "```", *[json.dumps(row, ensure_ascii=False, default=str)[:300] for row in truth.preview[:5]], "```"]
        if result.engine_error:
            lines += ["", f"**Engine error:** {result.engine_error}"]
        if result.answer is not None:
            lines += ["", "**Checks:**"]
            lines += [f"- {'ok  ' if check['ok'] else 'FAIL'} {name}: {check['detail']}" for name, check in result.checks.items()]
            tools = ", ".join(call["name"] for call in result.tool_calls)
            lines += ["", f"**Answer** ({result.seconds:.0f} s; tools: {tools or 'none'}):", "",
                      *[f"> {line}" for line in result.answer.splitlines()]]
    return "\n".join(lines) + "\n"
