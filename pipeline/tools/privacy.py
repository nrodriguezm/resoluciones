"""C.I. (identity card), RUT and plate masking: shared by the sanitized copy, the web explorer and the tool layer.

The documents are public records, but an identity-card number has no place in an answer. Two layers:

1. `sanitize` runs when `reso publish` builds the copy that the HTTP server reads
   (pipeline/jobs/publish.py). It is the one that protects: no SQL can return what is not in the file.
2. `mask_result` runs on every result that leaves the HTTP server. On its own it protects nothing from
   somebody who writes SQL (a number can be cast, split or compared); it is there in case the first
   layer missed a spelling.

Over-masking is preferred to leaking.
"""
from __future__ import annotations

import math
import re
import threading
import time

MASK = "•••"
_CI_LABELED = re.compile(
    # \[ \] : search snippets wrap matched words in brackets ("[cédula] de [identidad] N° ...")
    r"(?<![\w.])\[?(?:C\.[ ]?I\.?|CI|[Cc][eé]dula\]?(?:\s+\[?de\]?\s+\[?[Ii]dentidad)?)\]?(?![\w])"
    r"[\s:]*(?:(?:N(?:ro|[º°o])?\.?\s?[º°]?|n[uú]mero)\s*)?:?\s*\[?\d[\d.\s]{3,10}\d\]?(?:\s?-\s?\d)?(?!\d)"
)
_CI_DOTTED_DV = re.compile(r"(?<![\d.])\d\.\d{3}\.\d{3}\s?-\s?\d(?!\d)")
# Staff tables ("| 5248/25 1234567 | NOMBRE |", "| V 1234567 |"): a 7-8 digit number that closes a cell.
# or opens one ("| 1234567 3 | NOMBRE"). An integer amount alone in a table cell is masked too; that is
# the accepted cost.
_CI_TABLE = re.compile(r"(?<![\d./,])(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?=\s*\|)")
_CI_TABLE_START = re.compile(r"(?<=\|\s)((?:V\s)?(?:\d{1,5}/\d\d\s)?)(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:-\d)?(?!\d|[.,]\d)")
_CI_CELL = re.compile(r"\d{6,8}")

# Wordings _CI_LABELED does not read: 'CI Nos. 1.234.567', 'C.Id. 1234567', 'c:i: 1.234.567', 'DNI 12345678',
# and the typing slips '1:234.567-8', '1,234.567'.
_ID_LABELED = re.compile(
    r"(?<![\w.])\[?(?:c\s?[.:]\s?i(?:d(?:entidad)?)?|ci|c[eé]dulas?(?:\]?\s+\[?de\]?\s+\[?identidad)?|d\.?\s?n\.?\s?i|"
    r"documentos?\s+(?:nacional(?:es)?\s+)?de\s+identidad)(?!\w)[\].:\s]*"
    r"(?:(?:uruguay[oa]s?|argentin[oa]s?|brasile[ñr][oa]s?|civil|policial|nacional|extranjer[oa]s?)\s+)?"
    r"(?:(?:n[uú]meros?|n(?:ros?|[uú]ms?|os?|[º°]s?)?)[.:\s]*[º°]?[.:\s]*)?\[?"
    r"\d(?:[.,:\s]?\d){5,7}\]?(?:\s?[-–—/]\s?\d)?(?!\d)", re.I)
# Without a label, a number with its check digit: 1.234.567-8, 234.567-8, 1234567-8. Except for the first form the
# check digit has to be right: '123.456-7' is also how a parcel or an order is printed.
_CI_WITH_DV = re.compile(
    r"(?<!\d)(?<!\d[.,/-])(\d{1,2}[.\s]\d{3}[.\s]\d{3}|\d\.\d{6}|\d{4}\.\d{3}|\d{3}\.\d{3}|\d{6,7})\s?[-–—]\s?(\d)(?![\d/]|[-.,]\d)")
