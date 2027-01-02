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
import unicodedata
from functools import lru_cache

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
    text = _CI_SUPPLIER.sub(MASK, text)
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


# ---------------------------------------------------------------- supplier numbers and vehicle numbers

# 'PROVEEDOR Nº 2199999100' is the first ten digits of the RUT; '200399', the number of the supplier in the accounting
# system. Both lead to the person when the supplier is one. 'IC' (interlocutor comercial) is the same number.
_SUPPLIER_NUMBER = r"(?:00\d{12}|\d{5,12}|\d{1,3}(?:[. -]\d{3,6}){1,3}|\d{2}(?:\.\d{3}){2}\.\d{2}|\d{8,9}[ -]\d{2,4})(?!\d|/(?!\d{6}(?!\d))|[.,-]\d)"
_SUPPLIER = re.compile(
    r"(?<!\w)(?:(?i:proveedor(?:a|es|as)?|acreedor(?:a|es|as)?|interlocutor(?:es)?\s+comercial(?:es)?)|ICs?)(?!\w)"
    r"(?i:[^\w$|•]|[º°ª]|(?:n(?:[uú]meros?|[uú]ms?|ros?|os?)?|sap|rut|ic|en|con|el|los|la|de|del|es|bajo|esta|intendencia|identificad[oa]|adjudicatari[oa]s?|idem|c(?=0?\d))(?![a-záéíóúñ])){0,16}?"
    r"(?<![\d$])(" + _SUPPLIER_NUMBER + ")")
_SUPPLIER_NEXT = re.compile(r"(?:\s?[,/;]\s?|\s(?:y|e)\s)(?:(?:y|e)\s)?(?:[Nn][º°]\s?)?(\d{6}|\d{10}|\d{12}|\d{3}\.\d{3})(?![\d/]|[.,-]\d)")
# Ten digits are the start of a RUT also further from the word ('proveedor Fulano Inventado, RUT: 2199999100') or after 'RUT'.
_SUPPLIER_TEN = re.compile(r"(?i)\b(?:(?:proveedor|acreedor)(?:a|es|as)?\b[^\d\n$|•;]{1,60}?|RUT(?:[^\w\n|•]|[º°ª]|n(?:[uú]mero|ro)?\b){0,8})"
                           r"(?<!\d)((?:0[1-9]|1[0-8]|2[12])\d{8}|00\d{12})(?![\d/]|[.,-]\d)")
_SUPPLIER_CELL = re.compile(r"(?i)\b(?:(?:proveedor|acree?dor)(?:a|es|as)?|interlocutor(?:es)? comercial(?:es)?|ICs?)\b")
_NUMBER_CELL = re.compile(r"\s*(\d{5,12}|00\d{12}|\d{3}\.\d{3})\s*")
_TEN = re.compile(r"(?<!\d)(?<!\d[.,/-])\d{10}(?!\d|[/,.-]\d)")
# 'C0' and a C.I. with its check digit: the number of a supplier that is a person.
_CI_SUPPLIER = re.compile(r"(?<![A-Za-z0-9])[Cc] ?0\d{8}(?!\d)")


def supplier_numbers(text: str) -> list[tuple[int, int, str]]:
    """(start, end, digits) of every number that the text calls a supplier number."""
    found = []
    for match in _SUPPLIER.finditer(text):
        while match:
            start, end = match.span(1)
            digits = re.sub(r"\D", "", match.group(1))
            if len(digits) == 14:
                digits = digits[2:]
            if 5 <= len(digits) <= 12:
                found.append((start, end, digits))
            match = _SUPPLIER_NEXT.match(text, end)
    for match in _SUPPLIER_TEN.finditer(text):
        digits = match.group(1)
        found.append((*match.span(1), digits[2:] if len(digits) == 14 else digits))
    if "|" in text:
        found += _supplier_cells(text)
    return sorted(set(found))


