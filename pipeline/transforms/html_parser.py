"""Parse one raw resolution page (Lotus Domino HTML, ISO-8859-1) into clean fields.

Two sources inside the page, in order of trust:

1. Hidden form fields at the end of the form (Res_Numero, Res_NroExp, Res_NomDep, Res_Tema,
   Res_Resumen, Res_DiaAprob/MesAprob/AnioAprob, Firma_*/Cargo_*). They are the Domino
   document items, unformatted, so they are preferred.
2. The visible content in <div id="cuerpores">: a header block (number, expediente,
   departamento, fecha, tema, resumen) followed by the body, which starts at the
   "Montevideo, 21 de Diciembre de 2026.-" dateline and ends with the signature line(s).
   Used for `texto` always, and for the other fields when a hidden field is missing.

A field that cannot be found is None. No body text raises ParseError.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from pipeline.config import settings


class ParseError(ValueError):
    """The page does not contain a recognizable resolution body."""


@dataclass
class ParsedResolucion:
    numero: str | None
    expediente: str | None
    departamento: str | None
    tema: str | None
    fecha: str | None      # ISO yyyy-mm-dd (Fecha de Aprobación)
    resumen: str | None
    texto: str             # clean body: dateline/VISTO through the signature
    firmante: str | None   # "Name, Title" per signer, joined with "; "


CELL_SEP = " | "
SIGNER_SEP = "; "

_SKIP_TAGS = {"script", "style", "map", "area", "noscript", "head", "title", "select", "option",
              "textarea", "button", "input", "img"}
_BLOCK_TAGS = {"div", "p", "center", "blockquote", "ul", "ol", "li", "dl", "dt", "dd", "pre",
               "h1", "h2", "h3", "h4", "h5", "h6", "form", "body", "html", "tbody", "thead",
               "tfoot", "caption", "address", "section", "article"}
_WS_RE = re.compile(r"[ \t\r\f\v\u00a0\u200b]+")
_HIDDEN_STYLE_RE = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden", re.IGNORECASE)
_DATELINE_RE = re.compile(r"^Montevideo\s*,\s*\d{1,2}\s+de\s+\w+\s+de\s+\d{4}", re.IGNORECASE)
_VISTO_RE = re.compile(r"^\W{0,3}VISTOS?\b")
_NUMERO_RE = re.compile(r"\d+(?:/\d+)+")
_EXPEDIENTE_RE = re.compile(r"\d{4}-\d{4}-\d{2}-\d{6}")
# Hidden signature fields, in the order they are printed. The *Igdoc variants are what current
# documents fill; the plain ones are kept for older templates. Director = delegated resolutions.
_SIGNER_FIELDS = [
    ("Firma_Intendente", "Cargo_Intendente"),
    ("Firma_IntendenteIgdoc", "Cargo_IntendenteIgdoc"),
    ("Firma_Secretario", "Cargo_Secretario"),
    ("Firma_SecretarioIgdoc", "Cargo_SecretarioIgdoc"),
    ("Firma_Director", "Cargo_Director"),
]


def _squash(text: str) -> str:
    return _WS_RE.sub(" ", text).strip()


def _clean_lines(text: str) -> list[str]:
    """Normalize whitespace: one paragraph per line, no blank lines, no nbsp runs."""
    lines = (_squash(line) for line in text.split("\n"))
    return [line for line in lines if line]


# --- HTML -> text ---------------------------------------------------------------------------

def _direct_rows(table: Tag) -> list[Tag]:
    rows = []
    for child in table.children:
        if not isinstance(child, Tag):
            continue
        if child.name == "tr":
            rows.append(child)
        elif child.name in ("tbody", "thead", "tfoot"):
            rows.extend(c for c in child.children if isinstance(c, Tag) and c.name == "tr")
    return rows


def _direct_cells(row: Tag) -> list[Tag]:
    return [c for c in row.children if isinstance(c, Tag) and c.name in ("td", "th")]


def _render_table(table: Tag, out: list[str]) -> None:
    """One row per line, cells joined with ' | '.

    The page is built from layout tables too (spacer cells, one real cell per row). A row with
    at most one non-empty cell is treated as layout and rendered as a normal block, so its
    paragraphs and nested tables survive. A row with two or more non-empty cells is data:
    every cell is flattened to a single line and empty cells are kept, so columns stay aligned.
    """
    rows = _direct_rows(table)
    if not rows:  # malformed table without <tr>: just render whatever is inside
        _render_children(table, out)
        return
    for row in rows:
        cells = _direct_cells(row)
        rendered = []
        for cell in cells:
            buf: list[str] = []
            _render_children(cell, buf)
            rendered.append("".join(buf))
        non_empty = [text for text in rendered if _squash(text.replace("\n", " "))]
        out.append("\n")
        if len(non_empty) >= 2:
            out.append(CELL_SEP.join(" ".join(_clean_lines(text)) for text in rendered))
        elif non_empty:
            out.append(non_empty[0])
        out.append("\n")


def _render_children(node: Tag, out: list[str]) -> None:
    for child in node.children:
        if isinstance(child, Comment):
            continue
        if isinstance(child, NavigableString):
            # Source line breaks are not meaningful in HTML; only tags break lines.
            out.append(str(child).replace("\n", " ").replace("\r", " "))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name.lower()
        if name in _SKIP_TAGS or _HIDDEN_STYLE_RE.search(child.get("style") or ""):
            # display:none blocks are not part of the text; pasted documents carry e.g.
            # <div id="sconnect-is-installed" style="display: none;">2.16.1.0</div>.
            continue
        if name == "br" or name == "hr":
            out.append("\n")
        elif name == "table":
            _render_table(child, out)
        elif name in ("tr", "td", "th"):  # stray cells outside a table
            out.append("\n")
            _render_children(child, out)
            out.append("\n")
        elif name in _BLOCK_TAGS:
            out.append("\n")
            _render_children(child, out)
            out.append("\n")
        else:
            _render_children(child, out)


def _to_lines(node: Tag) -> list[str]:
    out: list[str] = []
    _render_children(node, out)
    return _clean_lines("".join(out))


# --- field helpers --------------------------------------------------------------------------

def _hidden_fields(soup: BeautifulSoup) -> dict[str, str]:
    fields: dict[str, str] = {}
    for tag in soup.find_all("input"):
        name = tag.get("name")
        if not name or (tag.get("type") or "").lower() != "hidden":
            continue
        value = _squash((tag.get("value") or "").replace("\n", " "))
        if value and name not in fields:
            fields[name] = value
    return fields


def _iso_date(year, month, day) -> str | None:
    try:
        y, m, d = int(year), int(month), int(day)
    except (TypeError, ValueError):
        return None
    if not (1900 <= y <= 2100 and 1 <= m <= 12 and 1 <= d <= 31):
        return None
    return f"{y:04d}-{m:02d}-{d:02d}"


_LABELS = r"(Resoluci.n\s+N|Nro\.? de Expediente|Fecha de Aprobaci.n|Tema\s*:|Resumen\s*:)"


def _after_label(header: list[str], label_re: str, to_end: bool = False) -> str | None:
    """Text following a header label: the first non-empty chunk, or everything up to the body."""
    for i, line in enumerate(header):
        match = re.search(label_re, line, re.IGNORECASE)
        if not match:
            continue
        parts = [line[match.end():]]
        for nxt in header[i + 1:]:
            if not to_end and _squash(" ".join(parts)):
                break
            if re.match(_LABELS, nxt, re.IGNORECASE):
                break    # the next label: this field is empty (seen as tema = 'Resumen:')
            parts.append(nxt)
        value = _squash(" ".join(parts)).strip(" |")
        return value or None
    return None


def _header_fields(header: list[str]) -> dict[str, str | None]:
    """Fallback extraction from the visible header block (lines before the body)."""
    found: dict[str, str | None] = dict.fromkeys(
        ("numero", "expediente", "departamento", "tema", "fecha", "resumen"))
    text = "\n".join(header)

    match = re.search(r"Resoluci.n\s+N\S*\s*(" + _NUMERO_RE.pattern + ")", text, re.IGNORECASE)
    if match:
        found["numero"] = match.group(1)
    match = re.search(r"Expediente\s*:?\s*\|?\s*(" + _EXPEDIENTE_RE.pattern + ")", text, re.IGNORECASE)
    if match:
        found["expediente"] = match.group(1)
    match = re.search(r"Fecha de Aprobaci.n\s*:?\s*\|?\s*(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4})",
                      text, re.IGNORECASE)
    if match:
        found["fecha"] = _iso_date(match.group(3), match.group(2), match.group(1))
    found["tema"] = _after_label(header, r"^Tema\s*:")
    found["resumen"] = _after_label(header, r"^Resumen\s*:", to_end=True)
    # Departamento is the unlabeled cell printed to the left of "Fecha de Aprobación:".
    for line in header:
        match = re.match(r"^(.+?)\s*\|\s*Fecha de Aprobaci.n", line, re.IGNORECASE)
        if match and not re.search(_LABELS, match.group(1), re.IGNORECASE):
            found["departamento"] = _squash(match.group(1)) or None
            break
    return found


def _clean_signer_part(text: str) -> str:
    # Values come as "Name, " and "Title.-" (sometimes "Title..-").
    return _squash(text).rstrip(" ,;.-").strip()


def _signers(hidden: dict[str, str]) -> str | None:
    signers: list[str] = []
    for name_field, title_field in _SIGNER_FIELDS:
        name = _clean_signer_part(hidden.get(name_field, ""))
        if not name:
            continue
        title = _clean_signer_part(hidden.get(title_field, ""))
        signer = f"{name}, {title}" if title else name
        if signer not in signers:
            signers.append(signer)
    return SIGNER_SEP.join(signers) or None


# --- entry point ----------------------------------------------------------------------------

def parse_document(raw: bytes) -> ParsedResolucion:
    """Parse the raw bytes of one resolution page. Raises ParseError when there is no body."""
    if isinstance(raw, str):
        html = raw
    else:
        html = raw.decode(settings.SOURCE_ENCODING, errors="replace")
    soup = BeautifulSoup(html, "lxml")

    hidden = _hidden_fields(soup)
    cuerpo = soup.find(id="cuerpores")
    if cuerpo is None:
        raise ParseError("no <div id='cuerpores'> in document")
    lines = _to_lines(cuerpo)

    # Body starts at the dateline; if a document has none, at the first VISTO paragraph.
    start = next((i for i, line in enumerate(lines) if _DATELINE_RE.match(line)), None)
    if start is None:
        start = next((i for i, line in enumerate(lines) if _VISTO_RE.match(line)), None)
    if start is None:
        raise ParseError("no dateline or VISTO found in document body")
    header, body = lines[:start], lines[start:]
    if len(body) < 2:  # a dateline alone is not a resolution
        raise ParseError("document body is empty")
    texto = "\n".join(body)

    visible = _header_fields(header)

    numero = hidden.get("Res_Numero") or hidden.get("Res_NumeroVis") or visible["numero"]
    expediente = hidden.get("Res_NroExp") or visible["expediente"]
    departamento = hidden.get("Res_NomDep") or visible["departamento"]
    tema = hidden.get("Res_Tema") or visible["tema"]
    resumen = hidden.get("Res_Resumen") or visible["resumen"]
    # Res_FechaAprob is unreliable (seen as mm/dd/yyyy, dd/mm/yyyy and with a time), so the
    # date is built from the separate day/month/year items.
    fecha = (
        _iso_date(hidden.get("Res_AnioAprob"), hidden.get("Res_MesAprob"), hidden.get("Res_DiaAprob"))
        or _iso_date(hidden.get("Res_AnioAprobVis"), hidden.get("Res_MesAprobVis"),
                     hidden.get("Res_DiaAprobVis"))
        or visible["fecha"]
    )

    return ParsedResolucion(
        numero=numero or None,
        expediente=expediente or None,
        departamento=departamento or None,
        tema=tema or None,
        fecha=fecha,
        resumen=resumen or None,
        texto=texto,
        firmante=_signers(hidden),
    )