# '1234567 3 | APELLIDO', '1234567 3 Apellido': the check digit apart, before a name or a cell border, if it is right.
_CI_SPACE_DV = re.compile(r"(?<!\d)(?<!\d[.,/-])(\d{6,7}) (\d)(?=\s*\||\s+[A-ZÁÉÍÓÚÑÜ])")
# The first cell of a row, with the check digit apart whether it is right or not: '1234567 3 | APELLIDO'.
_CI_CELL_DV = re.compile(r"((?:^|\n|\|)[ \t]*)\d{7} \d(?=[ \t]*\|)")
# Old numbers have 6 digits. In the first cell of a row, before a cell with a name: '123456 | Apellido, Nombre | ...',
# '123456 3 | APELLIDO NOMBRE'. A purchase order before the name of its supplier is masked too.
_CI_CELL_6 = re.compile(r"((?:^|\n|\|)[ \t]*)\d{6}(?:[ -]\d)?(?=[ \t]*\|[ \t]*[A-ZÁÉÍÓÚÑÜ][\w'.-]+,?[ ]+[A-ZÁÉÍÓÚÑÜ][\w'.-]+)")
# The same before two words in capitals, a row of a staff list, even if the digit is wrong.
_CI_SPACE_NAME = re.compile(r"(?<!\d)(?<!\d[.,/-])\d{7} \d(?=\s+[A-ZÁÉÍÓÚÑÜ]{3,}\s+[A-ZÁÉÍÓÚÑÜ]{3,})")
# A list goes on after a masked number: 'C.I. ••• , 2.345.678 y 3.456.789'.
_CI_LIST = re.compile(
    MASK + r"(\]?\s*(?:,|;|/|\by\b|\be\b)\s*(?:y\s+)?(?:n[º°]\s*)?)"
    r"(?:\d\.\d{3}\.\d{3}|\d{3}\.\d{3}|\d{6,8})(?:\s?[-–—]\s?\d)?(?!\d|[.,/-]\d)", re.I)
# Staff lists without cell borders: '1234567 3 APELLIDO NOMBRE 31/12/2026' at the start of a line or after the
# date that ends the row before.
_CI_ROW = re.compile(
    r"((?:^|\n|\d/\d{1,2}/\d{2,4})\s*)(?:\d\.\d{3}\.\d{3}|\d{7,8})(?:\s?-?\s?\d)?(?=\s+[A-ZÁÉÍÓÚÑÜ]{2})")


def check_digit(core: str) -> str:
    """The check digit of a C.I. number of 6 or 7 digits."""
    return str(-sum(int(d) * w for d, w in zip(core.zfill(7), (2, 9, 8, 7, 6, 3, 4))) % 10)


def _with_dv(match: re.Match) -> str:
    core = re.sub(r"\D", "", match.group(1))
    dotted = match.group(1).count(".") == 2
    return MASK if dotted or len(core) <= 7 and check_digit(core) == match.group(2) else match.group(0)


def mask_ci(text: str) -> str:
    """Replace identity-card numbers with a mask. Over-masking is preferred to leaking."""
    if not text or not any(ch.isdigit() for ch in text):
        return text
    text = _CI_LABELED.sub(f"C.I. {MASK}", text)
    text = _ID_LABELED.sub(f"C.I. {MASK}", text)
    text = _CI_DOTTED_DV.sub(MASK, text)
    text = _CI_WITH_DV.sub(_with_dv, text)
    text = _CI_SPACE_DV.sub(_with_dv, text)
    text = _CI_SPACE_NAME.sub(MASK, text)
    text = _CI_CELL_DV.sub(lambda m: m.group(1) + MASK, text)
    text = _CI_CELL_6.sub(lambda m: m.group(1) + MASK, text)
    text = _CI_TABLE.sub(MASK, text)
    text = _CI_TABLE_START.sub(lambda m: m.group(1) + MASK, text)
    text = _CI_ROW.sub(lambda m: m.group(1) + MASK, text)
    if MASK in text:
        n = 1
        while n:
            text, n = _CI_LIST.subn(lambda m: MASK + m.group(1) + MASK, text)
    return text


def mask_known(text: str, ci_values: list[str]) -> str:
    """Also mask the numbers the entity index knows to be a C.I. in this resolution."""
    for value in ci_values:
        digits = re.sub(r"\D", "", value or "")
        if len(digits) < 6:
            continue
        pattern = r"(?<!\d)" + r"[.\s]?".join(digits) + r"(?:\s?-\s?\d|\d)?(?!\d)"
        text = re.sub(pattern, MASK, text)
    return mask_ci(text)


# ---------------------------------------------------------------- numbers known to be a C.I.

# Anything printed like a C.I. number, with or without check digit. An amount in pesos and the whole part of a
# decimal are left out: only the numbers found in the known set are masked, and amounts can coincide.
_NUMBER = re.compile(
    r"(?<!\d)(?<!\d[.,])(?<!\$)(?<!\$ )"
    r"(?:(?P<core>\d{1,2}([.\s,:])\d{3}[.\s,]\d{3}|\d\.\d{6}|\d{4}\.\d{3}|\d{3}[.\s]\d{3})|(?P<plain>\d{6,8}))"
    r"(?:(?P<sep> ?[-–—] ?|[./ ]?)(?P<dv>\d)(?![\dº°])(?P<clause>(?=\)|\.-))?)?(?!\d|,\d\d(?!\d))")


