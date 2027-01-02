"""Totals of a grouped sql_query result, so that the model does not add the groups by hand (it gets the sums wrong).

What adds up (count, sum, min, max) is added here from the rows, which costs nothing. What does not (count(distinct ...), averages,
ratios) is asked of the database again without the grouping, only after a fast query. No totals when a row may be missing.

Every figure is of the same statement: its FROM, its WHERE and its rows, with fewer keys. A subtotal therefore covers the whole query,
never one value of another key: the breakdown of one value is in the crossed subtotals, and the note says so."""

import json
import re
import sqlite3
import time

ASK_AGAIN_MAX_SECONDS = 1.0       # the query itself took longer: what does not add up is left out
ASK_SUBTOTALS_MAX_SECONDS = 2.0   # all the distinct counts of the subtotals together
SUBTOTAL_MAX_VALUES = 15
CROSS_MAX_CELLS = 48              # filled cells of one pair of keys
CROSS_MAX_CHARS = 3000            # of all the pairs: those of the first keys go first
MAX_CHARS = 7000
CROSS = " × "

_AGGREGATE_RE = re.compile(r"\b(?:count|sum|total|avg|min|max)\s*\(", re.I)
_NO_FIGURE_RE = re.compile(r"\bover\b|\b(?:group_concat|string_agg|json_group_array|json_group_object)\s*\(", re.I)
_MONEY_RE = re.compile(r"\b(?:monto|monto_estimado|total|total_sanciones_aplicadas)\b(?!\s*\()", re.I)
# columns of the views that are already a count of distinct things, or a rank: their sum means nothing
_NOT_ADDED_RE = re.compile(r"\b(?:n_matriculas|n_resoluciones|n_padrones|n_multas_categoria|puesto|dias_en_junta|orden_reciente"
                          r"|puesto_proveedor|n_en_clase|n_proveedores|actos_en_total)\b", re.I)
_DISTINCT_RE = re.compile(r"count\s*\(\s*distinct\b", re.I)
_DATE_RE = re.compile(r"\d{4}(?:-\d\d){0,2}")
# an unclosed one goes to the end: looking for its end again from every place would take quadratic time
_QUOTED_RE = re.compile(r"'(?:[^']|'')*(?:'|\Z)|\"[^\"]*(?:\"|\Z)|`[^`]*(?:`|\Z)|\[[^\]]*(?:\]|\Z)|--[^\n]*|/\*.*?(?:\*/|\Z)", re.S)
_SQL_WORDS = frozenset("case when then else end is null isnull notnull and or not like in between glob".split())
_QUERY_RE = re.compile(
    r"(?P<head>(?:\s*with\b.*?)?\bselect\b)(?P<items>.*?)(?P<body>\bfrom\b.*?)\bgroup\s+by\b(?P<by>.*?)"
    r"(?P<tail>\border\s+by\b.*|\blimit\b.*|;?\s*)", re.I | re.S)


def _unquoted(sql: str) -> str:
    """The statement with its texts and comments in blank, every other character in its place."""
    return _QUOTED_RE.sub(lambda m: " " * len(m[0]), sql)


def _uncommented(sql: str) -> str:
    """The same with only the comments in blank."""
    return _QUOTED_RE.sub(lambda m: " " * len(m[0]) if m[0][:2] in ("--", "/*") else m[0], sql)


def _outline(sql: str) -> str:
    """The same, with what is in parentheses in blank too: only the words of the outer statement are left."""
    out, depth = [], 0
    for char in _unquoted(sql):
        depth -= char == ")"
        out.append(" " if depth > 0 else char)
        depth += char == "("
    return "".join(out)


def _split(sql: str, flat: str, start: int, end: int) -> list[tuple[str, str]]:
    """(text, outline) of the comma separated pieces of sql[start:end], character by character the same place in both."""
    out, clean = [], _uncommented(sql)
    for piece in flat[start:end].split(","):
        text = clean[start:start + len(piece)]
        left, right = len(text) - len(text.lstrip()), len(text.rstrip())
        out.append((text[left:right], piece[left:right]))
        start += len(piece) + 1
    return out