def _supplier_cells(text: str) -> list[tuple[int, int, str]]:
    """The numbers under a column 'Nº Proveedor' of a table, and the starts of a RUT in any other column of it. A row can lack
    the first cells of the header."""
    found, columns, width, at = [], [], 0, 0
    for line in text.split("\n"):
        cells = line.split("|")
        cues = [i for i, cell in enumerate(cells) if len(cell) < 40 and _SUPPLIER_CELL.search(cell) and not re.search(r"\d", cell)]
        if len(cells) < 2:
            columns = []
        elif cues and not any(map(_NUMBER_CELL.fullmatch, cells)):
            columns, width = cues, len(cells)
        elif columns:
            start = at
            for i, cell in enumerate(cells):
                match = _NUMBER_CELL.fullmatch(cell)
                if match and (i in columns or i - len(cells) + width in columns or re.match(r"(?:0[1-9]|1[0-8]|2[12])\d{8}$", match.group(1))):
                    digits = re.sub(r"\D", "", match.group(1))
                    found.append((start + match.start(1), start + match.end(1), digits[2:] if len(digits) == 14 else digits))
                start += len(cell) + 1
        at += len(line) + 1
    return found


def _whole(digits: str) -> str:
    """The number alone. Only a long one is also looked for with separators: '200.399' can be an amount."""
    return r"(?<!\d)(?<!\d[.,/-])(?<!\$)(?<!\$ )" + (r"[ .-]?" if len(digits) > 8 else "").join(digits) + r"(?!\d|[.,/-]\d)"


def mask_suppliers(text: str, companies: frozenset, here: frozenset = frozenset(), persons: frozenset = frozenset()) -> str:
    """Mask the supplier numbers that nothing proves to be of a company. `companies`: those that are, 12 digits cut to 10
    (publish.proveedores_empresa). `here`: the numbers to mask that other texts of the resolution call so. `persons`: the
    first ten digits of the RUTs of natural persons, masked wherever they stand alone."""
    for start, end, digits in reversed(supplier_numbers(text)):
        if digits[:10] not in companies:
            text = text[:start] + MASK + text[end:]
    for digits in here:
        text = re.sub(_whole(digits), MASK, text)
    return _TEN.sub(lambda m: MASK if m.group() in persons else m.group(), text) if persons else text


# The 'padrón' of a vehicle is its number in the register: with it anybody finds the owner. Since 2011 it has nine digits
# and starts with 90; no parcel has more than six. The old ones look like a parcel and count only next to the vehicle.
_PADRON_N = r"(?:[^\w$|\n]|[º°ª]|(?:n(?:[uú]meros?|ros?|os?)?|o|actual|anterior)(?![a-záéíóúñ])){0,8}?"
_VEHICLE_N = re.compile(r"(?<![\w$])(?<!\$ )(?<!\d[.,/-])90(?:\d{7,8}|\d-\d{3}-\d{3,4}|\d\.\d{3}\.\d{3,4})(?![\w/]|[.,-]\d)")
_PADRON_LONG = re.compile(rf"(?i)(\bpadr[oó]n(?:es)?\b{_PADRON_N})(?<!\d)(\d{{7,10}}|\d{{1,3}}(?:\.\d{{3}}){{2}})(?![\d/]|[.,-]\d)")
_VEHICLE_WORD = (r"(?:veh[ií]culos?|ciclomotor(?:es)?|motocicletas?|motos?|birrodados?|autom[oó]vil(?:es)?|camionetas?|cami[oó]n(?:es)?|[oó]mnibus"
                 r"|remolques?|furg[oó]n(?:es)?)")
_PADRON_VEHICLE = re.compile(
    rf"(?i)((?:\b{_VEHICLE_WORD}\b(?:(?!\b(?:en|inmuebles?|predios?|fincas?|calles?|ubicad\w*|sit[oa]s?|frente|del|al|padr\w*)\b)(?:[^\n\d;]|(?<=a[ñÑ]o )\d{{4}}|(?<=modelo )\d{{4}})){{0,70}}?"
    rf"|(?:matr[ií]culas?|chapas?)\b[^\w\n]{{0,4}}(?:n(?:[uú]m|r?o)?[º°ª]?\W{{0,3}})?{MASK}(?: \({MASK}\))?(?:[^\w\n]|\by\b|\bcon\b){{0,6}})"
    rf"\bpadr[oó]n(?:es)?\b{_PADRON_N})(?<!\d)(\d{{3,6}}|\d{{1,3}}\.\d{{3}})(?![\d/]|[.,-]\d)")
