"""Rule-based entity extraction for resolution text (extractor 'rules-v1').

Entities are join keys ("what else mentions this?"), so the rules favour normalization and
precision over recall: a persona or organizacion is only emitted when a strong cue anchors it
(funcionario/a, Sr./Dra., an adjacent C.I., the signature, a staff table row, a legal suffix,
"la empresa X", a RUT). Everything is regex + small word lists: no model, no dependencies.

tipo        valor_norm                        example
----------  --------------------------------  ---------------------------------------------
persona     uppercase, no accents, no title   'ANA LAURA PEREZ'
organizacion uppercase, no accents/punct,     'TRANSPORTES DEL SUR SA'
            legal suffix canonical
unidad      head + name, no accents, without  'SERVICIO GESTION DE RETRIBUCIONES', 'MUNICIPIO F',
            the 'de' after the head           'CENTRO COMUNAL ZONAL 18'
expediente  canonical dashed                  '2026-1071-98-000293'
resolucion  N/YY or N/YY/DDDD, N unpadded     '308/26', '972/26/5110'
norma       corpus + number                   'LEY 19889', 'DECRETO 35827', 'DIGESTO R.180.5',
                                              'TOCAF ART 33', 'CONSTITUCION ART 211'
ci          digits, no check digit            '4378965'
rut         12 digits                         '219999990013'
padron      digits                            '124653'
matricula   letters+digits                    'SBC1234'
monto       currency + amount, 2 decimals     'UYU 129777.30', 'USD 1500.00', 'UR 40.00'
licitacion  purchase code, or kind + number   'E178894', 'LP 415/2023'

rol: 'propio' (the resolution's own numero / expediente, and the Intendencia's own RUT), 'cita'
(other resolutions, expedientes and norms), 'funcionario', 'ciudadano', 'pasante', 'firmante',
'nomina' (a row in a staff table), 'proveedor', or '' when unknown.

A persona and its adjacent C.I. (and an organizacion and its RUT) share the same contexto
snippet, which contains both, so the link can be recovered without a schema change.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from functools import lru_cache

from pipeline.transforms.persona_fisica import has_legal_suffix, has_org_marker

EXTRACTOR = "rules-v1"

TIPOS = ("persona", "organizacion", "unidad", "expediente", "resolucion", "norma", "ci", "rut",
         "padron", "matricula", "monto", "licitacion")

# The Intendencia's own RUT shows up in every contract template; it is tagged 'propio'.
IMM_RUT = "211763350018"


@dataclass(frozen=True)
class Mention:
    tipo: str
    valor_norm: str
    nombre: str
    rol: str
    contexto: str
    inicio: int = field(default=-1, compare=False)     # first position in the summary, -1 when not named there


@dataclass
class _Hit:
    tipo: str
    valor_norm: str
    nombre: str
    rol: str
    start: int
    end: int
    src: int                 # index into the list of source texts
    linked: bool = False     # contexto was widened to include a linked entity
    weak: bool = False       # needs confirmation by another hit with the same key


# --------------------------------------------------------------------------- normalization

_WS = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def norm_text(text: str) -> str:
    """Uppercase, no accents, single spaces."""
    return _WS.sub(" ", strip_accents(text).upper()).strip()


def norm_ci(raw: str) -> str | None:
    """'4.378.965-1', '4378965', '43789651' -> '4378965' (the number without check digit).

    Uruguayan C.I. numbers have 6 or 7 digits plus a check digit. A check digit is recognized
    when it follows a hyphen or when the number has 8 digits.
    """
    raw = raw.strip()
    base, _, _dv = raw.partition("-")
    digits = re.sub(r"\D", "", base)
    if len(digits) == 8:
        digits = digits[:7]
    digits = digits.lstrip("0")
    return digits if 6 <= len(digits) <= 7 else None


def norm_rut(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw)
    return digits if len(digits) == 12 else None


_EXP_RE = re.compile(r"(?<![\d-])(\d{4})\s?-\s?(\d{4})\s?-\s?(\d{2})\s?-\s?(\d{6})(?![\d-])")


def norm_expediente(raw: str | None) -> str | None:
    m = _EXP_RE.search(raw or "")
    return "-".join(m.groups()) if m else None


def norm_resolucion(raw: str | None) -> str | None:
    """'0308/26' -> '308/26'; '972/26/5110' -> '972/26/5110'; '3897/2026' -> '3897/26'."""
    parts = re.sub(r"\s", "", raw or "").split("/")
    if len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        return None
    numero, year = parts[0].lstrip("0"), parts[1]
    if not numero or len(year) not in (2, 4) or (len(parts) == 3 and len(parts[2]) not in (3, 4)):
        return None
    out = [numero, year[-2:]]
    if len(parts) == 3:
        out.append(parts[2])
    return "/".join(out)


def norm_padron(raw: str) -> str | None:
    digits = re.sub(r"\D", "", raw).lstrip("0")
    return digits or None


def norm_matricula(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", raw.upper())


_SUFFIX_NORMS = [
    (re.compile(r"(?<![A-Z0-9])S\.?\s?A\.?\s?S\.?(?![A-Z0-9])"), "SAS"),
    (re.compile(r"(?<![A-Z0-9])S\.?\s?R\.?\s?L\.?(?![A-Z0-9])"), "SRL"),
    (re.compile(r"(?<![A-Z0-9])S\.?\s?A\.?(?![A-Z0-9])"), "SA"),
    (re.compile(r"(?<![A-Z0-9])(?:LTDA\.?|LIMITADA)(?![A-Z0-9])"), "LTDA"),
    (re.compile(r"(?<![A-Z0-9])SOCIEDAD ANONIMA(?![A-Z0-9])"), "SA"),
]
_ORG_PREFIX = re.compile(r"^(?:(?:LA|EL|UNA?)\s+)?(?:(?:EMPRESA|FIRMA|ONG|ASOCIACION CIVIL)\s+)*")
_ORG_ALIASES = {
    "TRIBUNAL DE CUENTAS DE LA REPUBLICA": "TRIBUNAL DE CUENTAS",
    "JUNTA DEPARTAMENTAL": "JUNTA DEPARTAMENTAL DE MONTEVIDEO",
    "BANCO DE PREVISION SOCIAL": "BPS",
    "UNIVERSIDAD DE LA REPUBLICA": "UDELAR",
    "INSTITUTO NACIONAL DEL COOPERATIVISMO": "INACOOP",
    "MINISTERIO DE DESARROLLO SOCIAL": "MIDES",
    "MINISTERIO DE TRANSPORTE Y OBRAS PUBLICAS": "MTOP",
    "COMPANIA URUGUAYA DE TRANSPORTES COLECTIVOS SA": "CUTCSA",
    "ADMINISTRACION NACIONAL DE COMBUSTIBLES": "ANCAP",
    "ADMINISTRACION NACIONAL DE COMBUSTIBLES ALCOHOL Y PORTLAND": "ANCAP",
    "DIRECCION GENERAL IMPOSITIVA": "DGI",
    "BANCO DE SEGUROS DEL ESTADO": "BSE",
}


def norm_org(name: str) -> str:
    """Uppercase, no accents or punctuation, canonical legal suffix, no generic prefix."""
    text = norm_text(name)
    for pattern, canonical in _SUFFIX_NORMS:
        text = pattern.sub(f" {canonical} ", text)
    text = _WS.sub(" ", re.sub(r"[^A-Z0-9&]+", " ", text)).strip()
    text = _ORG_PREFIX.sub("", text).strip()
    return _ORG_ALIASES.get(text, text)


_PERSON_TITLES = {
    "SR", "SRA", "SRES", "SRAS", "SRTA", "DR", "DRA", "ING", "ARQ", "CR", "CRA", "ESC", "LIC",
    "MAG", "SOC", "PROF", "PSIC", "MTRO", "MTRA", "TEC", "PROC", "AGR", "AGRIMENSOR",
    "AGRIMENSORA", "AGRONOMO", "AGRONOMA", "FUNCIONARIO", "FUNCIONARIA", "CIUDADANO",
    "CIUDADANA", "SENOR", "SENORA", "DON", "DONA",
}


def norm_persona(name: str) -> str:
    """Uppercase, no accents, no titles: 'Sra. María Peña' -> 'MARIA PENA'."""
    tokens = [t for t in re.split(r"[\s,]+", norm_text(name).replace(".", " ")) if t]
    while tokens and tokens[0] in _PERSON_TITLES:
        tokens.pop(0)
    return " ".join(tokens)


_COLON_MILLIONS_RE = re.compile(r"^(\d{1,3}(?::\d{3})+),(\d{3})(?=,|$)")


def norm_monto(currency: str, number: str) -> str | None:
    """('$', '1.283. 293, 00') -> 'UYU 1283293.00'. '.' and ':' group thousands, ',' is decimal."""
    cur = norm_text(currency).replace(".", "").replace(" U", "U")
    cur = {"$": "UYU", "$U": "UYU", "U$S": "USD", "US$": "USD", "USD": "USD", "€": "EUR",
           "UR": "UR", "UI": "UI", "UNIDADES REAJUSTABLES": "UR",
           "UNIDADES INDEXADAS": "UI"}.get(cur)
    number = re.sub(r"\s", "", number)
    # old notation with ':' for the millions and ',' for the thousands: '20:097,792,00' is 20 097 792.00
    number = _COLON_MILLIONS_RE.sub(r"\1.\2", number)
    whole, _, dec = number.partition(",")
    if not dec and re.search(r"\.\d{1,2}$", whole) and not re.search(r"\.\d{3}$", whole):
        whole, _, dec = whole.rpartition(".")
    whole = re.sub(r"\D", "", whole).lstrip("0") or "0"
    dec = (re.sub(r"[oO]", "0", dec) + "00")[:2]
    if cur is None or not dec.isdigit():
        return None
    return f"{cur} {whole}.{dec}"


# --------------------------------------------------------------------------- building blocks

_U = "A-ZÁÉÍÓÚÑÜÇÀÈÌÒÙÂÊÎÔÛÄËÏÖÃÕ"
_LO = "a-záéíóúñüçàèìòùâêîôûäëïöãõ"
_TC = rf"[{_U}](?:['’][{_U}])?[{_LO}]+(?:-[{_U}][{_LO}]+)?"          # Title-case word
_UC = rf"[{_U}]{{2,}}"                                  # ALL-CAPS word
_NTOK = rf"(?:{_TC}|{_UC})"
_NPART = r"(?:de[ ]la|de[ ]los|de[ ]las|del|de|da|di|dos|DE[ ]LA|DE[ ]LOS|DEL|DE)"
_NAME = rf"{_NTOK}(?:[ ]+(?:{_NPART}[ ]+)?{_NTOK}){{0,5}}"
# "Nº", "N°", "N.º", "No.", "Nro.", "Nos.", "Núm."
_NUM = r"(?:(?:N(?:ro|[úu]m|\.?[°ºo])?s?\.?|#)\s*)?"

_TITLE = (r"(?:(?i:sr(?:es)?|sras?|srta|dra?|ing|arq|cra?|esc|lic|mag|soc|prof|psic|mtr[oa]|t[eé]c|proc)\.)")
_TITLE_WORD = r"(?i:se[ñn]or(?:es|as|a)?)(?=[ ])"
_TITLE_EXTRA = r"(?:(?i:agr(?:imensor[a]?|[oó]nom[oa])?\.?|civil|qu[ií]m\.?)[ ]+)?"

# Words that end a person name (normalized). Role words, structure words, prepositions.
_NAME_STOP = set("""
ESCRIBANAS ANALISTA EDILES DIRECTORES GERENTES REPRESENTANTE INTEGRANTES MIEMBROS VECINOS PROPIETARIOS PERMISARIOS ILUSTRE DISPUESTA DISPUESTO GERENCIA CAMARA
A AL ANTE CON CONTRA DESDE EN ENTRE HACIA HASTA PARA POR SEGUN SIN SOBRE TRAS QUIEN QUIENES QUE
CUYA CUYO COMO Y E O U EL LA LOS LAS LO UN UNA SE SU SUS ES NO SI
ALCALDE ALCALDESA INTENDENTE INTENDENTA DIRECTOR DIRECTORA DIR ASESOR ASESORA SECRETARIO
SECRETARIA PROSECRETARIO PROSECRETARIA COORDINADOR COORDINADORA PRESIDENTE PRESIDENTA JEFE JEFA
GERENTE MINISTRO MINISTRA EDIL EDILA CONTADOR CONTADORA ESCRIBANO ESCRIBANA ABOGADO ABOGADA
FISCAL JUEZ JUEZA INSPECTOR INSPECTORA DELEGADO DELEGADA TITULAR SUPLENTE ALTERNO ALTERNA
INTERINO INTERINA GENERAL MUNICIPAL MUNICIPALES DEPARTAMENTAL DEPARTAMENTO DIVISION SERVICIO
SERVICIOS UNIDAD MUNICIPIO INTENDENCIA MONTEVIDEO URUGUAY REPUBLICA JUNTA TRIBUNAL CI RUT
RESOLUCION EXPEDIENTE VISTO RESULTANDO CONSIDERANDO RESUELVE AGRIMENSOR PRESUPUESTADO
PRESUPUESTADA CONTRATADO CONTRATADA OTROS OTRAS OTRO OTRA CITADO CITADA REFERIDO REFERIDA
MENCIONADO MENCIONADA INTERESADO INTERESADA FUNCIONARIO FUNCIONARIA FUNCIONARIOS FUNCIONARIAS
CIUDADANO CIUDADANA SR SRA SRES DR DRA ING ARQ CR CRA ESC LIC MAG PROF NOMBRE APELLIDO DESTINO
CARGO GRADO NIVEL CARRERA ESCALAFON SUBESCALAFON CONDUCCION JEFATURA DIRECCION OBRERO
ADMINISTRATIVO ADMINISTRATIVA PROFESIONAL TECNICO TECNICA DOCENTE CULTURAL ESPECIALISTA
EMPRESA FIRMA COOPERATIVA ASOCIACION SOCIEDAD FUNDACION CLUB FACULTAD UNIVERSIDAD INSTITUTO
MINISTERIO BANCO ESTADO NACIONAL DIGESTO VOLUMEN ARTICULO LEY DECRETO TOCAF IDEM SA SRL LTDA
""".split())
_NAME_PARTICLES = {"DE", "DEL", "DA", "DI", "DOS"}


def _person_tokens(raw: str, *, backward: bool = False) -> list[str]:
    """Clean a candidate name into its tokens, or [] if it does not look like a person."""
    tokens = [t for t in raw.replace(",", " ").split() if t]
    normed = [norm_text(t).strip(".") for t in tokens]
    if backward:  # junk is on the left: keep what follows the last stop word
        cut = 0
        for i, word in enumerate(normed):
            follows_de = i > 0 and normed[i - 1] == "DE"
            if word in _NAME_STOP and not (word in ("LA", "LOS", "LAS") and follows_de):
                cut = i + 1
        tokens, normed = tokens[cut:], normed[cut:]
        tokens, normed = tokens[-6:], normed[-6:]
    else:         # junk is on the right: stop at the first stop word
        for i, word in enumerate(normed):
            follows_de = i > 0 and normed[i - 1] == "DE"
            if word in _NAME_STOP and not (word in ("LA", "LOS", "LAS") and follows_de):
                tokens, normed = tokens[:i], normed[:i]
                break
    particles = _NAME_PARTICLES | {"LA", "LOS", "LAS"}
    while normed and normed[0] in particles:
        tokens, normed = tokens[1:], normed[1:]
    while normed and normed[-1] in particles:
        tokens, normed = tokens[:-1], normed[:-1]
    real = [w for w in normed if w not in particles]
    if not 2 <= len(real) <= 6:
        return []
    return tokens


def _display_person(tokens: list[str]) -> str:
    out = []
    for token in tokens:
        if token.isupper() and len(token) > 1:
            low = token.lower()
            token = low if norm_text(token) in _NAME_PARTICLES | {"LA", "LOS", "LAS"} else low.capitalize()
        out.append(token)
    return " ".join(out)


def _snippet(text: str, start: int, end: int, margin: int = 55) -> str:
    a, b = max(0, start - margin), min(len(text), end + margin)
    if a > 0:
        space = text.find(" ", a, start)
        a = space + 1 if space != -1 else a
    if b < len(text):
        space = text.rfind(" ", end, b)
        b = space if space != -1 else b
    return _WS.sub(" ", text[a:b]).strip()


# --------------------------------------------------------------------------- identifiers

_CI_RE = re.compile(
    r"(?<![\w.])(?:C\.[ ]?I\.?|CI|[Cc][eé]dula(?:[ ]de[ ][Ii]dentidad)?)(?![\w])\s*" + _NUM + r":?\s*"
    r"(?P<num>\d\.\d{3}\.\d{3}|\d{3}\.\d{3}|\d{6,8})(?P<dv>[ ]?-[ ]?\d)?(?![\d])"
)
_RUT_RE = re.compile(
    r"(?<![\w.])R\.?U\.?T\.?(?![\w])\s*" + _NUM + r":?\s*(?P<num>\d(?:[ .]?\d){11})(?![\d])"
)
_RESOL_ONE = r"\d{1,5}/\d{2,4}(?:/\d{3,4})?(?![/\d])"
_RESOL_RE = re.compile(
    r"(?i:\bresoluci[oó]n(?:es)?)\s*" + _NUM + rf"(?P<list>{_RESOL_ONE}(?:\s*(?:,|y|e)\s*{_NUM}{_RESOL_ONE})*)"
)
_PADRON_ONE = r"(?:\d{1,3}(?:\.\d{3})+|\d{1,7})(?![\d])"
_PADRON_RE = re.compile(
    r"(?i:\bpadr[oó]n(?P<plural>es)?)\s*" + _NUM
    + rf"(?P<list>{_PADRON_ONE}(?:\s*(?:,|(?i:y|e|al))\s*{_PADRON_ONE})*)"
)
_MATRICULA_CUE_RE = re.compile(
    r"(?i:\bmatr[ií]culas?)\s*" + _NUM + r"(?P<plate>[A-Z]{3}[ -]?\d{4}|[A-Z]{2}[ -]?\d{4,6})(?![\d])"
)
_MATRICULA_MVD_RE = re.compile(r"(?<![\w/])(?P<plate>S[A-Z]{2}[ ]?\d{4})(?![\w/])")
_MATRICULA_NOT = {"SIR"}

# First alternative: ':' for the millions with ',' for the thousands ('20:097,792,00'), an old notation that the
# general form would cut at the first comma.
_MONEY_NUM = (r"\d{1,3}(?::\d{3})+,\d{3}(?:,(?:\d{2}|[oO]{2}))?(?!\d)"
              # '3.498.20', '970.632.00': the last dot, before two final digits, is the decimal point
              r"|\d{1,3}(?:[.:]\d{3})+\.\d{2}(?![\d.,:])"
              r"|\d{1,3}(?:[ ]?[.:][ ]?\d{3})+(?:[ ]?,[ ]?(?:\d{2}|[oO]{2}))?(?!\d)"
              # 'UR 942.77': a dot before two final digits is a decimal point
              r"|\d{1,6}\.\d{1,2}(?![\d.,:])"
              # never the first digits of a mistyped number: '2:7000.000,oo' is left unread, not read as 2
              r"|\d+(?:,(?:\d{1,2}|[oO]{2}))?(?!\d|:\d|\.\d)")
_MONTO_RES = [
    re.compile(rf"(?P<cur>U\$S|US\$|USD|\$(?<![A-Za-z]\$)[ ]?U(?=[ ]?\d)|\$(?:(?<![A-Za-z]\$)|(?<=\b[dD][eE]\$))|€)[ ]?(?P<num>{_MONEY_NUM})"),
    re.compile(rf"(?<![\w.])(?P<cur>U\.?R\.?|U\.?I\.?)\)?[ ]+(?P<num>{_MONEY_NUM})"),
    re.compile(rf"(?<![\w.,])(?P<num>{_MONEY_NUM})[ ]+(?P<cur>UR|UI|U\.R\.|U\.I\.|Unidades[ ]Reajustables|Unidades[ ]Indexadas)(?![\w])"),
]

# Bank account numbers are printed like amounts ('C.A: $ 110656371- 00001', or a '$ 3077540600'
# cell under a 'Nro de Cuenta' column): they are not money.
_CUENTA_CUE_RE = re.compile(
    r"(?i)(?:\bC[.:][ ]?[AC]\b[.:]?|\bcta\b\.?|\bcuenta(?:[ ]corriente)?|\bcaja[ ]de[ ]ahorros?)"
    r"[ ]*(?:N\S{0,3}[ ]*)?:?[ ]*$"
)
_CUENTA_TAIL_RE = re.compile(r"[ ]?-[ ]?\d{3,}")
_CUENTA_HEADER_RE = re.compile(r"(?i)\bcuenta\b")
_CELL_SEP = " | "


def _account_cells(text: str) -> list[tuple[int, int]]:
    """Spans of the cells that sit under a '... Cuenta' header in a ' | ' separated table."""
    spans: list[tuple[int, int]] = []
    columns: list[int] = []
    width = 0
    offset = 0
    for line in text.split("\n"):
        cells = line.split(_CELL_SEP)
        if len(cells) < 3:
            columns, width = [], 0
        else:
            header = [i for i, cell in enumerate(cells)
                      if _CUENTA_HEADER_RE.search(cell) and not re.search(r"\d{4}", cell)]
            if header:
                columns, width = header, len(cells)
            elif columns and len(cells) == width:
                at = offset
                for i, cell in enumerate(cells):
                    if i in columns:
                        spans.append((at, at + len(cell)))
                    at += len(cell) + len(_CELL_SEP)
        offset += len(line) + 1
    return spans


def monto_matches(text: str):
    """Every amount written in `text` as a regex match (groups 'cur' and 'num'), bank accounts left out."""
    cells = _account_cells(text) if _CELL_SEP in text else []
    for pattern in _MONTO_RES:
        for m in pattern.finditer(text):
            if any(start <= m.start() < end for start, end in cells):
                continue
            if re.fullmatch(r"\d{6,}", m.group("num")) and (
                _CUENTA_TAIL_RE.match(text, m.end()) or _CUENTA_CUE_RE.search(text[max(0, m.start() - 40):m.start()])
            ):
                continue
            yield m


_LICIT_RE = re.compile(
    r"(?P<kind>(?i:licitaci[oó]n(?:es)?[ ]+p[uú]blicas?|licitaci[oó]n(?:es)?[ ]+abreviadas?"
    r"|compras?[ ]+directas?(?:[ ]+por[ ]+excepci[oó]n)?|concurso[ ]+de[ ]+precios))"
    r"(?:[ ]+(?i:internacional|nacional))?\s*" + _NUM
    + r"(?P<code>[A-Z][ ]?(?:\d[ ]?){5,7}(?!\d)|\d{1,7}(?:/\d{1,4})?(?![\d/]))"
)

# --------------------------------------------------------------------------- norms

_LAW_ONE = r"\d{1,2}\.?\d{3}(?!\d)"
_LEY_RE = re.compile(
    r"\b(?:Ley(?:es)?|LEY(?:ES)?)(?:[ ]+(?i:org[aá]nica))?\s*" + _NUM
    + rf"(?P<list>{_LAW_ONE}(?:\s*(?:,|y)\s*{_LAW_ONE})*)"
)
_DECRETO_RE = re.compile(
    r"\b(?:Decretos?|DECRETOS?)(?P<dl>(?i:[ ]?-[ ]?ley))?(?:[ ]+(?i:de[ ]la[ ]Junta[ ]Departamental))?\s*"
    + _NUM + r"(?P<n>\d{1,2}\.\d{3}|\d{4,5}|\d{1,3}/\d{2,4})(?![\d/])"
)
_DIG_CODE = r"[DR]\.[ ]?\d+(?:\.\d+)*"
_DIG_SEP = r"[ ,]*(?:y[ ]+(?:ss\.?|siguientes)[ ,]*)?(?:(?:y|e|al)[ ]+)?"
_DIGESTO_RE = re.compile(
    r"(?i:\bart(?:[íi]culos?|s)?\.?)[ ]*(?:N[.°ºo]+[ ]*)?" + rf"(?P<list>{_DIG_CODE}(?:{_DIG_SEP}{_DIG_CODE})*)"
)
_CORPUS = [
    (r"TOCAF|T\.O\.C\.A\.F\.?|Texto[ ]Ordenado[ ]de[ ]Contabilidad[ ]y[ ]Administraci[oó]n[ ]Financiera", "TOCAF"),
    (r"Constituci[oó]n(?:[ ]de[ ]la[ ]Rep[uú]blica)?", "CONSTITUCION"),
    (r"TOTID|Texto[ ]Ordenado[ ]de[ ]Tributos[ ]e[ ]Ingresos[ ]Departamentales", "TOTID"),
    (r"Texto[ ]Ordenado[ ]de[ ]Beneficios[ ]Funcionales", "TOBEFU"),
]
_CORPUS_ART_RE = re.compile(
    r"(?<![\d.,/])(?P<n>\d{1,3})[ ]?[º°o]?\.?"
    r"(?:[ ]*,?[ ]*(?i:literal(?:es)?|numeral(?:es)?|inciso|lit\.|num\.)[ ]*[A-Za-z0-9]{1,3}[º°.)]*)*"
    r"(?:[ ]+y[ ]+(?i:ss\.?|siguientes))?[ ]*,?[ ]+(?i:de(?:l|[ ]la))[ ]+(?i:"
    + "|".join(f"(?P<c{i}>{pattern})" for i, (pattern, _) in enumerate(_CORPUS)) + r")"
)

# --------------------------------------------------------------------------- persons

_PERSON_CUE_RE = re.compile(
    r"(?<![\w])(?P<cue>(?i:funcionari[oa]|ciudadan[oa]|pasante|becari[oa]))(?:/a|/o)?[ ]+"
    rf"(?P<title>{_TITLE}[ ]*)?{_TITLE_EXTRA}(?P<name>{_NAME})"
)
_PERSON_TITLE_RE = re.compile(rf"(?<![\w.])(?P<title>{_TITLE}|{_TITLE_WORD})[ ]*{_TITLE_EXTRA}(?P<name>{_NAME})")
_NAME_BEFORE_RE = re.compile(rf"(?P<name>{_NAME})[ ]*,?[ ]*(?:titular[ ]de[ ]la[ ]+)?$")
_TABLE_ROW_RE = re.compile(
    rf"(?:^|\|[ ])(?P<ci>\d\.\d{{3}}\.\d{{3}}|\d{{6,8}})(?:[ -]\d)?[ ]\|[ ](?P<name>{_UC}(?:[ ]+{_UC}){{0,5}})"
    rf"(?:[ ]\|[ ](?P<name2>{_UC}(?:[ ]+{_UC}){{0,2}})(?=[ ]\|[ ]\d|$))?(?=[ ]\||$)",
    re.M,
)
_PLACE_BEFORE_RE = re.compile(
    r"(?i:\b(?:calles?|avenidas?|avdas?|avd|av|bvar|bv|bulevar|camino|cno|ramblas?|rbla|plaza|plazoleta|parque|pasaje"
    r"|ruta|esquina|esq|hospital|escuela|liceo|policl[ií]nica|teatro|sala|estadio|senda|espacio"
    r"|continuaci[oó]n|monumento|biblioteca|museo|barrio|complejo)\b\.?[^,;()]{0,30}$)"
)
_DOOR_AFTER_RE = re.compile(r"[ ]+(?:N[°ºo.]+[ ]*)?\d{3,5}\b")
_SIGN_TITLE = (r"(?i:intendent[ea]|secretari[oa]|prosecretari[oa]|director[a]?|dir\b|gerent[ea]"
               r"|alcalde(?:sa)?|president[ea]|contador[a]?|jef[ea]|coordinador[a]?)")
_SIGNER_RE = re.compile(
    rf"(?:^|(?<=[.\-;\n]))[ ]*(?:{_TITLE}[ ]*)?(?P<name>{_NAME})[ ]*,[ ]*(?={_SIGN_TITLE})", re.M
)
_ROLE_BY_CUE = {"FUNCIONARI": "funcionario", "CIUDADAN": "ciudadano", "PASANTE": "pasante",
                "BECARI": "pasante"}

# --------------------------------------------------------------------------- organizations

_SUFFIX = (r"(?:S\.[ ]?A\.[ ]?S\.?|S\.[ ]?R\.[ ]?L\.?|S\.[ ]?A\.?|SAS|SRL|SA|LTDA\.?|Ltda\.?"
           r"|LIMITADA|Limitada|SOCIEDAD[ ]AN[OÓ]NIMA|Sociedad[ ]An[oó]nima)")
# A number inside a name: 'CDC 507 SRL', 'A & M 2002 LIMITADA', 'Cooperativa 31 de Enero', 'Acción Promocional 18 de Julio'.
_ONUM = (rf"(?:\d{{1,2}}[ ](?:de|DE)[ ](?i:enero|febrero|marzo|abril|mayo|junio|julio|agosto|se[pt]*iembre|octubre|noviembre"
         rf"|diciembre)(?![ ]+(?i:del?)[ ]+\d)|\d{{1,4}}(?=[ ]+(?!UR\b|UI\b|U\.)(?:{_SUFFIX}(?![\w])|{_NTOK}[ ]+{_SUFFIX}(?![\w]))))")
_OTOK = rf"(?:{_SUFFIX}(?![\w])|[{_U}][\w&\-]*)"
_OCONN = r"(?:de[ ]la|de[ ]los|de[ ]las|del|de|y|e|&|DE[ ]LA|DE[ ]LOS|DEL|DE|Y)"
_ONAME = rf"{_OTOK}(?:[ ]+(?:{_OCONN}[ ]+)?(?:{_OTOK}|{_ONUM})){{0,9}}"
_ORG_CUE_RE = re.compile(
    r"(?<![\w])(?P<cue>(?i:empresas?|firmas?|proveedor(?:a|es|as)?))[ ]+(?:(?i:unipersonal(?:es)?|adjudicatarias?)[ ]+)?"
    rf"(?:(?i:denominada)[ ]+)?(?P<name>{_ONAME})"
)
_ORG_SUFFIX_RE = re.compile(
    rf"(?<![\w])(?P<name>{_OTOK}(?:[ ]+(?:{_OCONN}[ ]+)?(?:{_OTOK}|{_ONUM})){{0,7}}?[ ]*,?[ ]+{_SUFFIX})(?![\w])"
)
_ORG_HEADS = (r"Asociaci[oó]n[ ][Cc]ivil|[Aa]sociaci[oó]n[ ]civil|Asociaci[oó]n|[Cc]ooperativa|Sociedad"
              r"|Fundaci[oó]n|Club|Sindicato|Federaci[oó]n|Compañ[ií]a|Corporaci[oó]n|Consorcio"
              r"|Ministerio|Banco|Instituto|Universidad|Administraci[oó]n[ ]Nacional|Agencia[ ]Nacional"
              r"|Junta[ ]Departamental|Tribunal[ ]de[ ]Cuentas|Tribunal[ ]de[ ]lo[ ]Contencioso[ ]Administrativo"
              r"|Poder[ ]Ejecutivo|Poder[ ]Judicial|Poder[ ]Legislativo|Congreso[ ]de[ ]Intendentes"
              r"|Presidencia[ ]de[ ]la[ ]Rep[uú]blica")
_ORG_HEAD_RE = re.compile(
    rf"(?<![\w])(?P<head>{_ORG_HEADS})"
    rf"(?P<rest>(?:[ ]+(?i:denominada))?(?:[ ]+(?:(?:de[ ]la|de[ ]los|de[ ]las|del|de|y|e)[ ]+)?(?:{_TC}|{_UC}|{_ONUM}))*)"
)
_ORG_FIXED = {"JUNTA DEPARTAMENTAL", "TRIBUNAL DE CUENTAS", "TRIBUNAL DE LO CONTENCIOSO ADMINISTRATIVO",
              "PODER EJECUTIVO", "PODER JUDICIAL", "PODER LEGISLATIVO", "CONGRESO DE INTENDENTES",
              "PRESIDENCIA DE LA REPUBLICA"}
_ORG_ACRONYM_RE = re.compile(
    r"(?<![\w.\-])(?P<name>ANCAP|INACOOP|BPS|UTE|OSE|ANTEL|CUTCSA|COETC|UCOT|MIDES|MTOP|MVOT|MVOTMA"
    r"|ANEP|UDELAR|ASSE|INAU|BROU|BHU|ANV|DGI|BSE|MEC|MEF|MSP|ADEOM|PIT-CNT|AGESIC|INEFOP|UTEC|LATU)"
    r"(?![\w\-])"
)
_ORG_ONG_RE = re.compile(r"(?<![\w])ONG[ ]*-?[ ]*(?P<name>[" + _U + r"][^;,()\n]{2,80}?)[ ]*(?=,|;|\(|\.-|$)", re.M)
_ORG_ADELANTE_RE = re.compile(
    rf"(?P<name>[{_U}][\w&\-]*(?:,?[ ]+(?:{_OCONN}[ ]+)?[{_U}][\w&\-]*){{0,11}})[ ]*\([ ]*en[ ]adelante[^)]{{0,40}}\)"
    r"(?P<gap>[^;()]{0,160}?)(?=R\.?U\.?T\.?\b)"
)
_ORG_STOP = set("""
GARANTIA
A AL ANTE CON CONTRA DESDE EN ENTRE HACIA HASTA PARA POR SEGUN SIN SOBRE TRAS QUE QUIEN EL LA LOS
LAS LO UN UNA SE SU SUS FAVOR EMPRESA EMPRESAS FIRMA PROVEEDOR PROVEEDORA RUT CI RESOLUCION
EXPEDIENTE VISTO RESULTANDO CONSIDERANDO RESUELVE INTERPUESTO ADJUDICAR ADJUDICADA REITERAR
PAGO GASTO SUMA MONTEVIDEO OTRA PARTE CONVIENEN PROPIEDAD PROPIETARIO PROPIETARIA
""".split())
_ORG_CONN = {"DE", "DEL", "Y", "E", "&"}
_ORG_IGNORE = {"INTENDENCIA DE MONTEVIDEO", "INTENDENCIA", "IDEM", "IM", "IMM"}
_BARE_SUFFIXES = {"SA", "SAS", "SRL", "LTDA"}        # the suffix of a name the rules did not catch
_PROVIDER_BEFORE_RE = re.compile(
    r"(?i:a[ ]favor[ ]de|adjudic\w+|contrat\w+|proveedor\w*|pago|compra|ampl[ií]\w+)[^.;]{0,60}$"
)

# --------------------------------------------------------------------------- party cues

# Wording that introduces the party of an act, whatever its name looks like ('interpuesto en subsidio por X', 'se exonera
# a X del pago', 'a favor de X'). A name found here needs no legal suffix: it is a person when a personal title or a C.I.
# says so, otherwise an organization (which `reso aliases` flags as a possible natural person unless its name says it is not).
PARTY_CUES = {
    "recurso": r"(?:interpuest|presentad|deducid|promovid|formulad)[oa]s?(?:,?[ ]+en[ ]+subsidio,?)?[ ]+por[ ]+",
    "exonera": r"exon(?:erar?|erad[oa]s?|[eé]rase)[ ]+(?=al?[ ])",
    "uso": r"(?:autorizando|autori[cz]ar?|autor[ií]zase)[ ]+(?=al?[ ])",
    "organiza": r"organizad[oa]s?[ ]+por[ ]+",
    "favor": r"a[ ]+favor[ ]+del?[ ]+",
    "razon_social": r"raz[oó]n[ ]+social(?:[ ]+es)?[ ]+",
    "responsable": r"(?:responsabilidad|propiedad)[ ]+del?[ ]+",
    "multa": r"multas?[ ]+de[ ]+(?:U\.?R\.?[ ]+\d[\d.,]*|\d[\d.,]*[ ]+U\.?R\.?)(?:,[^,;.]{1,40},)?[ ]+(?=al?[ ])",
    "convenio": r"(?:entre|entra)[ ]+(?:esta[ ]+intendencia|la[ ]+intendencia[ ]+de[ ]+montevideo)[ ]+[ye][ ]+",
    "convenio_antes": r"entre[ ]+(?=(?:el|la|los|las)[ ]+(?!intendencia)[^.;]{3,160}?[ ]y[ ]+(?:esta|la)[ ]+intendencia\b)",
    # who assigns the credit ('a favor de' names the bank that receives it)
    "cesion": r"cesi[oó]n(?:es)?[ ]+de[ ]+cr[eé]ditos?(?:[ ]+en[ ]+garant[ií]a)?[ ]+(?:de[ ]+(?=del?[ ]))?del?[ ]+",
    "suscribir": r"(?:suscribir|celebrar|concesi[oó]n[ ]+de[ ]+uso|comodato|convenio)(?:se)?[ ]+con[ ]+",
    "donacion": r"(?:ofrecida|realizada|efectuada)[ ]+por[ ]+",
    "comillas": r"empresa[ ]+(?=[\"“])",
    "local": r"establecimiento(?:[ ]+comercial)?(?:[ ]+denominado)?[ ]+(?=[\"“])",
    "adjudica": r"adjud[ií]c(?:an?|ar|ada|ase|[oó])[ ]+(?=al?[ ])",
}
_PARTY_CUE_RE = re.compile("(?i)(?<![\\w])(?:" + "|".join(f"(?P<{k}>{v})" for k, v in PARTY_CUES.items()) + ")")
# What stands between the cue and the name: article, kind of party, personal title.
_PARTY_LEAD_RE = re.compile(
    r"(?i)(?:a[ ]+(?=las?[ ]|los[ ]))?(?:al?[ ]+|el[ ]+|las?[ ]+|los[ ]+)?"
    r"(?P<org>(?:empresa[ ]+productora|empresas?|firma|productora|raz[oó]n[ ]+social|sociedad[ ]+de[ ]+hecho"
    r"|instituci[oó]n[ ]+ben[eé]fica|asociaci[oó]n[ ]+civil(?:[ ]+sin[ ]+fines[ ]+de[ ]+lucro)?|ONG)(?:[ ]+denominada)?[ ]+)?"
    r"(?P<per>(?:(?:mtr[oa]|prof|dra?|ing|arq(?:ta)?|lic|cra?|esc|soc|psic)\.[ ]*(?:em[eé]rit[oa][ ]+|directora?[ ]+)?(?:arq\.[ ]*)?)+"
    r"|(?:ex-?[ ]?)?(?:funcionari[oa]s?|ciudadan[oa]s?|artistas?|se[ñn]or(?:es|as|a)?|srt?[ae]?s?\.?|"
    r"estudiantes?(?:[ ]+de(?:[ ]+la){0,2}(?:[ ]+(?-i:[A-Z]{2,6}),?)?)?)[ ]+(?:srt?[ae]?s?\.[ ]*)?)?"
)
# First words that are not the name of a party: municipal offices, things, and groups without a name.
_PARTY_NOT = set("""
A ACTUAL ADOPTAR ALGUNAS ALGUNOS AMBAS AMBOS APLICAR APROBAR AQUEL AQUELLA AQUELLOS BIENES CADA CARGO CONCEPTO CONDUCTORES
CONTADURIA CUATRO CUAL DEPARTAMENTO DICHA DICHAS DICHO DICHOS DIRECCION DIRECTOR DIRECTORA DISTINTAS DISTINTOS DIVERSAS DIVERSOS
DIVISION DOS EL ELLA EQUIPO ESA ESE ESOS ESPACIO ESPACIOS ESPECTACULO ESTA ESTE ESTABLECIMIENTO EVENTO FERIANTES FESTIVAL
FUNCIONARIA FUNCIONARIAS FUNCIONARIO FUNCIONARIOS GANADORES GERENCIA IGUAL IMPUESTO INMUEBLE INMUEBLES INTENDENCIA INTENDENTE
LA LAS LO LOS LOCAL LOCALES MUNICIPIO MUNICIPIOS NO NUEVA NUEVO OFICINA ORQUESTA OTRA OTRAS OTRO OTROS PADRON PADRONES PARTE PERMISARIOS
PERMISO PERSONA PERSONAL PERSONAS PLANTA PREDIO PROPIETARIOS PROSECRETARIA PROYECTO PROYECTOS PUESTO QUIEN QUIENES RECURRENTE SE
SECRETARIA SERVICIO SERVICIOS SHOW SIGUIENTES SU SUS TAL TERCEROS TITULAR TITULARES TODAS TODOS TRES UN UNA UNIDAD UNIDADES
UNO VARIAS VARIOS VEHICULO VEHICULOS CONCIERTO EFECTOS FAVOR MISMA MISMO UNIPERSONAL ARRENDADORAS LAS/OS LOS/AS EL/LA LA/EL SRES/AS SRAS/ES SR/A SRA/SR VARIOS/AS VARIAS/OS INTERPUESTO MENCIONADA
MENCIONADO PRECITADA PRECITADO REFERIDA REFERIDO FIRMAS RESOLUCION LICENCIADA LIC MAG AMPARO CITADA CITADO SIN SRES SRAS COPROPIETARIOS
COMPRA CONSTRUCCION CONTRATACION EJECUCION INSTALACION OCUPACION REALIZACION SUSCRIPCION TRANSFERENCIA
""".split())
# 'SE AUTORIZA A REALIZAR ...': the act, not a name
_PARTY_VERBS = set("""
ABONAR ACCEDER ADECUAR ADQUIRIR AMPLIAR CELEBRAR CIRCULAR COLOCAR COMPRAR CONSTRUIR CONTINUAR CONTRATAR DEMOLER DESEMPENAR DESTINAR
ENAJENAR EXCEDER EXPLOTAR FUNCIONAR HACER INGRESAR INICIAR INSTALAR MANTENER MODIFICAR OCUPAR OTORGAR PAGAR PERMANECER PRESENTAR
PROCEDER REALIZAR REGISTRAR RETIRAR SUPERAR SUSCRIBIR TOMAR TRANSFERIR TRASLADAR USAR USUFRUCTUAR UTILIZAR VENDER
""".split())
# No person's name starts like this; has_org_marker does not know them.
_NOT_A_PERSON = {"ADMINISTRACION", "AGRUPACION", "ARQUITECTOS", "CENTRO", "COMERCIANTES", "CORTE", "EDIFICIO", "INTEGRANTES",
                 "PARTIDO", "TRABAJADORES", "VECINOS"}
# In a summary in capitals nothing but the next word says where the name ends.
_PARTY_BREAK = set("""
A ACTUAL ADEMAS AL ANTE APROBADO ASISTIDO COMO CON CONTRA CORRESPONDIENTE CORRESPONDIENTES CUYA CUYO CUYAS CUYOS DEPENDIENTE DESDE
DESIGNANDO DESTINADA DESTINADO DOMICILIADA DOMICILIADO DONDE DURANTE EN ENCAMINADA ENCAMINADO ENTRE ESTABLECIENDO HASTA LUEGO
MEDIANTE NI PARA PERMISARIA PERMISARIO PERTENECIENTE POR PREVIO PROPIETARIA PROPIETARIO PROVEEDOR QUE QUIEN QUIENES REALIZADA REALIZADO
REALIZADOS REFERENTE RELATIVA RELATIVO REPRESENTADA RESPECTO RESPONSABLE RUT SE SEGUN SI SIN SITA SITO SOBRE SOLICITANDO TENDIENTE
TITULAR TRAS UBICADA UBICADO UBICADOS UTILIZANDO VISTO
""".split())
_PARTY_BREAK_DE = re.compile(
    r"DEL?(?: LAS?| LOS)? (?:PAGO|ADEUDOS|\d|IMPUESTO|TRIBUTO|TASA|COSTO|CANON|ACUERDO|CONFORMIDAD|FORMA|FECHA|REFERENCIA)"
    r"|DEL (?:COSTO|TOTAL)|(?:EL|LA|LOS|LAS) (?:USO|ESPACIOS?|COMPRA|LICITACION|SUMA|REALIZACION|PAGO|INMUEBLES?|DIAS?|TRANSFERENCIA|EXPLOTACION)"
    r"|Y (?:ESTA|LA|SE|AL?|NO|EL|LOS|LAS|OTR[OA]S?)\b"
)
_PARTY_ACRONYM_RE = re.compile(r"^(?P<name>[^,;()\n]{6,110}?)[ ]*\([ ]*(?P<acr>[A-ZÑ][A-ZÑ.\-]{2,16})[ ]*\)")
_PARTY_QUOTED_RE = re.compile(r"^(?P<before>(?:[^\W\d]+[ ]+){0,3})[\"“](?P<name>[^\"”“\n]{2,90}?)(?:,?[ ]+RUT\b[^\"”“\n]*)?[\"”]")
_PARTY_WORD_RE = re.compile(r"[ ]*(?P<w>[^\s,;()\"“”]+)")
_TITLED_RE = re.compile(r"(?i)(?<!\w)(?:se[ñn]or|sr|dra?\b|ing\b|arq|cra?\b|esc\b|lic\b)")
_KIND_ONLY = {"ORGANIZACION", "COOPERATIVA", "COOPERATIVA DE VIVIENDA", "COOPERATIVA DE VIVIENDAS", "ASOCIACION", "FACULTAD", "FUNDACION", "SOCIEDAD", "COMISION", "INSTITUCION",
              "FIDEICOMISO", "CONSORCIO", "CLUB", "INSTITUTO", "MINISTERIO", "COORDINADOR", "COORDINADORA",
              "EMPRESA", "CENTRO", "AGENCIA", "ESCUELA", "COOPERATIVAS", "ASOCIACION CIVIL", "COMISION HONORARIA",
              "ORGANIZACION NO GUBERNAMENTAL", "CONSORCIO FORMADO", "CONSTITUIDA", "ARTISTAS", "MEDICOS"}
# 'al funcionario del Ministerio X en comisión', 'a 8 horas diarias': not who the act is for
_NOT_THE_PARTY_RE = re.compile(r"(?:DE )?DEL?(?: LAS?| LOS)? (?P<org>\w+)|\d+ HORAS\b")
_CI_AFTER_NAME = r"[^\w]{0,4}(?:C\.?[ ]?I\b|CEDULA|PASAPORTE)"       # over folded text


_FOLD = str.maketrans("ÁÉÍÓÚÑÜÇÀÈÌÒÙÂÊÎÔÛÄËÏÖÃÕáéíóúñüçàèìòùâêîôûäëïöãõ", "AEIOUNUCAEIOUAEIOUAEIOAOAEIOUNUCAEIOUAEIOUAEIOAO")


@lru_cache(maxsize=2)
def _fold(text: str) -> str:
    """Without accents and in capitals, one character for each one of `text` (so that positions are the same)."""
    plain = text.translate(_FOLD)
    folded = plain.upper()
    return folded if len(folded) == len(text) else "".join(c.upper()[:1] for c in plain)      # 'ß'.upper() is 'SS'


def _same_words(name: str, text: str, after: str = r"(?!\w)") -> list[tuple[int, int]]:
    """Where `text` has the words of `name`, whatever their case and accents ('ANA PEREZ' for 'Ana Pérez')."""
    words = [re.escape(w) for w in _fold(name).split()]
    if not words or not text:
        return []
    return [m.span("w") for m in re.finditer(r"(?<!\w)(?P<w>" + r"[ ]+".join(words) + ")" + after, _fold(text))]


def _mixed_case_in(name: str, text: str) -> str | None:
    """The name written with lower case somewhere in `text` (words in order), or None."""
    for start, end in _same_words(name, text):
        if not text[start:end].isupper():
            return text[start:end]
    return None


def _party_name(text: str, at: int, confirmar: str) -> tuple[int, int, str] | None:
    """(start, end, kind) of the name that starts at `at`: kind 'persona', 'organizacion' or '' (not known)."""
    lead = _PARTY_LEAD_RE.match(text, at)
    kind = "persona" if lead.group("per") else "organizacion" if lead.group("org") else ""
    start = lead.end()
    if kind != "persona":
        quoted = _PARTY_QUOTED_RE.match(text[start:start + 130])
        if quoted and norm_text(quoted.group("before")).startswith("ESTA "):
            return None
        if quoted and has_org_marker(norm_text(quoted.group("before")).replace("GRUPO", "")):       # 'COOPERATIVA SOCIAL "X"'
            return start, start + quoted.end("name") + 1, "organizacion"
        if quoted and re.fullmatch(r"(?:(?:CONJUNTO|GRUPO|BANDA|ORQUESTA|MURGA|COMPARSA|MUSICAL|ARTISTICO|DENOMINAD[OA]) )*",
                                   norm_text(quoted.group("before")) + " " * bool(quoted.group("before"))):
            return start + quoted.start("name"), start + quoted.end("name"), "organizacion"
        acronym = _PARTY_ACRONYM_RE.match(text[start:start + 140])
        if acronym:
            first = (norm_text(acronym.group("name")).split() or ["A"])[0]
            letters = re.sub(r"[^A-Z]", "", strip_accents(acronym.group("acr")))
            if first not in _PARTY_NOT and first not in _PARTY_VERBS and first[0] == letters[0] and not re.search(r"\d", acronym.group("name")):
                return start, start + acronym.end("name"), "organizacion"
    end, words, upper = start, [], None
    pos = start
    while len(words) < 12:
        m = _PARTY_WORD_RE.match(text, pos)
        if not m:
            break
        raw = m.group("w")
        word = norm_text(raw).strip(".-:")
        if upper is None:
            upper = raw.isupper()
        if not word or word in _PARTY_BREAK or re.match(r"(?:(?:C\.?I|R\.?U\.?T)(?![^\W\d])|N(?:[º°.]|(?:ro|RO|o|O)s?\.))", raw) or (words and raw in ("-", "–")):
            break
        if (word in ("SR", "SRA", "SRTA") and words and words[-1][0] != "NUESTRA"
                and has_org_marker(" ".join(w for w, _ in words))):
            break                                # 'de la Escuela X Sra. ...': a person, not part of the school's name
        if _PARTY_BREAK_DE.match(norm_text(text[m.start("w"):m.start("w") + 40])):
            break
        particle = word in ("DE", "DEL", "LA", "LAS", "LOS", "Y", "E")
        if raw[0].islower() and not particle:
            break                                   # mixed-case text: the run of capitalized words is over
        if raw[0].isdigit() and not (
            words and words[0][0] == "FIDEICOMISO" or re.match(_ONUM, text[m.start("w"):m.start("w") + 24])
            or re.fullmatch(r"\d{1,4}", raw) and not (words and words[-1][0] in ("EL", "AL", "DEL"))      # not 'el 30 de ...'
        ):
            break
        words.append((word, m.end("w")))
        pos = end = m.end("w")
        if raw.endswith((".-", ".")) and len(word) > 3 or text[end:end + 1] in ",;()":
            break
    while words and words[-1][0] in ("DE", "DEL", "LA", "LAS", "LOS", "Y", "E", "EL", "LO"):
        words.pop()
    if not words or words[0][0] in _PARTY_NOT or words[0][0] in _PARTY_VERBS or len("".join(w for w, _ in words)) < 3:
        return None
    end = words[-1][1]
    while end > start and text[end - 1] in ".-:, " and not re.search(r"(?:^|[ .])[A-Z]\.$", text[start:end]):
        end -= 1
    if not kind:
        if _same_words(text[start:end], confirmar, _CI_AFTER_NAME):
            kind = "persona"
    return start, end, kind


def party_cues(text: str) -> list[tuple[str, int]]:
    """(cue, position right after it) for every wording of PARTY_CUES in `text`, in order."""
    return [(m.lastgroup, m.end()) for m in _PARTY_CUE_RE.finditer(text)]


def _cued_parties(doc: _Doc, text: str, src: int, confirmar: str) -> None:
    """Names introduced by a party cue of the summary that no other rule found."""
    for cue, at in party_cues(text):
        found = _party_name(text, at, confirmar)
        if not found:
            continue
        start, end, kind = found
        if _overlaps([(h.start, h.end) for h in doc.hits if h.src == src and h.tipo in ("persona", "organizacion")],
                     at, end):
            continue
        name = _WS.sub(" ", text[start:end]).strip(" ,.-")
        value = norm_org(name)
        if not value or value in _ORG_IGNORE or value in _BARE_SUFFIXES or value.isdigit() or value in _KIND_ONLY:
            continue
        owner = _NOT_THE_PARTY_RE.match(value)
        if owner and (owner.group("org") in (None, "UNIDAD", "DIVISION") or has_org_marker(owner.group("org"))):
            continue
        acronym = re.match(r"[ ]*\([ ]*(?P<acr>[A-Z\-]{2,10})[ ]*\)", text[end:])
        if acronym and _ORG_ACRONYM_RE.fullmatch(acronym.group("acr")):
            value, end = acronym.group("acr"), end + acronym.end()       # same key as add_org
        elif name.isupper():
            # the body writes the same name in lower case: prefer it, and drop what follows the name there
            written = _mixed_case_in(name, confirmar)
            if written:
                shown = written.split()
                while len(shown) > 1 and shown[-1][0].islower():
                    shown.pop()
                if sum(word[0].isupper() for word in shown) < 2:
                    shown = written.split()          # 'la cooperativa social desde adentro': nothing to cut
                name = " ".join(shown).strip(" ,.-")
                name = name[0].upper() + name[1:]
                value, end = norm_org(name), start + len(name)
        titled = _TITLED_RE.search(text[at:start]) and not has_legal_suffix(value)    # 'al Sr. Camara ...': a surname, not a chamber
        if titled or (kind != "organizacion" and not has_org_marker(value)):
            tokens = _person_tokens(name)
            if kind == "persona" and not tokens:
                continue
            # an appeal without any word of an organization is a person's
            if tokens and (kind == "persona" or cue == "recurso") and norm_text(tokens[0]) not in _NOT_A_PERSON:
                display = _display_person(tokens)
                doc.add("persona", norm_persona(display), display, "", start, end, src)
                continue
        doc.add("organizacion", value, name, "", start, end, src)


# --------------------------------------------------------------------------- municipal units

_UNIT_HEAD = r"Servicio|Unidad|Divisi[oó]n|Departamento|Gerencia|Secretaría|Prosecretaría|Contaduría"
_UNIT_CONN = r"(?:de[ ]la|de[ ]los|de[ ]las|del|de|y|e|a[ ]la|a)"
_UNIT_RE = re.compile(
    rf"(?<![\w])(?P<head>{_UNIT_HEAD})[ ]+"
    rf"(?P<name>(?:(?:de[ ]la|de[ ]los|de[ ]las|del|de)[ ]+)?{_TC}(?:[ ]+(?:{_UNIT_CONN}[ ]+)?{_TC}){{0,9}})"
)
_UNIT_BREAK = {"SERVICIO", "SERVICIOS", "UNIDAD", "UNIDADES", "DIVISION", "DIVISIONES", "DEPARTAMENTO",
               "DEPARTAMENTOS", "GERENCIA", "MUNICIPIO", "MUNICIPIOS", "INTENDENCIA", "CONTADURIA",
               "PROSECRETARIA", "JUNTA", "TRIBUNAL", "CENTRO", "SR", "SRA", "SRES", "DR", "DRA",
               "ING", "ARQ", "CR", "CRA", "ESC", "LIC", "MAG", "PROF", "SOC"}
_UNIT_CONN_WORDS = {"DE", "DEL", "LA", "LOS", "LAS", "Y", "E", "A"}
_UNIT_NAME_NOT = {
    "MONTEVIDEO", "CANELONES", "MALDONADO", "COLONIA", "SAN JOSE", "ROCHA", "REAJUSTABLE",
    "REAJUSTABLES", "INDEXADA", "INDEXADAS", "ASESORIA",
}
_UNIT_ALIASES = {"SECRETARIA GENERAL": "DEPARTAMENTO SECRETARIA GENERAL"}
_MUNICIPIO_RE = re.compile(r"(?<![\w])Municipio[ ]+(?P<letter>CH|[A-G])(?![\w])")
_CCZ_RE = re.compile(
    r"(?<![\w])(?:Centro[ ]Comunal[ ]Zonal|CCZ|C\.C\.Z\.)[ ]*" + _NUM + r"(?P<n>\d{1,2})(?![\d/])"
)


# --------------------------------------------------------------------------- extraction passes

class _Doc:
    def __init__(self, sources: list[str]):
        self.sources = sources
        self.hits: list[_Hit] = []

    def add(self, tipo, valor_norm, nombre, rol, start, end, src, **flags) -> _Hit | None:
        if not valor_norm:
            return None
        hit = _Hit(tipo, valor_norm, _WS.sub(" ", nombre).strip(), rol, start, end, src, **flags)
        self.hits.append(hit)
        return hit


def _identifiers(doc: _Doc, text: str, src: int, own_numero, own_expediente) -> None:
    for m in _EXP_RE.finditer(text):
        value = "-".join(m.groups())
        doc.add("expediente", value, value, "propio" if value == own_expediente else "cita",
                m.start(), m.end(), src)
    for m in _RESOL_RE.finditer(text):
        for item in re.finditer(_RESOL_ONE, m.group("list")):
            value = norm_resolucion(item.group())
            if value:
                doc.add("resolucion", value, f"Resolución Nº {item.group()}",
                        "propio" if value == own_numero else "cita",
                        m.start("list") + item.start(), m.start("list") + item.end(), src)
    for m in _PADRON_RE.finditer(text):
        items = list(re.finditer(_PADRON_ONE, m.group("list")))
        for item in items if m.group("plural") else items[:1]:
            value = norm_padron(item.group())
            if value:
                doc.add("padron", value, f"Padrón Nº {item.group()}", "",
                        m.start("list") + item.start(), m.start("list") + item.end(), src)
    for pattern in (_MATRICULA_CUE_RE, _MATRICULA_MVD_RE):
        for m in pattern.finditer(text):
            value = norm_matricula(m.group("plate"))
            if value[:3] not in _MATRICULA_NOT:
                doc.add("matricula", value, f"{value[:-4]} {value[-4:]}" if len(value) == 7 else value,
                        "", m.start("plate"), m.end("plate"), src)
    for m in monto_matches(text):
        value = norm_monto(m.group("cur"), m.group("num"))
        if value and not value.endswith(" 0.00"):
            doc.add("monto", value, value, "", m.start(), m.end(), src)
    for m in _LICIT_RE.finditer(text):
        code = re.sub(r"\s", "", m.group("code"))
        kind = norm_text(m.group("kind"))
        label = ("LP" if "PUBLICA" in kind else "LA" if "ABREVIADA" in kind
                 else "CP" if "CONCURSO" in kind else "CD")
        value = code if code[0].isalpha() else f"{label} {code}"
        doc.add("licitacion", value, f"{_WS.sub(' ', m.group('kind'))} {code}", "", m.start(), m.end(), src)


def _norms(doc: _Doc, text: str, src: int) -> None:
    for m in _LEY_RE.finditer(text):
        for item in re.finditer(_LAW_ONE, m.group("list")):
            number = item.group().replace(".", "")
            doc.add("norma", f"LEY {number}", f"Ley Nº {item.group()}", "cita",
                    m.start("list") + item.start(), m.start("list") + item.end(), src)
    for m in _DECRETO_RE.finditer(text):
        number = m.group("n").replace(".", "")
        kind = "DECRETO-LEY" if m.group("dl") else "DECRETO"
        doc.add("norma", f"{kind} {number}", f"{kind.title()} Nº {m.group('n')}", "cita",
                m.start(), m.end(), src)
    for m in _DIGESTO_RE.finditer(text):
        for item in re.finditer(_DIG_CODE, m.group("list")):
            code = item.group().replace(" ", "").rstrip(".")
            doc.add("norma", f"DIGESTO {code}", f"Art. {code} del Digesto Departamental", "cita",
                    m.start("list") + item.start(), m.start("list") + item.end(), src)
    for m in _CORPUS_ART_RE.finditer(text):
        corpus = next(name for i, (_, name) in enumerate(_CORPUS) if m.group(f"c{i}"))
        label = {"TOCAF": "TOCAF", "CONSTITUCION": "Constitución de la República",
                 "TOTID": "TOTID", "TOBEFU": "Texto Ordenado de Beneficios Funcionales"}[corpus]
        doc.add("norma", f"{corpus} ART {int(m.group('n'))}", f"Art. {int(m.group('n'))} {label}",
                "cita", m.start(), m.end(), src)


def _overlaps(spans: list[tuple[int, int]], start: int, end: int) -> bool:
    return any(start < e and s < end for s, e in spans)


def _persons(doc: _Doc, text: str, src: int) -> None:
    people: list[_Hit] = []
    spans: list[tuple[int, int]] = []

    def add_person(raw: str, start: int, rol: str, *, backward=False, weak=False) -> _Hit | None:
        tokens = _person_tokens(raw, backward=backward)
        if not tokens:
            return None
        if backward:
            end = start + len(raw.rstrip(" ,"))
            begin = end - len(" ".join(tokens))
        else:
            begin = start
            end = start + len(_WS.sub(" ", raw)[: len(" ".join(tokens))])
        if _overlaps(spans, begin, end):
            return None
        display = _display_person(tokens)
        hit = doc.add("persona", norm_persona(display), display, rol, begin, end, src, weak=weak)
        if hit:
            people.append(hit)
            spans.append((begin, end))
        return hit

    for m in _TABLE_ROW_RE.finditer(text):
        name = m.group("name") + (" " + m.group("name2") if m.group("name2") else "")
        ci = norm_ci(m.group("ci"))
        tokens = _person_tokens(name)
        if not ci or not tokens or len(tokens) != len(name.split()):
            continue
        display = _display_person(tokens)
        start, end = m.start("ci"), m.end("name2") if m.group("name2") else m.end("name")
        doc.add("persona", norm_persona(display), display, "nomina", start, end, src, linked=True)
        doc.add("ci", ci, f"C.I. {m.group('ci')}", "nomina", start, end, src, linked=True)
        spans.append((start, end))

    for m in _PERSON_CUE_RE.finditer(text):
        name = m.group("name")
        cue = norm_text(m.group("cue"))
        rol = next(v for k, v in _ROLE_BY_CUE.items() if cue.startswith(k))
        weak = name.split()[0].isupper() and not m.group("title")
        if weak and norm_text(name.split()[0]) in _NAME_PARTICLES:
            continue                        # 'FUNCIONARIA DE LA ESCUELA DE ARTE DRAMATICO': the office, not the person
        add_person(name, m.start("name"), rol, weak=weak)

    for m in _PERSON_TITLE_RE.finditer(text):
        before = text[max(0, m.start() - 45):m.start()]
        # the door number is looked for after the cleaned name: 'SR. X Y CONTRA LA RESOLUCIÓN Nº 2434/26' has none
        tokens = _person_tokens(m.group("name"))
        end = m.start("name") + len(" ".join(tokens)) if tokens else m.end("name")
        if _PLACE_BEFORE_RE.search(before) or _DOOR_AFTER_RE.match(text, end):
            continue
        add_person(m.group("name"), m.start("name"), "")

    for m in _CI_RE.finditer(text):
        value = norm_ci(m.group("num") + (m.group("dv") or "").replace(" ", ""))
        if not value or _overlaps(spans, m.start(), m.end()) and text[m.start():m.end()].isdigit():
            continue
        owner = None
        for person in people:
            if person.src == src and 0 <= m.start() - person.end <= 4 \
                    and not text[person.end:m.start()].strip(" ,"):
                owner = person
                break
        if owner is None:
            before = text[max(0, m.start() - 90):m.start()]
            back = _NAME_BEFORE_RE.search(before)
            if back:
                offset = max(0, m.start() - 90) + back.start("name")
                owner = add_person(back.group("name"), offset, "", backward=True)
        if owner is not None:
            owner.end = m.end()          # contexto of the persona now covers the C.I.
            owner.linked = True
            owner.weak = False
            doc.add("ci", value, f"C.I. {m.group('num')}", owner.rol, owner.start, m.end(), src, linked=True)
        else:
            doc.add("ci", value, f"C.I. {m.group('num')}", "", m.start(), m.end(), src)


def _signers(doc: _Doc, text: str, src: int, *, whole: bool) -> None:
    """Signature lines: 'Name, Title' pieces. `whole`: text is the firmante field itself."""
    offset = 0 if whole else max(0, len(text) - 400)
    for m in _SIGNER_RE.finditer(text[offset:]):
        tokens = _person_tokens(m.group("name"))
        if tokens and len(tokens) == len(m.group("name").split()):
            display = _display_person(tokens)
            start = offset + m.start("name")
            doc.add("persona", norm_persona(display), display, "firmante", start, offset + m.end(), src)


def _org_tokens(raw: str, *, backward: bool) -> list[str]:
    tokens = raw.replace(",", " ").split()
    normed = [norm_text(t).strip(".") for t in tokens]
    suffix_at = next((i for i, t in enumerate(tokens) if re.fullmatch(_SUFFIX, t)), None)
    if suffix_at is not None:                       # nothing belongs to the name after 'S.A.'
        tokens, normed = tokens[:suffix_at + 1], normed[:suffix_at + 1]
    if backward:
        cut = max((i + 1 for i, word in enumerate(normed) if word in _ORG_STOP and normed[i + 1:i + 2] != ["&"]), default=0)
        tokens, normed = tokens[cut:], normed[cut:]
    else:
        for i, word in enumerate(normed):
            if word in _ORG_STOP:
                tokens, normed = tokens[:i], normed[:i]
                break
    while normed and normed[0] in _ORG_CONN:
        tokens, normed = tokens[1:], normed[1:]
    while normed and normed[-1] in _ORG_CONN:
        tokens, normed = tokens[:-1], normed[:-1]
    return tokens


def _organizations(doc: _Doc, text: str, src: int) -> None:
    found: list[tuple[int, _Hit]] = []   # (priority, hit); lower wins on overlap

    def add_org(name: str, start: int, end: int, priority: int, rol: str | None = None):
        name = _WS.sub(" ", name).strip(" ,.-")
        value = norm_org(name)
        if not value or value in _ORG_IGNORE or len(value) < 2 or value.isdigit() or value in _BARE_SUFFIXES:
            return
        tail = re.match(r"[ ]*\([ ]*(?:en[ ]adelante[ ]+)?[“\"]?[ ]*(?P<name>[A-Z\-]{2,10})[ ]*[”\"]?[ ]*\)", text[end:])
        if tail and _ORG_ACRONYM_RE.fullmatch(tail.group("name")):
            value = tail.group("name")       # 'Full Name (ACRONYM)': the acronym is the key
            if rol is None and _PROVIDER_BEFORE_RE.search(text[max(0, start - 80):start]):
                rol = "proveedor"
            end += tail.end()
        if rol is None:
            rol = "proveedor" if _PROVIDER_BEFORE_RE.search(text[max(0, start - 80):start]) else ""
        found.append((priority, _Hit("organizacion", value, name, rol, start, end, src)))

    for m in _ORG_ADELANTE_RE.finditer(text):
        tokens = m.group("name").split()
        while tokens and norm_text(tokens[0]) in ("LA", "EL", "LOS", "LAS", "PARTE", "OTRA", "UNA", "POR"):
            tokens.pop(0)
        name = " ".join(tokens)
        add_org(name, m.end("name") - len(name), m.end("name"), 0, "")
    for m in _ORG_SUFFIX_RE.finditer(text):
        raw = m.group("name")
        tokens = _org_tokens(raw, backward=True)
        if len(tokens) < 2 or (len(tokens) > 6 and raw.isupper()):
            continue
        name = " ".join(tokens)
        add_org(name, m.end("name") - len(name), m.end("name"), 1)
    for m in _ORG_CUE_RE.finditer(text):
        cue = norm_text(m.group("cue"))
        if cue in ("FIRMA", "FIRMAS") and not re.search(r"(?i:\b(?:las?|una)[ ]+)$", text[:m.start()]):
            continue
        # 'las empresas A y B SA': one name per side of the 'y' (a singular cue names one firm,
        # 'Ficticia y Cía'). The plural is also how kinds of firms are named ('las empresas
        # Constructoras de Obras'), so it needs a legal suffix or a RUT to count as names.
        plural = cue not in ("EMPRESA", "FIRMA", "PROVEEDOR", "PROVEEDORA")
        parts = [(m.start("name"), m.group("name"))]
        if plural:
            raw_name = m.group("name").rstrip(" ,.")
            if not (re.search(rf"(?<![\w])(?:{_SUFFIX}|SOCIEDAD[ ]AN[OÓ]NIMA)$", raw_name)
                    or re.match(r"[ ]*,?[ ]*R\.?U\.?T\b", text[m.end("name"):])):
                continue
            if any(norm_text(word).strip(".") in _ORG_STOP for word in raw_name.split()):
                continue                    # a description runs through the names: not a clean list
            parts, at = [], m.start("name")
            for piece in re.split(r"([ ]+[YyEe][ ]+)", m.group("name")):
                if piece.strip() not in ("Y", "y", "E", "e"):
                    parts.append((at, piece))
                at += len(piece)
        for start, raw in parts:
            tokens = _org_tokens(raw, backward=False)
            if not tokens or (len(tokens) == 1 and len(tokens[0]) < 3):
                continue
            if cue.startswith("PROVEEDOR") and tokens == ["SAP"]:
                continue                    # 'proveedor SAP 200521': the number of the party in the accounting system
            name = " ".join(tokens)
            add_org(name, start, start + len(name), 2)
    for m in _ORG_ONG_RE.finditer(text):
        add_org(m.group("name"), m.start("name"), m.end("name"), 2)
    for m in _ORG_HEAD_RE.finditer(text):
        head = m.group("head")
        rest = re.sub(r"^[ ]+(?i:denominada)", "", m.group("rest"))
        words = rest.split()
        kept: list[str] = []
        for word in words:
            normed = norm_text(word)
            if normed in _UNIT_BREAK or normed in ("RESUELVE", "VISTO", "RESULTANDO", "CONSIDERANDO"):
                break
            kept.append(word)
        while kept and norm_text(kept[-1]) in _UNIT_CONN_WORDS:
            kept.pop()
        fixed = norm_text(head) in _ORG_FIXED
        if not kept and not fixed:
            continue
        head_display = head[0].upper() + head[1:]
        only_name = norm_text(head) == "ASOCIACION CIVIL"
        name = " ".join(kept) if only_name else " ".join([head_display, *kept])
        add_org(name, m.start(), m.start() + len(head) + len(rest.rstrip()) + (len(m.group("rest")) - len(rest)),
                3, "")
    for m in _ORG_ACRONYM_RE.finditer(text):
        add_org(m.group("name"), m.start(), m.end(), 4, "")

    accepted: list[_Hit] = []
    for _, hit in sorted(found, key=lambda pair: (pair[0], pair[1].start)):
        if not _overlaps([(h.start, h.end) for h in accepted], hit.start, hit.end):
            accepted.append(hit)
    accepted.sort(key=lambda h: h.start)

    for m in _RUT_RE.finditer(text):
        value = norm_rut(m.group("num"))
        if not value:
            continue
        if value == IMM_RUT:
            doc.add("rut", value, f"RUT {value}", "propio", m.start(), m.end(), src)
            continue
        owner = None
        for hit in reversed(accepted):
            gap = text[hit.end:m.start()]
            if hit.end <= m.start() and len(gap) <= 200 and ";" not in gap \
                    and not _RUT_RE.search(gap) and (len(gap) <= 12 or "en adelante" in text[hit.start:m.start()]):
                owner = hit
                break
            if m.start() - hit.end > 200:
                break
        if owner is not None:
            wide = len(text[owner.end:m.start()]) > 60
            if not wide:
                owner.end = m.end()
            owner.linked = True
            doc.add("rut", value, f"RUT {value}", owner.rol, m.start() if wide else owner.start, m.end(),
                    src, linked=True)
            if wide:   # too far apart for one snippet: name the owner in the RUT's display instead
                doc.hits[-1].nombre = f"RUT {value} ({owner.nombre})"
        else:
            doc.add("rut", value, f"RUT {value}", "", m.start(), m.end(), src)
    doc.hits.extend(accepted)


def _units(doc: _Doc, text: str, src: int) -> None:
    for m in _MUNICIPIO_RE.finditer(text):
        doc.add("unidad", f"MUNICIPIO {m.group('letter')}", f"Municipio {m.group('letter')}", "",
                m.start(), m.end(), src)
    for m in _CCZ_RE.finditer(text):
        number = int(m.group("n"))
        doc.add("unidad", f"CENTRO COMUNAL ZONAL {number}", f"Centro Comunal Zonal Nº {number}", "",
                m.start(), m.end(), src)
    pos = 0
    while True:
        m = _UNIT_RE.search(text, pos)
        if not m:
            break
        words = m.group("name").split()
        kept: list[str] = []
        for i, word in enumerate(words):
            normed = norm_text(word)
            if normed in _UNIT_BREAK and i > 0:
                break
            kept.append(word)
        while kept and norm_text(kept[-1]) in _UNIT_CONN_WORDS:
            kept.pop()
        consumed = m.start("name") + len(" ".join(kept)) if kept else m.end("head")
        pos = max(consumed, m.end("head"))
        core = [norm_text(w) for w in kept]
        while core and core[0] in _UNIT_CONN_WORDS:
            core.pop(0)
        if not core or " ".join(core) in _UNIT_NAME_NOT or core[0] in _UNIT_BREAK:
            continue
        if core[:3] == ["CENTRO", "COMUNAL", "ZONAL"]:
            continue
        head = m.group("head")
        nombre = f"{head} {' '.join(kept)}"
        value = f"{norm_text(head)} {' '.join(core)}"
        doc.add("unidad", _UNIT_ALIASES.get(value, value), nombre, "", m.start(), consumed, src)


def _unify_person_variants(hits: list[_Hit]) -> None:
    """Within one document 'ANA PEREZ' and 'ANA LAURA PEREZ' are the same person: keep the longer.

    Only when the short form has the same first and last word and its words appear in order.
    """
    names = sorted({h.valor_norm for h in hits if h.tipo == "persona"}, key=lambda n: -len(n.split()))
    target: dict[str, str] = {}
    for short in names:
        words = short.split()
        for long in names:
            parts = long.split()
            if len(parts) <= len(words) or parts[0] != words[0] or parts[-1] != words[-1]:
                continue
            it = iter(parts)
            if all(word in it for word in words):
                target[short] = target.get(long, long)
                break
    display = {h.valor_norm: h.nombre for h in reversed(hits) if h.tipo == "persona"}
    for hit in hits:
        if hit.tipo == "persona" and hit.valor_norm in target:
            hit.valor_norm = target[hit.valor_norm]
            hit.nombre = display.get(hit.valor_norm, hit.nombre)


# --------------------------------------------------------------------------- public API

def extract_entities(texto: str, *, resumen: str | None = None, firmante: str | None = None,
                     expediente: str | None = None, numero: str | None = None,
                     confirmar: str | None = None) -> list[Mention]:
    """Extract entity mentions from one resolution.

    `numero` and `expediente` are the resolution's own identifiers: they are always emitted with
    rol 'propio' (even when the body does not repeat them), so lookups of related documents can
    exclude the self-reference. One Mention per (tipo, valor_norm, rol).

    `confirmar` is text that is read only to confirm the names of the summary (default: `texto`): a caller
    that wants the parties of the summary alone passes texto='' and the body here.
    """
    confirmar = (texto if confirmar is None else confirmar) or ""
    sources = [(texto or "").replace("\u00a0", " "), (resumen or "").replace("\u00a0", " "),
               (firmante or "").replace("\u00a0", " ")]
    doc = _Doc(sources)
    own_numero = norm_resolucion(numero)
    own_expediente = norm_expediente(expediente)

    for src in (0, 1):
        text = sources[src]
        if not text.strip():
            continue
        _identifiers(doc, text, src, own_numero, own_expediente)
        _norms(doc, text, src)
        _persons(doc, text, src)
        _organizations(doc, text, src)
        _units(doc, text, src)
    if sources[1].strip():
        _cued_parties(doc, sources[1], 1, confirmar)
    if sources[2].strip():
        _signers(doc, sources[2], 2, whole=True)
    else:
        _signers(doc, sources[0], 0, whole=False)

    # A weak hit (an all-caps name after a bare cue) only counts when another hit confirms it, or the body
    # has the same words as a name ('ANA PEREZ' ... 'la funcionaria Ana Pérez').
    strong = {(h.tipo, h.valor_norm) for h in doc.hits
              if not h.weak or h.src == 1 and _mixed_case_in(h.nombre, confirmar)}
    hits = [h for h in doc.hits if (h.tipo, h.valor_norm) in strong]
    hits.sort(key=lambda h: (h.src, h.start))
    _unify_person_variants(hits)

    groups: dict[tuple[str, str], list[_Hit]] = {}
    for hit in hits:
        groups.setdefault((hit.tipo, hit.valor_norm), []).append(hit)

    mentions: list[Mention] = []
    if own_numero and ("resolucion", own_numero) not in groups:
        mentions.append(Mention("resolucion", own_numero, f"Resolución Nº {numero.strip()}", "propio", ""))
    if own_expediente and ("expediente", own_expediente) not in groups:
        mentions.append(Mention("expediente", own_expediente, own_expediente, "propio", ""))
    for (tipo, valor), group in groups.items():
        roles = list(dict.fromkeys(h.rol for h in group))
        if any(roles) and "" in roles:
            roles.remove("")
        if "propio" in roles:
            roles = ["propio"]
        linked = next((h for h in group if h.linked), None)
        nombre = next((h.nombre for h in group if not h.nombre.isupper()), group[0].nombre)
        for rol in roles:
            hit = linked or next((h for h in group if h.rol == rol), group[0])
            contexto = _snippet(sources[hit.src], hit.start, hit.end)
            inicio = min((h.start for h in group if h.src == 1), default=-1)
            mentions.append(Mention(tipo, valor, nombre, rol, contexto, inicio))
    return mentions