def _bare(expression: str) -> str:
    return re.sub(r"\b\w+\.(?=\w)", "", re.sub(r"\s+", "", expression)).lower()


def _expression(text: str, flat: str) -> str:
    """An item of the SELECT without its alias."""
    alias = re.search(r"\s+as\b\s*\w*\s*$", flat, re.I) or re.search(r"(?<=\))\s*(?!(?:isnull|notnull|end)\b)\w+\s*$", flat, re.I)
    return text[:alias.start()].strip() if alias else text


def _aggregates(clean: str) -> bool:
    """It has an aggregate function: min and max of several arguments are not one."""
    for call in _AGGREGATE_RE.finditer(clean):
        if not re.match(r"m", call[0], re.I):
            return True
        depth = 1
        for char in clean[call.end():]:
            depth += (char == "(") - (char == ")")
            if depth == 0:
                return True
            if depth == 1 and char == ",":
                break
    return False


def _is_key(conn, expression: str, column: str, terms: set[str], source: str, params) -> bool:
    """The item is one of the terms of the GROUP BY (not its position, which the caller knows)."""
    own = re.sub(r"\s+", "", expression).lower()
    bare = _bare(expression)
    for term in terms:             # a.tipo is not b.tipo
        if own == term or bare == _bare(term) and (own == bare or term == _bare(term)):
            return True
    if (name := column.lower()) not in terms:
        return False
    words = {word.lower() for word in re.findall(r"\b[a-z_]\w*\b(?!\s*[(.])", _unquoted(expression), re.I)} - _SQL_WORDS
    if words <= {name}:            # whatever the name means, one value of it is one value of the expression
        return True
    try:                           # SQLite groups by a column of the FROM before an alias of the same name
        conn.execute(f"{source.format(name)} limit 0", params if params is not None else [])
    except (sqlite3.Error, ValueError, KeyError, IndexError) as exc:
        return "no such column" in str(exc)
    return False


def _kind(expression: str) -> tuple[str, int | None] | None:
    """('add' | 'min' | 'max' | 'ask', decimals) for a figure; None for anything else."""
    flat = _outline(expression).strip()
    clean = _unquoted(expression).strip()
    if _NO_FIGURE_RE.search(clean) or not _aggregates(clean) or _NOT_ADDED_RE.search(clean):
        return None
    decimals = None
    rounded = re.fullmatch(r"round\s*\((.*?)(?:,\s*(\d+)\s*)?\)", clean.strip(), re.I | re.S)
    if rounded and re.fullmatch(r"round\s*\(\s*\)", flat, re.I):
        decimals, clean = int(rounded[2] or 0), rounded[1].strip()
        if decimals < 2:           # the sum of rounded sums is not the rounded sum
            return "ask", None
        flat = _outline(clean).strip()
    call = re.fullmatch(r"(count|sum|total|min|max)\s*\(\s*\)(\s*filter\s*\(\s*\))?", flat, re.I)
    if call is None or re.match(r"\w+\s*\(\s*distinct\b", clean, re.I):
        return "ask", None
    name = call[1].lower()
    if "," in _outline(re.sub(r"^\w+\s*\(", " ", clean, count=1).rpartition(")")[0]):        # max(0, sum(x)) is not the aggregate
        return "ask", None
    return (name if name in ("min", "max") else "add"), decimals


def _combine(kind: str, decimals, values: list):
    values = [value for value in values if value is not None]
    if not values:
        return None
    if kind == "add":
        total = sum(values)
        return round(total, 6 if decimals is None else decimals) if isinstance(total, float) else total
    return min(values) if kind == "min" else max(values)


