"""Names and RUTs of the national supplier register (RUPE). Pure rules, no database access.

The register gives one official name per RUT. `reso aliases` loads it from an optional file
(pipeline/jobs/registro.py) and uses these rules to give a RUT to an actor whose texts print none.
docs/coherence.md describes them for people and says how they were measured.

A name is reduced to words, a legal form and a stem:

- uppercase, no accents; every sign that is not a letter, a digit or '&' separates words; a lone '&' is 'Y';
- the legal form, spelled out or abbreviated, is one code (SA, SAS, SRL, LTDA, SAD, SC), COMPANIA is CIA;
- what the register appends about the life of a company ('EN FORMACION', 'EN LIQUIDACION',
  'DISUELTA LEY 19.288') is dropped;
- the stem is the other words without spaces ('R Y K INGENIEROS' = 'RYK INGENIEROS').

A name matches the register only when stem and legal form are equal and one single RUT has them. There
is no fuzzy matching. Near misses are not used: they are only reported (table rut_revision).
"""
from __future__ import annotations

import re
from collections import defaultdict

from pipeline.transforms import actores as act
from pipeline.transforms import persona_fisica as pf
from pipeline.transforms.normalize import norm

# ---------------------------------------------------------------- RUT

_WEIGHTS = (4, 3, 2, 9, 8, 7, 6, 5, 4, 3, 2)


def rut_valido(rut: str | None) -> bool:
    """12 digits, the last one being the check digit of the first 11 (module 11). A number without an
    office (00) or without a sequence (000000) is a placeholder, whatever its check digit."""
    if not rut or len(rut) != 12 or not (rut.isascii() and rut.isdigit()) or rut[:2] == "00" or rut[2:8] == "000000":
        return False
    digit = -sum(w * int(d) for w, d in zip(_WEIGHTS, rut)) % 11
    return digit == int(rut[11])           # a remainder of 10 has no check digit: never equal


# ---------------------------------------------------------------- names

_FORMS = [(re.compile(rf"(?<![A-Z0-9&])(?:{pattern})(?![A-Z0-9&])"), code) for pattern, code in (
    (r"SOCIEDAD ANONIMA DEPORTIVA|S A D", "SAD"),
    (r"SOCIEDAD (?:POR )?ACCIONES SIMPLIFICADAS?|S A S", "SAS"),
    (r"(?:SOCIEDAD|SOC) (?:DE )?(?:RESPONSABILIDAD|RESP) (?:LIMITADA|LTDA)|S R L", "SRL"),
    (r"LIMITADA", "LTDA"),
    (r"SOCIEDAD ANONIMA|S A", "SA"),
    (r"SOCIEDAD COLECTIVA|S C", "SC"),
    (r"COMPANIA", "CIA"),
    (r"&", "Y"),
)]
FORMS = frozenset({"SA", "SAS", "SRL", "LTDA", "SAD", "SC"})
_TAIL_RE = re.compile(r" (?:EN FORMACION|EN LIQUIDACION|DISUELTA LEY 19 ?288)$")
_DIGITS_APART_RE = re.compile(r"(?<=\d) (?=\d)")

MIN_CON_FORMA = 3       # letters of the stem, in a name with a legal form ('ICM SA')
MIN_SIN_FORMA = 8       # ... and in one without it, which also needs two words ('CLUB NEPTUNO')
# First digits of a RUT: the office of the DGI that gave it. 21 and 22 are Montevideo and the new national
# series. A same-named company or club of another departamento is the main cause of a wrong match.
SERIES = ("21", "22")
# Words that say what kind of organization it is, not which one. Compared by their first letters, like
# names_related does: CONSTRUCCION, CONSTRUCTORA and CONSTRUCCIONES are one.
_COMUNES = (act._NONPROFIT_WORDS | pf.ORG_MARKERS) - {"URUGUAY"} | frozenset(
    "SOCIAL DEPORTIVO ATLETICO TRABAJO VIVIENDA MONTEVIDEO SEGURIDAD SEGUROS AUTOMOTORES".split())
_RAICES_COMUNES = frozenset(word[:act.STEM_CHARS] for word in _COMUNES if len(word) >= act.STEM_CHARS)
# Words that only an organization has in its name, anywhere in it. The two-letter forms (SA, SC, SL ...)
# count only at the end: in the middle they are somebody's initials.
_ORGANIZACION = pf.ORG_MARKERS | act._NONPROFIT_WORDS | {w for w in pf.LEGAL_SUFFIXES - FORMS if len(w) > 2}