_PADRON_BEFORE_PLATE = re.compile(
    rf"(?i)(\bpadr[oó]n\b{_PADRON_N})(?<!\d)(\d{{3,6}}|\d{{1,3}}\.\d{{3}})(?=(?:[^\w\n]|\by\b|\bcon\b){{1,6}}(?:matr[ií]cula|chapa)\b)")
_EMPADRONADO = re.compile(rf"(?i)(\b{_VEHICLE_WORD}\b(?:(?!\b(?:inmuebles?|predios?|fincas?)\b)[^\n\d;]){{0,40}}?\bempadronad[oa]s?\b(?:\s(?:con|bajo|el|los))*{_PADRON_N})(?<!\d)(\d{{3,8}})(?![\d/]|[.,-]\d)")
_VEHICLE_ID = re.compile(rf"({MASK}[^\w\n|]{{0,4}}(?:\bID\W{{1,3}}))(\d{{5,8}})(?!\d)")
_PADRON_NEXT = re.compile(rf"({MASK}(?:,| y| e|;) ?)(\d{{7}}|\d{{9}})(?![\d/]|[.,-]\d)")
_PADRON_LIST = re.compile(rf"({MASK}(?:,| y| e|;) ?{MASK}(?:,| y| e|;) ?)(\d{{5,6}}|\d{{3}}\.\d{{3}})(?![\d/]|[.,-]\d)")
_PADRON_TWO = re.compile(rf"(?i)(\bpadrones\b{_PADRON_N}{MASK}(?:,| y| e|;) ?)(\d{{5,6}}|\d{{3}}\.\d{{3}})(?![\d/]|[.,-]\d)")
# 'estacionamiento de vehículos, padrón Nº ...': what is done on a parcel.
_ON_A_PARCEL = re.compile(r"(?i)\b(?:estacionamientos?|ventas?|taller(?:es)?|dep[oó]sitos?|destin\w+|garajes?|garages?|lavaderos?|local(?:es)?|inmuebles?|predios?"
                          r"|finca|establecimientos?|automotora|cocheras?|exhibici[oó]n|guarda)\b[^.;\n]{0,45}$")
_PADRON_FORMS = (_PADRON_LONG, _PADRON_VEHICLE, _PADRON_BEFORE_PLATE, _EMPADRONADO, _VEHICLE_ID, _PADRON_NEXT, _PADRON_LIST, _PADRON_TWO)


def _mask_vehicles(text: str, known: frozenset) -> tuple[str, set[str]]:
    """The text without them and the numbers found. A number in a list is known by its neighbour, so until nothing changes."""
    found: set[str] = set(known)
    while True:
        before, new = text, set()

        def hide(match):
            if match.re in (_PADRON_VEHICLE, _EMPADRONADO) and MASK not in match.group(1) and _ON_A_PARCEL.search(text[max(0, match.start() - 70):match.start()]):
                return match.group()
            new.add(re.sub(r"\D", "", match.group(match.lastindex or 0)))
            return (match.group(1) if match.lastindex else "") + MASK

        for pattern in (_VEHICLE_N, *_PADRON_FORMS):
            text = pattern.sub(hide, text)
        for digits in new | known:
            text = re.sub(r"(?<![\w$])(?<!\$ )(?<!\d[.,/-])" + r"[.-]?".join(digits) + r"(?![\w/]|[.,-]\d)", MASK, text)
        found |= new
        if text == before:
            return text, found


def vehicle_numbers(text: str) -> set[str]:
    """The register numbers of vehicles that the text calls so, digits only. `text`: with its plates masked."""
    return _mask_vehicles(text, frozenset())[1]