def _one_currency(whole: str, outline: str, items: tuple[int, int]) -> bool:
    """The statement keeps one currency: a single `moneda = ...` that nothing can undo, a condition of the WHERE of the statement or
    of a CTE or subquery that it reads from."""
    condition = re.search(r"\b(?:where|and)\s+(?:\w+\.)?moneda\s*=", whole, re.I)
    if condition is None or items[0] <= condition.start() < items[1]:
        return False
    before, depth, level = whole[:condition.end()], 0, []
    for i in range(len(before) - 1, -1, -1):
        depth += (before[i] == ")") - (before[i] == "(")
        if depth < 0:              # a parenthesis around it
            if not re.search(r"(?:\bas|\bfrom|\bjoin|,)\s*$", before[:i], re.I):
                return False
            depth = 0
            level.append(i)
    clauses = re.findall(r"\b(?:where|on|having)\b", before[level[0] if level else 0:], re.I)
    if not clauses or clauses[-1].lower() != "where":
        return False
    return (len(re.findall(r"\bmoneda\b", whole, re.I)) == 1 and re.search(r"\bmoneda\s*=(?!\s*\w+\.\w)", whole, re.I) is not None
            and re.search(r"\bor\b|\bnot\s*\(|\bnot\s+(?:\w+\.)?moneda\b|\bcase\b|\bfilter\b", whole, re.I) is None)


def _plain(kind: str, values: list) -> bool:
    """Numbers, or dates in a min / max: the latest link or name of each group has no total."""
    values = [value for value in values if value is not None]
    numbers = all(isinstance(value, (int, float)) for value in values)
    return bool(values) and (numbers or kind in ("min", "max") and all(
        isinstance(value, str) and _DATE_RE.fullmatch(value) for value in values))


def of_result(conn, sql: str, params, columns: list[str], rows: list[list], seconds: float, remaining: float) -> dict:
    """-> {"totales_de_la_consulta": [...], "subtotales_de_la_consulta": {...}, "subtotales_cruzados": {...}, "note": ...}, each only
    when it applies.

    `rows` is the whole result of `sql`, and `seconds` the time it took."""
    flat = _outline(sql)
    parts = _QUERY_RE.fullmatch(flat)
    if (parts is None or len(rows) < 2 or re.search(r"\b(?:union|intersect|except|having|window)\b|\bselect\s+distinct\b", flat, re.I)
            or len(re.findall(r"\bselect\b", flat[parts.start("items") - 6:], re.I)) != 1):
        return {}
    limit = re.search(r"\blimit\b(.*)", flat, re.I | re.S)
    if limit and (not (number := re.fullmatch(r"\s*(\d+)\s*;?\s*", limit[1])) or len(rows) >= int(number[1])):
        return {}                # as many rows as the LIMIT: there may be more groups
    items = _split(sql, flat, parts.start("items"), parts.end("items"))
    if len(items) != len(columns) or len(set(columns)) != len(columns):
        return {}
    whole = _unquoted(sql)
    if re.search(r"\bcollate\b", whole, re.I):              # SQLite joins values that are different here
        return {}
    terms = {re.sub(r"\s+", "", text).lower() for text, _ in _split(sql, flat, parts.start("by"), parts.end("by"))}
    source = (sql[:parts.end("head")] + " ").replace("{", "{{").replace("}", "}}") + "{} " + (
        sql[parts.start("body"):parts.end("body")].replace("{", "{{").replace("}", "}}"))
    keys, figures = [], {}
    for i, (text, outline) in enumerate(items):
        expression = _expression(text, outline)
        if str(i + 1) in terms or _is_key(conn, expression, columns[i], terms, source, params):
            keys.append(i)
        elif (kind := _kind(expression)) is not None:
            figures[i] = (*kind, text, expression)
    moneda = next((i for i in keys if columns[i].lower() == "moneda" or _bare(_expression(*items[i])) == "moneda"), None)
    if moneda is None and not _one_currency(whole, flat, parts.span("items")):        # amounts in several currencies are no figure
        inner = "".join(a if b == " " else " " for a, b in zip(whole, flat, strict=True))
        inner = inner[:parts.start("items")] + " " + inner[parts.end("items"):]
        renamed = re.search(r"\bselect\b", inner, re.I) and _MONEY_RE.search(inner)        # a CTE or subquery may give them another name
        figures = {i: f for i, f in figures.items() if not _MONEY_RE.search(_unquoted(f[3]))
                   and (not renamed or re.match(r"count\s*\(", f[3], re.I))}
    if re.search(r"\bv_gasto_observado_motivos\b", whole, re.I):              # an act is in the row of each of its grounds
        figures = {i: f for i, f in figures.items() if f[0] in ("ask", "min", "max")}
    figures = {i: f for i, f in figures.items() if f[0] == "ask" or _plain(f[0], [row[i] for row in rows])}
    if not keys or all(f[0] in ("min", "max") for f in figures.values()) or keys == [moneda]:
        return {}

    asked = None
    if any(f[0] == "ask" for f in figures.values()):
        asked = _ask(conn, sql, parts, params, items, figures, [] if moneda is None else [moneda], seconds, remaining)
        if asked is None:
            figures = {i: f for i, f in figures.items() if f[0] != "ask"}
            if all(f[0] in ("min", "max") for f in figures.values()):
                return {}
    out: dict = {}
    totals = []
    for value in list(dict.fromkeys(row[moneda] for row in rows)) if moneda is not None else [None]:
        group = rows if moneda is None else [row for row in rows if row[moneda] == value]
        total = {} if moneda is None else {columns[moneda]: value}
        for i, (kind, decimals, _, _) in figures.items():
            total[columns[i]] = asked.get((() if moneda is None else (value,), i)) if kind == "ask" else _combine(kind, decimals, [row[i] for row in group])
        totals.append(total)
    out["totales_de_la_consulta"] = totals

    notes = []
    if len(keys) > 1 and moneda is None:
        end = time.monotonic() + min(remaining, ASK_SUBTOTALS_MAX_SECONDS)
        notes += _subtotals(out, lambda by: _ask(conn, sql, parts, params, items, figures, by, seconds, end - time.monotonic()),
                            columns, rows, keys, figures)
    if moneda is None and (rest := _rest(columns, rows, keys, figures)):
        out["resto_de_la_lista"] = rest
        notes.append(REST_NOTE)
    overlap = [columns[i] for i, f in figures.items()
               if f[0] == "ask" and _DISTINCT_RE.match(f[3]) and moneda is None
               and sum(row[i] or 0 for row in rows) != totals[0][columns[i]]]
    if overlap:
        notes.append(f"{', '.join(overlap)}: counted once in totales_de_la_consulta; the groups add up to more because one can be in "
                     "several of them, so never add them")
    if notes:
        out["note"] = ". ".join(notes)
    return out