def palabras(nombre: str | None) -> list[str]:
    """Words of a name without accents or punctuation, legal forms as codes."""
    text = re.sub(r"[^A-Z0-9&]+", " ", norm(nombre)).strip()
    for pattern, code in _FORMS:
        text = pattern.sub(code, text)
    while (shorter := _TAIL_RE.sub("", text)) != text:
        text = shorter
    return text.split()


def clave(nombre: str | None) -> tuple[str, str, int]:
    """(stem without spaces, legal form or '', words of the stem)."""
    tokens = palabras(nombre)
    forma = tokens.pop() if len(tokens) > 1 and tokens[-1] in FORMS else ""
    return _DIGITS_APART_RE.sub("_", " ".join(tokens)).replace(" ", ""), forma, len(tokens)


def es_organizacion(nombre: str) -> bool:
    """Does the name itself say it is not a natural person's: a legal form, an organization word, a public body?
    Stricter than persona_fisica.looks_like_person, which needs the names of the corpus to decide. A 'sociedad
    de hecho' is a partnership named after its members."""
    text = " ".join(palabras(nombre)).replace("SOCIEDAD DE HECHO", " ")
    tokens = text.split()
    return bool(tokens) and (tokens[-1] in FORMS | pf.LEGAL_SUFFIXES or bool(_ORGANIZACION.intersection(tokens))
                             or act.is_public_body(text))


def es_conjunto(nombre: str) -> bool:
    """A name that may join several parties: 'CONSORCIO A - B', 'A Y B SA'."""
    return not {"CONSORCIO", "Y", "E"}.isdisjoint(palabras(nombre))


def compatible(nombre: str, oficial: str) -> bool:
    """May `nombre`, printed with a RUT, be the company the register calls `oficial`? The same key, a
    distinctive word in common ('COOPERATIVA' or 'CONSTRUCCIONES' do not count) or its acronym. A joint name
    only when it is the same: it has a word in common with each of its members."""
    if clave(nombre)[:2] == clave(oficial)[:2]:
        return True
    if es_conjunto(nombre) or es_conjunto(oficial):
        return False
    a, b = (" ".join(w for w in palabras(n) if len(w) > 2 and w not in FORMS and w not in _COMUNES
                     and w[:act.STEM_CHARS] not in _RAICES_COMUNES) for n in (nombre, oficial))
    return act.names_related(a, b)


def parecido(nombre: str, oficial: str) -> bool:
    """Looser than `compatible`, to report a RUT registered to somebody else without listing every joint,
    cut or longer name: any word in common but the plainest ones. Never used to merge."""
    a, b = (" ".join(w for w in palabras(n) if w not in _COMUNES) for n in (nombre, oficial))
    return compatible(nombre, oficial) or act.names_related(a, b)


class Registro:
    """The register in memory. `rows` = (rut, nombre, estado)."""

    def __init__(self, rows=()):
        self.por_rut: dict[str, tuple[str, str | None]] = {}
        self._por_clave: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)    # -> {rut: form as written}
        for rut, nombre, estado in rows:
            self.por_rut[rut] = (nombre, estado)
            stem, forma, _ = clave(nombre)
            self._por_clave[stem, _familia(forma)][rut] = forma

    def __bool__(self) -> bool:
        return bool(self.por_rut)

    def buscar(self, nombre: str) -> tuple[str | None, str | None]:
        """(rut, None) for a safe match, (rut, reason) for a near miss worth a look, (None, None)."""
        stem, forma, n_palabras = clave(nombre)
        if forma:
            corto = len(stem) < MIN_CON_FORMA or stem in _COMUNES
        else:
            corto = len(stem) < MIN_SIN_FORMA or n_palabras < 2
        found = self._por_clave.get((stem, _familia(forma)), {})
        if corto or len(found) != 1:        # SRL and LTDA are one family: 'X SRL' and 'X LTDA' make it ambiguous
            return None, None
        (rut, escrita), = found.items()
        if escrita != forma:
            return rut, "otra_forma_legal"
        return (rut, None) if rut.startswith(SERIES) else (rut, "otro_departamento")

    def candidatos(self, names) -> tuple[set[str], dict[str, str]]:
        """RUTs that the name forms of one actor match, and {rut: reason} of its near misses."""
        seguros: set[str] = set()
        dudosos: dict[str, str] = {}
        for name in names:
            rut, motivo = self.buscar(name)
            if rut and motivo:
                dudosos[rut] = motivo
            elif rut:
                seguros.add(rut)
        return seguros, {rut: motivo for rut, motivo in dudosos.items() if rut not in seguros}


def _familia(forma: str) -> str:
    return "SRL" if forma == "LTDA" else forma
