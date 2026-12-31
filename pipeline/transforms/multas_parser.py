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

Pure functions, no database access. See docs/catalog/traffic-fines-study.md.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from pipeline.transforms.entity_extractor import norm_matricula, norm_text

PARSER = "multas-v1"

_HEADER_RE = re.compile(r"^\s*Matr[ií]cula\s+Art[ií]culo\b.*$", re.I | re.M)
_END_RE = re.compile(r"^\s*\d{1,2}\s*[º°o]?\s*\.\s*-")              # '2.- Notifíquese ...'
_ROW_START_RE = re.compile(r"^\s*(?P<fila>\d{1,6})\s*\.(?!\s*-)\s*(?P<rest>\S.*)$")
# plate, then 'ART. 13.3.A:' / 'Art 7007:' (a dash may glue the plate to it)
_HEAD_RE = re.compile(
    r"^(?P<plate>.+?)\s*-?\s*(?i:art)\.?\s*(?P<art>[\w./]*\w)\s*:\s*(?P<tail>.*)$"
)
_TAIL_DASH_RE = re.compile(r"^(?P<desc>.*?)\s*-\s*(?P<ur>\d+(?:[.,]\d+)?|\.)?\s*-\s*(?P<desc2>\S{0,3})\s*$")
_TAIL_SPACE_RE = re.compile(r"^(?P<desc>.*\S)\s+(?P<ur>\d+(?:,\d+)?)\s*$")
_TAIL_GLUED_RE = re.compile(r"^(?P<desc>.*[^\d\s,./-])(?P<ur>\d+(?:,\d+)?)\s*$")
_LOTE_RE = re.compile(r"ResolucionInterna_(\w+?)(?:\.txt)?(?=[\s.]|$)")
_TOTAL_RE = re.compile(r"(?i)\btotal(?:\s+de)?(?:\s+(?:multas|infracciones|registros|filas))?\s*:?\s*(\d{1,6})\b")

# UTF-8 lead byte followed by continuation bytes, as they look after a Latin-1 / cp1252 decode.
_MOJIBAKE_RE = re.compile(r"[\u00c2-\u00f4][\u0080-\u00bf\u0152\u0153\u0160\u0161\u0178\u017d\u017e\u0192"
                          r"\u02c6\u02dc\u2013\u2014\u2018-\u201e\u2020-\u2022\u2026\u2030\u2039\u203a"
                          r"\u20ac\u2122]{1,3}")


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

    return _MOJIBAKE_RE.sub(fix, text), changed


# Closed vocabulary. First match wins; tested on the normalized, repaired description.
# Derived from the 77 articles seen in the 2026-08-06 lists. Nothing in them concerns alcohol or
# bus lanes (those are handled by other acts), so there is no such category.
_CATEGORIAS = [
    ("patente_deuda", re.compile(r"DEUDA DE PATENTE")),
    ("exceso_velocidad", re.compile(r"VELOCIDAD")),
    ("luz_roja", re.compile(r"SENALES LUMINOSAS")),
    ("zona_exclusion", re.compile(r"ZONA DE EXCLUSION|CIRC PROHIB")),
    ("estacionamiento", re.compile(r"\bESTACION|\bEST\b|GARAJE")),
    ("licencia", re.compile(r"LICENCIA")),
    ("documentacion", re.compile(r"DOCUMENTACION|INSPECCION TECNICA")),
    ("celular", re.compile(r"CELULAR")),
    ("cinturon_casco", re.compile(r"CASCO|CINTURON|RETENCION INFANTIL|ASIENTO DELANTERO|CHALECO|ACOMPANANTE")),
    ("matricula", re.compile(r"PLACA")),
    ("luces_equipamiento", re.compile(
        r"\bLUZ|LUCES|FAROS|LAMPARAS|ESPEJO|SILENCIADOR|ESCAPE|CUBIERTAS|FRENOS|LETREROS|SENALAR INCORRECTAMENTE")),
    ("senalizacion_maniobras", re.compile(
        r"SENALAMIENTO|CARTEL|PREFERENCIA|CONTRAMANO|GIRO|MARCHA|ADELANTAR|DISTANCIA")),
    ("conducta", re.compile(r"IMPRUDENCIA|SIN CUIDADO|PERSONAL INSPECTIVO|DESOBEDIENCIA")),
    ("abandono_obstruccion", re.compile(r"ABANDONADO|OBSTACULICEN|GUINCHADO|ACERAS|BASURA")),
]
CATEGORIAS = tuple(name for name, _ in _CATEGORIAS) + ("otros",)
_BANDAS = [
    ("hasta_20", re.compile(r"HASTA 20")),
    ("21_a_30", re.compile(r"ENTRE 21 Y 30")),
    ("31_a_doble", re.compile(r"ENTRE 31")),
    ("doble_o_mas", re.compile(r"DOBLE O MAS")),
]


def categoria(descripcion: str | None) -> str:
    text = norm_text(descripcion or "")
    for name, pattern in _CATEGORIAS:
        if pattern.search(text):
            return name
    return "otros"


def banda_velocidad(descripcion: str | None) -> str | None:
    """Speed band of a speeding fine, as the description states it (km/h over the limit)."""
    text = norm_text(descripcion or "")
    if "VELOCIDAD" not in text:
        return None
    for name, pattern in _BANDAS:
        if pattern.search(text):
            return name
    return None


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
        """Every line of the table became a row, numbering has no gaps, and any stated total matches."""
        return (
            self.filas > 0
            and self.filas == self.lineas_tabla
            and self.filas == self.fila_max
            and self.filas_duplicadas == 0
            and (self.total_declarado is None or self.total_declarado == self.filas)
        )


def parse_row(line: str, *, has_descargos: bool | None = None) -> MultaRow | None:
    """One table line -> MultaRow, or None when the line is not a fine row."""
    fixed, reparada = repair_encoding(line)
    start = _ROW_START_RE.match(fixed)
    if not start:
        return None
    head = _HEAD_RE.match(start.group("rest"))
    if not head:
        return None
    plate_raw = head.group("plate").strip(" -")
    matricula = norm_matricula(plate_raw)
    if not matricula or len(matricula) > 10:
        return None
    tail = head.group("tail")
    dudosa = False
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
    else:
        desc, ur = match.group("desc").strip(), _ur(match.group("ur"))
        if match.re is _TAIL_DASH_RE:
            descargos = match.group("desc2") or None
    desc = re.sub(r"\bIugar\b", "lugar", desc).strip(" -")    # typing noise in the source: capital I for l
    return MultaRow(
        fila=int(start.group("fila")), matricula=matricula, matricula_raw=plate_raw,
        forma=plate_shape(matricula), articulo=head.group("art").upper(),
        descripcion=desc, categoria=categoria(desc), banda_velocidad=banda_velocidad(desc),
        monto_ur=ur, descargos=descargos,
        reparada=reparada, dudosa=dudosa, raw_line=line,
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
        row = parse_row(line, has_descargos=has_descargos)
        if row is None:
            doc.lineas_no_fila += 1
            doc.unparsed.append(line)
            total = _TOTAL_RE.search(line)
            if total and not _ROW_START_RE.match(line):
                doc.total_declarado = int(total.group(1))
                doc.lineas_tabla -= 1          # a totals line is not a fine
                doc.lineas_no_fila -= 1
            continue
        if row.fila in seen:
            doc.filas_duplicadas += 1
            continue
        seen.add(row.fila)
        doc.rows.append(row)
    if seen:
        doc.fila_max = max(seen)
    return doc