REST_MIN_ROWS = 6
REST_FROM, REST_TO = 3, 12
REST_NOTE = ("resto_de_la_lista: for an answer that names the first k rows, in this order, and sums up the others, what those others add up to "
             "is under k. Copy it, do not subtract")


def _rest(columns, rows, keys, figures) -> dict:
    """{k: what is left after the first k rows} of a list in descending order. With two keys, one list per value of the short one."""
    figure = next((i for i, f in figures.items() if f[0] == "add" and re.match(r"(?:count|sum)\b", f[3], re.I)), None)
    if figure is None or len(keys) > 2:
        return {}

    def of(lines: list) -> dict:
        values = [row[figure] for row in lines]
        if len(values) < REST_MIN_ROWS or not all(isinstance(v, (int, float)) for v in values) or values != sorted(values, reverse=True) or values[0] == values[-1]:
            return {}
        return {str(k): _combine("add", figures[figure][1], values[k:]) for k in range(REST_FROM, min(REST_TO, len(values) - 1) + 1)}

    if len(keys) == 1:
        found = of(rows)
        return {"figura": columns[figure], **found} if found else {}
    short = min(keys, key=lambda key: len({row[key] for row in rows}))
    parts = {}
    for value in list(dict.fromkeys(row[short] for row in rows))[:6]:
        if found := of([row for row in rows if row[short] == value]):
            parts[f"{columns[short]} = {_label(value)}"] = found
    return {"figura": columns[figure], **parts} if parts else {}