def _is_known(match: re.Match, known: frozenset, short: frozenset) -> bool:
    core, dv = re.sub(r"\D", "", match.group("core") or match.group("plain")), match.group("dv")
    if len(core) == 6:
        return core in short or core in known and dv is not None and check_digit(core) == dv
    if core in known or core[:7] in known or core[0] == "0" and core[1:7] in known:
        return True
    return len(core) == 7 and core[:6] in known and check_digit(core[:6]) == core[6]


def mask_numbers(text: str, known: frozenset, short: frozenset = frozenset()) -> str:
    """Mask the numbers whose 7 digits (check digit apart) are in `known`; those of 6 digits, which are also parcel
    numbers, only with their check digit or when they are in `short`."""
    def mask(match: re.Match) -> str:
        if not _is_known(match, known, short):
            return match.group(0)
        core, dv = re.sub(r"\D", "", match.group("core") or match.group("plain")), match.group("dv")
        # '1234567 3)' or '1234567 3.-' may be the number of the next clause
        ordinal = match.group("clause") is not None and len(core) <= 7 and check_digit(core) != dv
        return MASK + match.group("sep") + dv if ordinal else MASK

    return _NUMBER.sub(mask, text)


# What every pattern above needs: five digits with few separators between them.
_CANDIDATE = re.compile(r"\d(?:[.,:\s-]{0,3}\d){4}")


_RUT_FORMS = (re.compile(r"(?<!\d)\d{12}(?!\d)"), re.compile(r"(?<!\d)\d(?:[ .-]?\d){11}(?!\d)"))


def mask_ruts(text: str, ruts: frozenset) -> str:
    """Mask the 12-digit RUTs that are in `ruts`, with or without separators. The others stay: companies are public."""
    for pattern in _RUT_FORMS if ruts else ():
        text = pattern.sub(lambda m: MASK if re.sub(r"\D", "", m.group()) in ruts else m.group(), text)
    return text


# Plates. A plate must not be joined to a person, and the texts print them together ('al Sr. X, titular del vehículo
# matrícula ...'), so the sanitized copy has plates only in the fine lists, which name nobody (publish._mask_rows).
# Three letters (the first is the department, A to S) and 3 or 4 digits, wherever they are. _NO_PLATE: other things
# written like that ('RUT 2199', 'FIT 2026'); after the word 'matrícula' they are masked all the same.
_PLATE = re.compile(r"(?<![\w/])(?<!(?i:modelo) )([A-S][A-Z]{2})[ -]?\d{3,4}(?![\dA-Z/]|[.,]\d)")
_NO_PLATE = frozenset("""DEL RUT FIT CUO DGH DTI LOS LAS EXP CON DSI ISO NOV POR PVC JAM GIC DGI PAN CDC FDT ODS DEC DDA DDU MOV
    DSO BID COD GIS HUB ENE FEB MAR ABR MAY JUN JUL AGO SET SEP OCT DIC LEY RES ART NRO NOS QUE SAP ISB""".split())
# Trucks and trailers, 'B 999901', 'D 99901': an electronic invoice and a direct purchase are numbered the same way.
_PLATE_TRUCK = re.compile(r"(?<![\w/.-])([BD]) ?\d{5,6}(?![\w/]|[.,-]\d)")
_NOT_A_TRUCK = re.compile(r"(?i)factura|compra|orden|licitaci|pedido")
_VEHICLE = re.compile(r"(?i)veh[ií]culo|cami[oó]n|remolque|zorra|tractor")
# The rest of a list, next to another plate: 'SZZ 4111, SZZ 41 (actual SZZ 4112), 411222 y SAP 4111'.
_PLATE_NEXT = re.compile(rf"({MASK}(?: \((?:actual|anterior) {MASK}\))?(?:,| y| e) |{MASK} \((?:actual|anterior) )"
                         r"(?:[A-Z]{2,3} ?\d{2,4}|\d{5,6})(?![\d\w/]|[.,-]\d)")
_PLATE_CUE = re.compile(
    r"(?i)(\b(?:matr[ií]culas?|chapas?)\b[^\w\n]{0,4}(?:(?:n(?:ros?|[uú]meros?|os?)?\b[.º°ª]{0,2}|n[.º°ª]{1,2}|actual\w*|anterior\w*)[^\w\n]{0,4}){0,2})"
    r"([a-z]{0,4}[ .-]?\d[\d. ]{1,7}\d|[a-z]{3}[ -]?\d{2})(?![\d/])")
_YEAR = re.compile(r"(?:19|20)\d\d")


def cued_plates(text: str) -> set[str]:
    """The plates given by the word 'matrícula', without separators. Short ones are not told apart from other numbers."""
    plates = (re.sub(r"[^0-9A-Za-z]", "", m.group(2)).upper() for m in _PLATE_CUE.finditer(text))
    return {plate for plate in plates if len(plate) >= 5}