def mask_vehicle_numbers(text: str, known: frozenset = frozenset()) -> str:
    """Mask the register number ('padrón') of every vehicle; those of parcels stay. `text`: with its plates masked.
    `known`: numbers of the same resolution (vehicle_numbers), masked also where nothing around them says vehicle."""
    return _mask_vehicles(text, known)[0] if any(ch.isdigit() for ch in text) else text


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
# The rest of a list, next to another plate: 'SZZ 4111, SZZ 41 (actual SZZ 4112), 411222 y SAP 4113'.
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


@lru_cache(4)
def _starts(ruts: frozenset) -> frozenset:
    return frozenset(rut[:10] for rut in ruts)


# The identity document of a foreigner: 'pasaporte Nº XX999901 (Brasil)', 'Ppte. 999901111'.
_PASSPORT = re.compile(
    r"(?i)(\b(?:pasaportes?|ppte)\b(?:(?:\sde(?:\sla)?)?\s(?!dorado|n[uú]m|nro)[a-záéíóúñ]{3,15}(?!\w))?(?:[^\w|\n•]|[º°ª]|(?:n(?:[uú]meros?|[uú]m|ros?|os?)?|sr|sra)(?![a-záéíóúñ])){0,8})"
    r"((?:[a-z]{1,3}[ .-]?|\d\d )?(?=[a-z]*\d)[a-z\d]{2,12}(?:[.-]\d{1,6}){0,3})((?:(?:,|\sy|\se)\s[a-z]{0,3}\d{5,9})*)(?!\w|/\d)")


def mask_passports(text: str) -> str:
    def mask(match: re.Match) -> str:
        number = match.group(2)
        if sum(ch.isdigit() for ch in number) < 4 or _YEAR.fullmatch(number):
            return match.group(0)
        return f"{match.group(1)}{MASK}" + re.sub(r"(?i)[a-z]{0,3}\d{5,9}", MASK, match.group(3))

    return _PASSPORT.sub(mask, text)


# ---------------------------------------------------------------- municipal accounts, names of employees

# The 'cuenta corriente' of a property or person for the sanitation fee and the taxes: 'de la cuenta corriente No. 9999991',
# 'Cta. Corriente: 999991', 'cuentas corrientes Nos. 9999991, 9999992 y 9999993'.
# The repetitions are possessive (*+): they never give back, so a long run without a number costs nothing.
_ACCOUNT_RE = re.compile(
    r"(?i)\bc(?:uen)?tas?\b\.?\s*(?:corrientes?|ctes?\b\.?)(?P<numbers>(?:[\s,;:()|]|\by\b|\be\b|\bde\s+(?:la\s+)?(?:saneamiento|tributos?|tasa\s+general|contribuci[oó]n(?:\s+inmobiliaria)?)\b"
    r"|\binmobiliaria\b|\bn(?:[uú]meros?|ros?|os?)?(?![A-Za-z])\.?|[º°ª.])*+"
    r"\d[\d.]{3,}\d(?!\d)(?:(?:[\s,;/]|\by\b|\be\b|\bn(?:ros?|os?)?(?![A-Za-z])\.?|[º°ª])*+\d[\d.]{3,}\d(?!\d))*)")
_BANK_RE = re.compile(r"(?i)\bBROU\b|\bbanc[oa](?!\s+de\s+previsi)|\bbancari|\bita[uú]\b|\bsantander\b|\bscotia|\bBBVA\b|\bcaja de ahorro")


_TAX_RE = re.compile(r"(?i)\bsaneamiento\b|\btributos?\b|\btasa\s+general\b|\bcontribuci[oó]n\s+inmobiliaria\b")