def _subtotals(out: dict, ask, columns, rows, keys, figures) -> list[str]:
    """Adds the subtotals of each key and of each pair of keys to `out`; -> what the reader has to know about them."""
    added = {i: f for i, f in figures.items() if f[0] == "add"}
    distinct = [i for i, f in figures.items() if f[0] == "ask" and re.match(_DISTINCT_RE.pattern + r"|round\s*\(\s*(?:sum|total)\b", f[3], re.I)]
    values = {key: list(dict.fromkeys(row[key] for row in rows)) for key in keys}
    shown = [key for key in keys if 2 <= len(values[key]) <= SUBTOTAL_MAX_VALUES and len(values[key]) < len(rows)]
    subtotals = {}
    for key in shown:
        again = ask([key]) if distinct else None
        if not added and again is None:
            continue
        subtotals[columns[key]] = [
            {columns[key]: value,
             **{columns[i]: _combine(f[0], f[1], [row[i] for row in rows if row[key] == value]) for i, f in added.items()},
             **({columns[i]: again.get(((value,), i)) for i in distinct} if again is not None else {})} for value in values[key]]
    if not subtotals:
        return []
    out["subtotales_de_la_consulta"] = subtotals
    several = len(shown) > 1
    if len(keys) == 2:
        return [f"{_COVERS}: the breakdown of one value is in rows"] if several else []
    crossed, left = {}, CROSS_MAX_CHARS
    # one figure, the first that adds up: a count is the one that gets broken down
    figure = next((i for i, f in added.items() if re.match(r"count\b", f[3], re.I)), next(iter(added), None))
    for n, one in enumerate(shown if figure is not None else []):
        for other in shown[n + 1:]:
            cells: dict = {}
            for row in rows:
                cells.setdefault(row[one], {}).setdefault(row[other], []).append(row[figure])
            labels = [len({_label(v) for v in values[key]}) == len(values[key]) for key in (one, other)]
            if sum(map(len, cells.values())) > CROSS_MAX_CELLS or not all(labels):
                continue
            pair = {_label(a): {_label(b): _combine("add", figures[figure][1], found) for b, found in line.items()}
                    for a, line in cells.items()}
            size = len(json.dumps(pair, ensure_ascii=False)) + 40
            if size <= left:
                crossed[f"{columns[one]}{CROSS}{columns[other]}"] = pair
                left -= size
    if crossed:
        out["subtotales_cruzados"] = {"figura": columns[figure], **crossed}
    return [f"{_COVERS}{IN_CROSSED if crossed else ''}. For any other breakdown query again with the value in the WHERE"] if several else []


IN_CROSSED = ": the breakdown of one value is in subtotales_cruzados"
_COVERS = ("each list of subtotales_de_la_consulta covers the WHOLE query and adds up to its total, never to one value of another key "
           "(do not give it as the breakdown of a part)")


def _label(value) -> str:
    return "null" if value is None else str(value)


def _ask(conn, sql, parts, params, items, figures, by: list[int], seconds, remaining) -> dict | None:
    """(values of the keys `by`, column index) -> value, of the same query grouped by `by` only; None when it cannot be asked."""
    loose = [sql[parts.start("by"):], *(text for i, (text, _) in enumerate(items) if i not in figures)]
    if seconds > ASK_AGAIN_MAX_SECONDS or remaining <= 0 or any("?" in _unquoted(text) for text in loose):
        return None
    wanted = [i for i, f in figures.items() if f[0] == "ask"]
    if params and not isinstance(params, dict) and re.search(r"[:@$]\w", _unquoted(sql)):      # a list goes by the order of the names
        return None
    if any("?" in _unquoted(f[2]) for i, f in figures.items() if i not in wanted):
        return None
    shown = [figures[i][3] for i in wanted] + [_expression(*items[key]) for key in by]
    query = f"{sql[:parts.end('head')]} {', '.join(shown)} {sql[parts.start('body'):parts.end('body')]}"
    if by:
        query += " group by " + ", ".join(str(len(wanted) + n) for n in range(1, len(by) + 1))
    deadline = time.monotonic() + min(remaining, max(0.5, 3 * seconds))
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 2000)
    try:
        found = {}
        for row in conn.execute(query, params if params is not None else []):
            for n, i in enumerate(wanted):
                if row[n] is not None and not (isinstance(row[n], (int, float)) or isinstance(row[n], str) and len(row[n]) <= 200):
                    return None
                found[tuple(row[len(wanted):]), i] = row[n]
        return found
    except (sqlite3.Error, ValueError, OverflowError):       # the result is worth more than its total
        return None
