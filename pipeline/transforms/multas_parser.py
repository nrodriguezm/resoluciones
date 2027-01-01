"""Parser for the bulk traffic-fine resolutions ("planillas" of MULTAS CGM / MULTAS PATENTES).

One resolution carries a table with hundreds to thousands of fines, one per line. Layouts seen:

    /4700  header 'Matrícula Artículo UR'
           '4 . AAA 8011 ART. 15.4: No respetar señales luminosas 6'
    /1500  header 'Matrícula Artículo UR Descargos'
           '6. AAH 1635-ART. 3.1.1: No poseer licencia de conducir o tenerla suspendida-15- No'
    /1500  header 'Matrícula Artículo Descargos' (MULTAS PATENTES, no UR: the fine is 25% of the patente)
           '1. SAA1606-Art 7007: CIRCULAR CON DEUDA DE PATENTE-.- No'

The table starts after the header line and ends at the next numeral of the RESUELVE ('2.- Notifíquese').
Many rows arrive as UTF-8 bytes inside an ISO-8859-1 page ('mÃ¡ximas'); they are repaired per run of
broken characters, so a row that mixes both encodings is fixed too.

Defects of the source that are recovered (the row is kept and flagged `dudosa`): the row number
printed without its dot ('1031 SAA 1234 ART. ...'), the row number missing ('. SAA 1234 ART. ...',
taken from the position in the table), the row number cut short ('204 .' where 2041 goes), a space
inside the article ('ART. 1 3.3.A'), digits repeated after the plate, the UR glued to the text and
the UR missing.

Some lists lost characters before they were published: the page itself goes from row 15 to row 17,
with the start of 15 and the end of 16 joined in one line. When the plate of the second row survived,
the line is split in two rows. When it did not, that fine cannot be recovered: the list stays
`completo = 0` and the row before the gap is `dudosa`, because its text and UR may be those of the
lost row.

'SIN MATRICULA' is printed for vehicles without a plate; those rows are kept with the matricula
'SINMATRICULA', which is not a plate (v_multas_top_matriculas leaves it out).

`regimen` separates the two legal bases that share these lists: 'transito' (the traffic ordinance,
amount in UR) and 'sucive_patente' (Art 7007, circulating with unpaid patente: a fine of 25% of the
annual patente under the Texto Ordenado del SUCIVE, no UR amount printed).

Pure functions, no database access. See docs/catalog/traffic-fines-study.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field, replace

from pipeline.transforms.entity_extractor import norm_matricula, norm_text

PARSER = "multas-v4"
SIN_MATRICULA = "SINMATRICULA"

_HEADER_RE = re.compile(r"^\s*Matr[ií]cula\s+Art[ií]culo\b.*$", re.I | re.M)
_END_RE = re.compile(r"^\s*\d{1,2}\s*[º°o]?\s*\.\s*-")              # '2.- Notifíquese ...'
_ROW_START_RE = re.compile(r"^\s*(?P<fila>\d{1,6})\s*\.(?!\s*-)\s*(?P<rest>\S.*)$")
_ROW_NO_DOT_RE = re.compile(r"^\s*(?P<fila>\d{1,6})\s+(?P<rest>[A-Za-z].*)$")     # '1031 SAA 1234 ART. ...'
_ROW_NO_NUMBER_RE = re.compile(r"^\s*\.\s*(?P<rest>\S.*)$")                        # '. SAA 1234 ART. ...'
# plate, then 'ART. 13.3.A:' / 'Art 7007:' (a dash may glue the plate to it)
_HEAD_RE = re.compile(
    r"^(?P<plate>.+?)\s*-?\s*(?i:art)\.?\s*(?P<art>[\w./]*\w)\s*:\s*(?P<tail>.*)$"
)
_ART_SPACE_RE = re.compile(r"((?i:art)\.?\s*\d{1,2})\s+(\d{1,2}\.[\w.]*\s*:)")           # 'ART. 1 3.3.A:'
_PLATE_REPEATED_RE = re.compile(r"^([A-Za-z]{2,4}\s?\d{3,4})\s+\d{3,4}$")                  # 'AAA 1234 1234'
# The start of another row inside a line: its number is lost, its plate and article are not.
_FUSED_RE = re.compile(r"\s\.\s*(?=(?:[A-Za-z]{1,4}\s?\d{2,6}|\d{3}\s?[A-Za-z]{3})\s*-?\s*(?i:art)\.?\s*[\w./]+\s*:)")
_TAIL_DASH_RE = re.compile(r"^(?P<desc>.*?)\s*-\s*(?P<ur>\d+(?:[.,]\d+)?|\.)?\s*-\s*(?P<desc2>\S{0,3})\s*$")
_TAIL_SPACE_RE = re.compile(r"^(?P<desc>.*\S)\s+(?P<ur>\d+(?:,\d+)?)\s*$")
_TAIL_GLUED_RE = re.compile(r"^(?P<desc>.*[^\d\s,./-])(?P<ur>\d+(?:,\d+)?)\s*$")
_LOTE_RE = re.compile(r"ResolucionInterna_(\w+?)(?:\.txt)?(?=[\s.]|$)")
_TOTAL_RE = re.compile(r"(?i)\btotal(?:\s+de)?(?:\s+(?:multas|infracciones|registros|filas))?\s*:?\s*(\d{1,6})\b")

# UTF-8 lead byte followed by continuation bytes, as they look after a Latin-1 / cp1252 decode.
_MOJIBAKE_RE = re.compile(r"[\u00c2-\u00f4][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192"
                          r"\u02c6\u02dc\u2013\u2014\u2018-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a"
                          r"\u20ac\u2122]{1,3}")
# Half-converted pairs: the accented letter already right, followed by the second byte of its UTF-8
# form ('má¡ximas', 'señ±ales').
_HALF_RE = re.compile("|".join(
    f"(?<={ch}){re.escape(ch.encode('utf-8')[1:].decode('latin-1'))}" for ch in "áéíóúñ"))


def _to_bytes(text: str) -> bytes:
    out = bytearray()
    for ch in text:
        try:
            out += ch.encode("cp1252")
        except UnicodeEncodeError:
            out += ch.encode("latin-1")
    return bytes(out)


def repair_encoding(text: str) -> tuple[str, bool]:
    """Fix UTF-8 text that was decoded as Latin-1/cp1252 ('seÃ±ales' -> 'señales').

    Works per run of broken characters, so text that is already correct ('señales') and text that
    mixes both forms in one line are both safe. Returns (text, changed).
    """
    changed = False

    def fix(match: re.Match) -> str:
        nonlocal changed
        try:
            good = _to_bytes(match.group()).decode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            return match.group()
        changed = True
        return good

    text = _MOJIBAKE_RE.sub(fix, text)
    if _HALF_RE.search(text):
        text, changed = _HALF_RE.sub("", text), True
    return text, changed


# Closed vocabulary. First match wins; tested on the normalized, repaired description.
# Derived from the 77 articles seen in the 2026-08-06 lists, plus the old numbering ('1/103/2A', '1/106')
# and its short wordings, which most rows approved up to February 2024 carry. Nothing in them concerns
# alcohol or bus lanes (those are handled by other acts), so there is no such category.
_CATEGORIAS = [
    ("patente_deuda", re.compile(r"DEUDA DE PATENTE")),
    ("exceso_velocidad", re.compile(r"VELOCIDAD|\bNO REDUCE VEL\b")),
    # 'Cruzar o girar con luz roja' is the offence; any other LUZ is equipment of the vehicle
    ("luz_roja", re.compile(r"SENALES LUMINOSAS|\b(?:CRUZ|GIR)\w+ .{0,20}\bLUZ ROJA")),
    ("senalizacion_maniobras", re.compile(r"\bINGRESA (?:A|DE) GARAJE")),      # a manoeuvre, not parking
    ("zona_exclusion", re.compile(r"ZONA DE EXCLUSION|CIRC PROHIB")),
    ("estacionamiento", re.compile(r"(?<!FRENO DE )\bESTACION|\bESTAC\b|\bEST\b|GARAJE|CONTENEDOR"
                                   r"|TICKET VENCIDO|SIN ESPACIO PARA MANIOBRAR")),
    ("licencia", re.compile(r"LICENCIA|\bLIC\b\.? COND")),
    ("documentacion", re.compile(r"DOCUMENTACION|INSPECCION TECNICA|NO LLEVA LIC\.? O DIV|VEHIC\S* A INSP")),
    ("celular", re.compile(r"CELULAR")),
    ("cinturon_casco", re.compile(r"CASCO|CINTURON|RETENCION INFANTIL|ASIENTO DELANTERO|CHALECO|ACOMPANANTE"
                                  r"|ELEMENTOS REFLECTIV|SIST\.? RET\.? INF")),
    ("matricula", re.compile(r"PLACA|MATRICULAS? NO (?:VIGENTE|ORIGINAL)")),
    ("luces_equipamiento", re.compile(
        r"\bLUZ|LUCES|FAROS|LAMPARAS|ESPEJO|SILENCIADOR|ESCAPE|CUBIERTAS|FRENOS?\b|LETREROS|SENALAR INCORRECTAMENTE"
        r"|\bCARECER DE\b|PARA ?GOLPE|PARABRISAS|MALETIN|CONTAMINANTES|SALIENTE"
        r"|\bCOND(?:IC\w*)?\.? ANTIRREGLAM|EXCESO DE HUMO|CARROCERIA|\bLUMINOSO EN MALAS")),
    ("senalizacion_maniobras", re.compile(
        r"SENALAMIENTO|CARTEL|PREFERENCIA|CONTRAMANO|SENTIDO CONTRARIO|GIRO|/GIRAR|PARA GIRAR|MARCHA|ADELANTA(?:R|RSE|MIENTO)?\b|DISTANCIA"
        r"|\bSENDAS?\b|ROTONDA|CICLOVIA|PASO A NIVEL|MOVIMIENTO EN FORMA INSEGURA|CEDA EL PASO|CAMBIO DE FRENTE|CIRCULAR POR IZQUIERDA")),
    ("conducta", re.compile(r"IMPRUDENCIA|SIN CUIDADO|PERSONAL INSPECTIVO|SENAS DE FUNC|DESOBEDIENCIA|\bDESOB\b")),
    ("abandono_obstruccion", re.compile(r"ABANDONADO|OBSTACULICEN|OBSTRUYE|GUINCHADO|\bACERAS?\b|BASURA")),
]
CATEGORIAS = tuple(dict.fromkeys(name for name, _ in _CATEGORIAS)) + ("otros",)
# Used only when the description matches nothing (a typo in the source: 'Superar las máximas
# permitidas', 'documentacióin'): the article decides. Prefix match on the printed article.
_ARTICULO_CATEGORIA = [
    ("7007", "patente_deuda"), ("13.3.", "exceso_velocidad"), ("15.4", "luz_roja"),
    ("18.", "estacionamiento"), ("3.1.", "licencia"), ("4.1.", "documentacion"),
]
# The old speeding articles 1/103/2A, 2B and 2C are not here: their rows only say 'Exceso de velocidad', so the
# range is not stated and the band stays null (v_multas_ranking_* count them in n_velocidad_sin_banda).
_ARTICULO_BANDA = {"13.3.A": "hasta_20", "13.3.B": "21_a_30", "13.3.C": "31_a_doble", "13.3.D": "doble_o_mas"}
REGIMENES = ("transito", "sucive_patente")
_BANDAS = [
    ("hasta_20", re.compile(r"HASTA 20")),
    ("21_a_30", re.compile(r"ENTRE 21 Y 30")),
    ("31_a_doble", re.compile(r"ENTRE 31")),
    ("doble_o_mas", re.compile(r"DOBLE O MAS")),
]


def categoria(descripcion: str | None, articulo: str | None = None) -> str:
    text = norm_text(descripcion or "")
    for name, pattern in _CATEGORIAS:
        if pattern.search(text):
            return name
    art = (articulo or "").upper()
    for prefix, name in _ARTICULO_CATEGORIA:
        if art and (art == prefix or (prefix.endswith(".") and art.startswith(prefix))):
            return name
    return "otros"


def banda_velocidad(descripcion: str | None, articulo: str | None = None) -> str | None:
    """Speed band of a speeding fine, as the description states it (km/h over the limit).

    When the description is damaged, the article gives it (13.3.A to 13.3.D are the four bands).
    """
    text = norm_text(descripcion or "")
    if "VELOCIDAD" in text:
        for name, pattern in _BANDAS:
            if pattern.search(text):
                return name
    if "VELOCIDAD" in text or categoria(descripcion, articulo) == "exceso_velocidad":
        return _ARTICULO_BANDA.get((articulo or "").upper())
    return None


def regimen(categoria_: str) -> str:
    """Legal base of the row: the traffic ordinance, or the SUCIVE fine for unpaid patente."""
    return "sucive_patente" if categoria_ == "patente_deuda" else "transito"


def plate_shape(matricula: str) -> str:
    return re.sub(r"\d", "9", re.sub(r"[A-Z]", "A", matricula))


def _ur(raw: str | None) -> float | None:
    if not raw or raw == ".":
        return None
    try:
        return float(raw.replace(",", "."))
    except ValueError:
        return None


@dataclass(frozen=True)
class MultaRow:
    fila: int
    matricula: str
    matricula_raw: str
    forma: str
    articulo: str
    descripcion: str
    categoria: str
    banda_velocidad: str | None
    monto_ur: float | None
    descargos: str | None
    reparada: bool
    dudosa: bool
    raw_line: str
    regimen: str = "transito"


@dataclass
class MultasDoc:
    layout: str
    lote: str | None
    lineas_tabla: int = 0
    fila_max: int | None = None
    filas_duplicadas: int = 0
    lineas_no_fila: int = 0
    total_declarado: int | None = None
    rows: list[MultaRow] = field(default_factory=list)
    unparsed: list[str] = field(default_factory=list)     # lines of the table area that are not a row

    @property
    def filas(self) -> int:
        return len(self.rows)

    @property
    def filas_reparadas(self) -> int:
        return sum(row.reparada for row in self.rows)

    @property
    def filas_dudosas(self) -> int:
        return sum(row.dudosa for row in self.rows)

    @property
    def completo(self) -> bool:
        """Every line of the table became a row, numbering has no gaps, and any stated total matches.

        Rows recovered from a defect of the source count as rows; `filas_dudosas` says how many.
        """
        return (
            self.filas > 0
            and self.filas == self.lineas_tabla
            and self.filas == self.fila_max
            and self.filas_duplicadas == 0
            and (self.total_declarado is None or self.total_declarado == self.filas)
        )


def parse_row(line: str, *, has_descargos: bool | None = None, fila_esperada: int | None = None) -> MultaRow | None:
    """One table line -> MultaRow, or None when the line is not a fine row.

    `fila_esperada` is the row number the table position calls for. It is needed to accept a line
    whose number is missing, and it must agree with a number printed without its dot.
    """
    fixed, reparada = repair_encoding(line)
    dudosa = False
    start = _ROW_START_RE.match(fixed)
    fila = int(start.group("fila")) if start else None
    if not start:
        start = _ROW_NO_DOT_RE.match(fixed)
        if start:
            fila = int(start.group("fila"))
            if fila_esperada is not None and fila != fila_esperada:
                return None
        elif fila_esperada is not None:
            start = _ROW_NO_NUMBER_RE.match(fixed)
            fila = fila_esperada
        if not start:
            return None
        dudosa = True
    rest = start.group("rest")
    head = _HEAD_RE.match(rest)
    if not head:
        head = _HEAD_RE.match(_ART_SPACE_RE.sub(r"\1\2", rest, count=1))
        dudosa = True
    if not head:
        return None
    plate_raw = head.group("plate").strip(" -")
    repeated = _PLATE_REPEATED_RE.match(plate_raw)
    dudosa = dudosa or repeated is not None
    matricula = norm_matricula(repeated.group(1) if repeated else plate_raw)
    if not matricula or (len(matricula) > 10 and matricula != SIN_MATRICULA):
        return None
    tail = head.group("tail")
    descargos = None
    order = (_TAIL_DASH_RE, _TAIL_SPACE_RE) if has_descargos in (True, None) and tail.rstrip().endswith(
        ("No", "Sí", "Si", "SI", "NO", "-")) else (_TAIL_SPACE_RE, _TAIL_DASH_RE)
    match = None
    for pattern in order:
        match = pattern.match(tail)
        if match:
            break
    if match is None:
        match = _TAIL_GLUED_RE.match(tail)       # 'regulado2': the UR glued to the text
        dudosa = True
    if match is None:
        desc, ur = tail.strip(), None            # keep the plate even when the tail is unreadable
        dudosa = True                            # (in the UR layouts this is a row printed without its UR)
    else:
        desc, ur = match.group("desc").strip(), _ur(match.group("ur"))
        if match.re is _TAIL_DASH_RE:
            descargos = match.group("desc2") or None
    desc = re.sub(r"\bIugar\b", "lugar", desc).strip(" -")    # typing noise in the source: capital I for l
    articulo = head.group("art").upper()
    cat = categoria(desc, articulo)
    return MultaRow(
        fila=fila, matricula=matricula, matricula_raw=plate_raw,
        forma="SIN MATRICULA" if matricula == SIN_MATRICULA else plate_shape(matricula), articulo=articulo,
        descripcion=desc, categoria=cat, banda_velocidad=banda_velocidad(desc, articulo),
        monto_ur=ur, descargos=descargos,
        reparada=reparada, dudosa=dudosa, raw_line=line, regimen=regimen(cat),
    )


def is_multas_doc(texto: str | None) -> bool:
    return bool(texto) and _HEADER_RE.search(texto) is not None


def parse_multas(texto: str, resumen: str | None = None) -> MultasDoc | None:
    """Parse the fines table of one resolution. None when the text has no such table."""
    header = _HEADER_RE.search(texto or "")
    if not header:
        return None
    layout = " ".join(header.group().split())
    lote = _LOTE_RE.search(resumen or "")
    doc = MultasDoc(layout=layout, lote=lote.group(1) if lote else None)
    has_descargos = "descargos" in layout.lower()
    seen: set[int] = set()
    for line in texto[header.end():].split("\n"):
        if not line.strip():
            continue
        if _END_RE.match(line):
            break
        doc.lineas_tabla += 1
        row = parse_row(line, has_descargos=has_descargos, fila_esperada=(doc.fila_max or 0) + 1)
        if row is None:
            doc.lineas_no_fila += 1
            doc.unparsed.append(line)
            total = _TOTAL_RE.search(line)
            if total and not _ROW_START_RE.match(line):
                doc.total_declarado = int(total.group(1))
                doc.lineas_tabla -= 1          # a totals line is not a fine
                doc.lineas_no_fila -= 1
            continue
        expected = (doc.fila_max or 0) + 1
        if row.fila in seen and str(expected).startswith(str(row.fila)):
            row = replace(row, fila=expected, dudosa=True)       # the last digits of its number are lost
        if row.fila in seen:
            doc.filas_duplicadas += 1
            continue
        seen.add(row.fila)
        doc.fila_max = max(doc.fila_max or 0, row.fila)
        doc.rows.append(row)
    _mend_gaps(doc, has_descargos)
    return doc


def _mend_gaps(doc: MultasDoc, has_descargos: bool) -> None:
    """Rows whose number is followed by a gap of one: the line may hold two rows joined by the source."""
    if doc.lineas_no_fila or not doc.rows:
        return                                   # the gap is explained by a line that was not understood
    rows: list[MultaRow] = []
    for row, following in zip(doc.rows, [*doc.rows[1:], None]):
        if following is None or following.fila <= row.fila + 1:
            rows.append(row)
            continue
        own = re.search(r"(?i)\bart\b", row.raw_line)            # past the row's own number and plate
        cuts = list(_FUSED_RE.finditer(row.raw_line, own.end())) if own else []
        if following.fila == row.fila + 2 and len(cuts) == 1:
            first = parse_row(row.raw_line[:cuts[0].start()], has_descargos=has_descargos, fila_esperada=row.fila)
            second = parse_row(row.raw_line[cuts[0].start():], has_descargos=has_descargos, fila_esperada=row.fila + 1)
            if first and second:
                rows += [replace(r, dudosa=True, raw_line=row.raw_line) for r in (first, second)]
                doc.lineas_tabla += 1            # one printed line, two rows of the table
                continue
        rows.append(replace(row, dudosa=True))   # its tail may belong to the lost row
    doc.rows = rows