def account_numbers(text: str, taxes_only: bool = False) -> set[str]:
    """The digits of the municipal accounts a text names. A bank account is another thing: not here. `taxes_only`: for the acts
    that also have bank accounts, just those with the fee or the tax beside them."""
    return {re.sub(r"\D", "", number) for m in _ACCOUNT_RE.finditer(text)
            if not _BANK_RE.search(near := text[max(0, m.start() - 80):m.end() + 60]) and (not taxes_only or _TAX_RE.search(near))
            for number in re.findall(r"\d[\d.]{3,}\d", m.group("numbers"))}


def mask_accounts(text: str, accounts: frozenset) -> str:
    """Those numbers wherever the text prints them: a passage can start after the word that says what they are."""
    if not accounts:
        return text
    return re.sub(r"(?<![\d/-])(?<!\d\.)\d[\d.]{3,}\d(?!\d)", lambda m: MASK if re.sub(r"\D", "", m[0]) in accounts else m[0], text)


def fold(text: str) -> str:
    """Capitals without accents, every character in its place."""
    out = []
    for char in text:
        plain = unicodedata.normalize("NFD", char)[0].upper()
        out.append(plain if len(plain) == 1 else char)
    return "".join(out)


_TITLE = (r"(?:(?:DR|DRA|ING|ARQ|LIC|CR|CRA|EC|ESC|PROF|TEC|AGR|MAG|MTRO|MTRA|QCO|QCA|BACH|AUX|PSIC|OBST|SOC|NUT|ADM|OP|INF|BIOQUIM|ARQTA|"
          r"ANALISTA|OBRER[OA]|EN\s+[A-Z./]{2,14}|T[./]?[SA]|O\.?P|SOCIAL|TECNIC[OA]|LICENCIAD[OA]|DOCTORA?|INGENIER[OA]|ARQUITECT[OA])\b\.?\s+)*+")
_NOT_IN_NAME = (r"(?!(?:A|AL|EN|PARA|POR|QUE|CON|SIN|COMO|DESDE|HASTA|QUIEN|CUYO|CI|SE|SU|SUS|UN|UNA|O|E|CUMPLIR|LAS?|LOS|DEL?|Y|CONFORME|SEGUN|PASA|"
                r"INTENDENT\w*|DIRECTOR\w*|SECRETARI\w*|FUNCIONARI\w*|ALCALDE\w*|JEFE\w*|JEFA\w*|GERENT\w*|CIUDADAN\w*|SERVICIO|DEPARTAMENTO|DIVISION|"
                r"UNIDAD|MUNICIPIO|REPRESENTANTE\w*|PRESIDENT\w*|PROSECRETARI\w*|CONTADOR\w*|TITULAR\w*|BECARI\w*|PASANTE\w*|VARIOS|OTR[OA]S?|SRA?|SRES|DRA?|"
                r"PERTENECIENTE\w*|DEPENDIENTE\w*|PRESUPUESTAD\w*|CONTRATAD\w*|MUNICIPAL\w*|PUBLIC[OA]S?|GRADO|CARGO|SELECCIONAD\w*|INVOLUCRAD\w*|ACTUANTE\w*|"
                r"MENCIONAD\w*|REFERID\w*|CITAD\w*|SUMARIAD\w*|ADMINISTRATIV\w*|QUIENES|CUYAS?|CUYOS|ANTES|MEDIANTE|DURANTE|TAMBIEN|EX|NO|HA|FUE|DEBERA|PERCIB\w*|"
                r"DESEMPE\w*|REALIZ\w*|CUMPL\w*|INGRES\w*|AFECTAD\w*|ASIGNAD\w*|DESIGNAD\w*|QUE|ENTRE|SEGUNDO|SOBRE|SUJET\w*|INDICAD\w*|ESTA|ESTE|DICH[OA])\b)")
# 'la Sra. Fulana Inventada de Tal': the words after Sr. / Sra., with the particles inside the name
_NAME = (rf"(?P<name>%s(?:{_NOT_IN_NAME}[A-Z'´`’-]{{2,}}\.?|[A-Z]\.(?=\s+[A-Z]{{2}}))"
         rf"(?:\s+(?:(?:DE|DEL|LA|LAS|LOS|DI|DA|Y)\s+){{0,2}}(?:{_NOT_IN_NAME}[A-Z'´`’-]{{2,}}|[A-Z]\.(?=\s+[A-Z]{{2}}))){{%s}})")