def mask_plates(text: str, known: frozenset = frozenset()) -> str:
    """Mask every vehicle plate. `known`: plates of the same resolution (cued_plates), masked also where they stand alone."""
    if not any(ch.isdigit() for ch in text):
        return text
    repeated = cued_plates(text) | known
    text = _PLATE_CUE.sub(lambda m: m.group(0) if _YEAR.fullmatch(m.group(2).strip()) else m.group(1) + MASK, text)
    text = _PLATE.sub(lambda m: m.group(0) if m.group(1) in _NO_PLATE else MASK, text)

    def truck(match: re.Match) -> str:
        before = text[max(0, match.start() - 60):match.start()]
        plate = not _NOT_A_TRUCK.search(before) and (match.group(1) == "B" or MASK in before or _VEHICLE.search(before))
        return MASK if plate else match.group(0)

    text = _PLATE_TRUCK.sub(truck, text)
    while (shorter := _PLATE_NEXT.sub(lambda m: m.group(1) + MASK, text)) != text:
        text = shorter
    for plate in repeated:
        text = re.sub(r"(?i)(?<![\w/])" + r"[ .-]?".join(plate) + r"(?![\w/])", MASK, text)
    return text


def sanitize(text: str, known: frozenset, short: frozenset = frozenset(), ruts: frozenset = frozenset()) -> str:
    """Masking of the sanitized copy. `short`: the C.I. numbers of 6 digits of the resolution the text belongs to.
    `ruts`: the RUTs of natural persons (publish.ruts_de_personas)."""
    if not _CANDIDATE.search(text):
        return text
    text = mask_ruts(text, ruts)
    return mask_ci(mask_numbers(text, known, short))


# ---------------------------------------------------------------- tool results

_KNOWN_TTL_SECONDS = 600
_known_lock = threading.Lock()
_known: dict = {"at": 0.0, "path": None, "digits": frozenset()}


def ci_core(value: str | None) -> str | None:
    """The 6 or 7 digits that identify a C.I., without check digit."""
    digits = re.sub(r"\D", "", value or "")
    return digits[:7] if 6 <= len(digits) <= 8 else None


def known_ci_digits(db_path=None) -> frozenset:
    """Every C.I. of the entity index, without check digit. Cached; raises when the index cannot be read, because
    a result that cannot be masked must not leave."""
    from pipeline.tools import core   # late: core imports nothing from here

    path = str(core._db_path(db_path))
    with _known_lock:
        if _known["path"] == path and time.monotonic() - _known["at"] < _KNOWN_TTL_SECONDS:
            return _known["digits"]
    conn = core.connect_ro(db_path)
    try:
        rows = conn.execute("select valor_norm from entities where tipo = 'ci'").fetchall()
    finally:
        conn.close()
    frozen = frozenset(filter(None, (ci_core(row[0]) for row in rows)))
    with _known_lock:
        _known.update(at=time.monotonic(), path=path, digits=frozen)
    return frozen


def mask_text(text: str, known: frozenset = frozenset()) -> str:
    if not text or not any(ch.isdigit() for ch in text):
        return text
    return mask_ci(mask_numbers(text, known) if known else text)


def _mask_ci_row(text: str) -> str:
    return re.sub(r"\d[\d.\s-]{4,}\d", MASK, text)


def mask_result(value, known: frozenset = frozenset(), _ci_row: bool = False):
    """Copy of a tool result with C.I. numbers masked in every string and every whole number. What describes a C.I.
    entity (a row with tipo = 'ci', as an object or as a row of sql_query, and the list entities['ci'] of
    get_resolucion) loses every digit run of its text."""
    if isinstance(value, str):
        return _mask_ci_row(value) if _ci_row else mask_text(value, known)
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float)):
        return MASK if known and math.isfinite(value) and value == int(value) and mask_numbers(str(int(value)), known) == MASK else value
    if isinstance(value, dict):
        ci_row = value.get("tipo") == "ci"
        columns, rows = value.get("columns"), value.get("rows")
        if isinstance(columns, list) and isinstance(rows, list) and "tipo" in columns:
            at = columns.index("tipo")
            out = mask_result({k: v for k, v in value.items() if k != "rows"}, known)
            out["rows"] = [
                [cell if i == at else mask_result(cell, known, row[at] == "ci") for i, cell in enumerate(row)]
                if isinstance(row, (list, tuple)) and len(row) > at else mask_result(row, known) for row in rows]
            return {k: out[k] for k in value}
        return {k: mask_result(v, known, k == "ci" or ci_row and k != "tipo") for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [mask_result(v, known, _ci_row) for v in value]
    return value