_ADDRESSED_RE = re.compile(rf"\b(?:SR|SRA|SRTA|SRES|SRAS)\b(?:/A\b)?[.,]?\s*{_TITLE}{_NAME % ('(?:(?:DE|DEL|LA|LOS|DI|DA)\\s+){0,2}', '0,4')}")
# the same after 'funcionaria' or 'ciudadano', only for words with a capital: 'a la funcionaria Fulana Inventada'
_CALLED_RE = re.compile(rf"\b(?:FUNCIONARI[OA]|CIUDADAN[OA]|ESTUDIANTE|PASANTE|BECARI[OA]|(?P<loose>(?:FUNCIONARI[OA]|CIUDADAN[OA]|ESTUDIANTE|PASANTE|BECARI[OA])S"
                        rf"|(?:DR|DRA|ING|ARQ|LIC|CR|CRA|EC|ESC|PROF|TEC|PSIC)\b\.?))\s+{_TITLE}{_NAME % ('', '1,4')}")


_ID = r"(?<![\d.,/$-])(?:\d{1,2}\.\d{3}\.\d{3}|\d{6,8})(?:\s?-\s?\d)?(?![\d/]|[.,]\d)"
_ID_RE = re.compile(_ID)
_PARTICLES = frozenset("DE DEL LA LAS LOS DI DA DO Y E DOS SAN SANTA VAN VON".split())
_NOT_LISTED = frozenset("SR SRA SRTA SRES SRAS DR DRA ING ARQ LIC CR CRA EC ESC PROF TEC MAG AGR PSIC NUT ADM ADMIN MTRO MTRA BACH SOC INF ALIM OBST PART PROFA AGRIM CI N NRO NROS SIR NIV "
                        "NIVEL CCZ TV TVC UNIVERSIDAD REPUBLICA DESARROLLO SOCIAL TELECOMUNICACIONES EXAMINADOR EXAMINADORA CAMAROGRAFO TAREAS "
                        "FUNCIONARIO FUNCIONARIA CIUDADANO CIUDADANA DIRECTOR DIRECTORA TITULAR SUPLENTE SERVICIO UNIDAD DIVISION DEPARTAMENTO".split())
_WORD_RE = re.compile(r"[^\W\d_]+(?:['´`’][^\W\d_]+)*")
# between a name and the number: cells, commas, 'C.I. Nº', 'titular de la cédula de identidad', the position in the list
_BEFORE_ID_RE = re.compile(r"(?i)(?:[\s|,;:()ºª°./-]|\bc\.?\s?i\b|\bn[º°ro]*\b|\bn[uú]mero\b|\btitular\b|\bde\b|\bla\b|\bc[eé]dula\b|\bidentidad\b|\bcon\b|\b\d{1,5}\b)*+$")
_AFTER_ID_RE = re.compile(r"[\s|,;:()-]*(?:\d{1,5}\b[\s|,;:.-]*)?")


def name_words(names) -> frozenset:
    """The words of the persons' names that at least three of them have."""
    count = {}
    for name in names:
        for word in set(re.findall(r"[A-Z]{3,}", fold(name or ""))):
            count[word] = count.get(word, 0) + 1
    return frozenset(w for w, n in count.items() if n >= 3)


def common_words(texts) -> frozenset:
    """The words that at least five of the texts write in small letters."""
    count = {}
    for text in texts:
        for word in set(re.findall(r"\b[a-záéíóúñü]{2,}\b", text or "")):
            count[word] = count.get(word, 0) + 1
    return frozenset(fold(w) for w, n in count.items() if n >= 5)


def listed_names(text: str, known: frozenset, common: frozenset) -> set[str]:
    """Names (fold, single spaces) printed next to an identity number: the rows of a list of employees that the extractor does
    not read. `known`: words of names; `common`: words the corpus also writes in small letters, which are not one."""
    def name(words: list[str], backwards: bool) -> str | None:
        taken = []
        for word in reversed(words) if backwards else words:
            plain = fold(word)
            if plain in _NOT_LISTED:
                if taken or not backwards:
                    break
                continue
            if plain in _PARTICLES:
                taken.append(plain)
            elif (len(plain) > 1 and word[0].isupper() and (plain in known or plain not in common)
                  or taken and plain in known and plain not in common):          # 'De leon'
                taken.append(plain)
            else:
                break
            if len(taken) == 7:
                break
        while taken and taken[-1] in _PARTICLES and (not backwards or taken[-1] in ("DE", "Y", "E")):
            taken.pop()
        if backwards:
            taken.reverse()
        while taken and taken[0] in ("Y", "E"):
            taken.pop(0)
        solid = [w for w in taken if w not in _PARTICLES]
        return " ".join(taken) if len(solid) > 1 else None

    found = set()
    for line in text.split("\n"):
        for m in _ID_RE.finditer(line):
            before = line[max(0, m.start() - 140):m.start()]
            before = before[:_BEFORE_ID_RE.search(before).start()]
            after = line[_AFTER_ID_RE.match(line, m.end()).end():][:110]
            for piece, backwards in ((re.split(r"[\d;:()]", before)[-1], True), (re.split(r"[^\W\d_]*\d|[;:()]", after)[0], False)):
                if got := name(_WORD_RE.findall(piece), backwards):
                    found.add(" ".join(re.findall(r"[A-Z0-9]+", got)))
    return found


@lru_cache(4096)
def _name_index(names: frozenset, keep: frozenset) -> dict[str, list[tuple]]:
    """First word -> the forms of the names that start with it, longest first: as written, surnames first, and cut
    ('Fulana Inventada' for Fulana María Inventada Irreal). A cut form that is also part of who signs is not one."""
    forms = set()
    for name in names:
        words = tuple(re.findall(r"[A-Z]+", fold(name)))
        if len(words) < 2:
            continue
        forms.add(words)
        short = {words[i:] + words[:i] for i in range(1, len(words)) if words[i] not in _PARTICLES and words[i - 1] not in _PARTICLES}
        short |= {words[:i] for i in range(2, len(words)) if words[i - 1] not in _PARTICLES}
        if len(words) == 4:
            short |= {(words[0], words[2]), (words[0], words[2], words[3])}
        forms |= {f for f in short if sum(len(w) > 2 for w in f) > 1 and not any(f" {' '.join(f)} " in f" {k} " for k in keep)}
    index: dict[str, list[tuple]] = {}
    for form in sorted(forms, key=len, reverse=True):
        index.setdefault(form[0], []).append(form)
    return index


@lru_cache(4096)
def _cut_index(names: frozenset, keep: frozenset) -> tuple[dict, dict]:
    """For a passage that starts or ends inside a name: the words after the cut one -> the words it can be, and those before it."""
    tails: dict[tuple, set] = {}
    heads: dict[tuple, set] = {}
    for words in (form for forms in _name_index(names, keep).values() for form in forms):
        for i in range(len(words)):
            tails.setdefault(words[i + 1:], set()).add(words[i])
            heads.setdefault(words[:i], set()).add(words[i])
    return tails, heads


def _together(folded: str, words: list[tuple]) -> bool:
    """Nothing but a few separators between each word and the next."""
    return all(b - a <= 6 and "•" not in folded[a:b] for (_, _, a), (_, b, _) in zip(words, words[1:]))


def _cut_spans(text: str, folded: str, words: list[tuple], names: frozenset, keep: frozenset) -> list[tuple[int, int]]:
    """The end of a name at the start of the text, and the start of one at its end. Alone, a piece of a word needs five letters,
    and a word its capital."""
    tails, heads = _cut_index(names, keep)
    spans = []
    for edge, index, at_start in ((words[:7], tails, True), (words[-7:], heads, False)):
        if not edge or "•" in (folded[:edge[0][1]] if at_start else folded[edge[-1][2]:]):
            continue
        for n in range(len(edge), 0, -1):
            part = edge[:n] if at_start else edge[-n:]
            plain = tuple(w for w, _, _ in part)
            cut, rest = (plain[0], plain[1:]) if at_start else (plain[-1], plain[:-1])
            found = [w for w in index.get(rest, ()) if (w.endswith(cut) if at_start else w.startswith(cut))]
            if not found or sum(map(len, plain)) < 4 or not _together(folded, part):
                continue
            if n == 1 and not (text[part[0][1]].isupper() if cut in found or not at_start else len(cut) > 4):
                continue
            spans.append((part[0][1], part[-1][2]))
            break
    return spans


def _signs(words: list[str], keep: frozenset) -> bool:
    name = " ".join(words)
    return any(name == k or name.startswith(k + " ") or len(words) > 1 and f" {name} " in f" {k} " for k in keep)


def _name_spans(text: str, names: frozenset, keep: frozenset) -> list[tuple[int, int]]:
    folded = fold(text)
    spans = []
    if index := _name_index(names, keep):
        words = [(m[0], m.start(), m.end()) for m in re.finditer(r"[A-Z]+", folded)]
        for n, (word, start, _) in enumerate(words):
            for form in index.get(word, ()):
                found = words[n:n + len(form)]
                if tuple(w for w, _, _ in found) == form and _together(folded, found):
                    spans.append((start, found[-1][2]))
                    break
        spans += _cut_spans(text, folded, words, names, keep)
    for pattern in (_ADDRESSED_RE, _CALLED_RE):
        for m in pattern.finditer(folded):
            start, end = m.span("name")
            # the words up to the first one in small letters
            written = re.match(r"(?:(?:de|del|la|los|di|da)\s+){0,2}(?:[A-ZÁÉÍÓÚÜÑ][\w'´`’.-]*(?:\s+(?:de|del|la|las|los|di|da|y)\b)*(?:\s+|$))+", text[start:end] + " ")
            if not written:
                continue
            name = re.sub(r"(?:\s+(?:de|del|la|las|los|di|da|y))+$", "", written[0].rstrip())
            words = re.findall(r"[A-Z0-9]+", fold(name))
            if pattern is _CALLED_RE:
                # a plural or a bare title in a text all in capitals says too little: 'FUNCIONARIOS PROFESIONALES'
                if len(words) < 2 or m.group("loose") and not re.search(r"[a-záéíóúñ]", name):
                    continue
            if not _signs(words, keep):
                spans.append((start, min(end, start + len(name))))
    return sorted(spans)


def mask_names(text: str, names: frozenset, keep: frozenset = frozenset()) -> str:
    """Without the persons of a personnel act: `names`, those the extractor found in it, in any spelling of the accents, and
    whoever is called Sr. or Sra. The charge and the office stay. `keep`: the officials that sign it (fold, single spaces)."""
    while spans := _name_spans(text, names, keep):           # again: a mask can leave another name at the edge of a word
        out, done = [], 0
        for start, end in spans:
            if end <= done:
                continue
            if start >= done:
                out += [text[done:start], MASK]
            done = end
        text = "".join(out) + text[done:]
    return text


def sanitize(text: str, known: frozenset, short: frozenset = frozenset(), ruts: frozenset = frozenset(),
             companies: frozenset | None = None, suppliers: frozenset = frozenset()) -> str:
    """Masking of the sanitized copy. `short`: the C.I. numbers of 6 digits of the resolution the text belongs to.
    `ruts`: the RUTs of natural persons (publish.ruts_de_personas). `companies`: the supplier numbers that stay, None to
    leave them all; `suppliers`: those of the resolution that go (mask_suppliers)."""
    text = mask_passports(text)
    if not _CANDIDATE.search(text):
        return text
    if companies is not None:
        text = mask_suppliers(text, companies, suppliers, _starts(ruts))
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
