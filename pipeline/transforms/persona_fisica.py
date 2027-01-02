"""Is an `organizacion` entity possibly a natural person trading under their own name?

The extractor types as organizacion whatever follows "la empresa" / "la firma" / "proveedor",
and many suppliers are sole proprietors: the "company" is a person's name with a RUT. The
chatbot must not list those people in rankings, so `reso aliases` stores a conservative flag
(entities.posible_persona_fisica) computed here. Over-flagging is the safe direction: a
company wrongly flagged is counted instead of named; a person not flagged gets named.

The rule is therefore negative: an organization is flagged UNLESS something says it is one.

- not flagged: a legal suffix (SA, SAS, SRL, LTDA ...), an organization word (cooperativa,
  asociación, club, ministerio ... ORG_MARKERS), or a word of the organization vocabulary
  learned from the database (words used by two or more organizations that carry a marker,
  or by municipal offices, and never seen in a person's name)
- not flagged: names with digits, and one-word names (acronyms, trade names) unless the word
  is known from a person's name
- flagged: everything else (a name made of words that are not organization vocabulary), and
  any name whose context says "unipersonal" or gives a C.I. right after it

No list of names lives in the code: the given names, the name words and the organization
vocabulary are computed at run time from the `persona`, `organizacion` and `unidad` entities.
"""
from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass

from pipeline.transforms.normalize import norm

# The company forms. A name carrying one is a legal person whatever else it looks like.
LEGAL_SUFFIXES = frozenset(
    "SA SAS SRL LTDA LIMITADA CIA SC SCA SCS SAU SAD INC LLC LTD CORP GMBH SL SPA BV NV AG PLC".split()
)
# Words that name an organization, not a person (uppercase, no accents, as in valor_norm).
ORG_MARKERS = frozenset("""
    COMPANIA ONG COOPERATIVA COOPERATIVAS ASOCIACION FUNDACION CLUB SOCIEDAD MINISTERIO BANCO INSTITUTO
    INSTITUCION COMISION CONSORCIO UNIVERSIDAD FACULTAD FEDERACION SINDICATO CORPORACION AGENCIA
    ADMINISTRACION JUNTA TRIBUNAL PODER PRESIDENCIA INTENDENCIA MUNICIPIO EMPRESA EMPRESAS GRUPO GROUP
    CENTRO COLEGIO LICEO ESCUELA TEATRO HOSPITAL IGLESIA PARROQUIA MOVIMIENTO UNION CAMARA CONGRESO
    FIDEICOMISO EMBAJADA CONSULADO HOGAR SERVICIO SERVICIOS CONSTRUCCIONES CONSTRUCTORA TRANSPORTE
    TRANSPORTES INGENIERIA URUGUAY NACIONAL INTERNACIONAL MUTUALISTA MUTUAL CIRCULO LIGA COMITE CONSEJO
    DIRECCION ORGANIZACION RED COLECTIVO TALLER ESTUDIO EDIFICIO INSTALADORA IMPORTACIONES IMPORTADORA
    DISTRIBUIDORA COMERCIAL INDUSTRIAL EVENTOS PRODUCCIONES CONVENIO EJERCITO ESPACIO PROYECTO THE
    UDELAR PARTIDO
""".split())
_PARTICLES = frozenset("DE DEL LA LAS LOS DA DI DOS Y E".split())
# "... y otros", "... hnos": partnerships of people, the words are not part of a name.
_TAILS = frozenset("OTROS OTRO OTRA OTRAS HNOS HERMANOS HIJOS HIJO SUCESORES SUCESION SUC".split())
_DE_HECHO = "SOCIEDAD DE HECHO "            # a partnership of natural persons, named after them
_DE_HECHO_FINAL = re.compile(r"(?<=\w) SOCIEDAD(?: DE HECHO)?$")     # the same after the names (or cut short)
GIVEN_MIN_COUNT = 3        # a first word of this many person names is a given name
ORG_VOCAB_MIN_COUNT = 2    # a word of this many marked organizations / offices is organization vocabulary
MAX_NAME_WORDS = 9         # two full names joined by "y"
_CI_AFTER = r"\W{0,3}(?:TITULAR DE (?:LA )?)?(?:C\.? ?I\.?|CEDULA)(?![A-Z])"


@dataclass(frozen=True)
class Lexicon:
    given: frozenset        # frequent first words of person names
    names: frozenset        # every word of a person name
    org_vocab: frozenset    # words of organizations / offices that no person name has


def _words(valor_norm: str) -> list[str]:
    return [word for word in valor_norm.split() if word not in _PARTICLES]


def name_words(name: str) -> list[str]:
    """The words of a name that count: no particles, no '... y otros'."""
    return [word for word in _words(_sin_de_hecho(name)) if word not in _TAILS and len(word) > 1]


def has_legal_suffix(valor_norm: str) -> bool:
    words = valor_norm.split()
    # 'X S' is what is left of 'X S.A.' / 'X S A' when the source breaks the suffix
    return bool(LEGAL_SUFFIXES.intersection(words)) or (len(words) > 1 and words[-1] == "S")


def _sin_de_hecho(valor_norm: str) -> str:
    return _DE_HECHO_FINAL.sub("", valor_norm.removeprefix(_DE_HECHO))


def has_org_marker(valor_norm: str) -> bool:
    if has_legal_suffix(valor_norm):
        return True
    return bool(ORG_MARKERS.intersection(_sin_de_hecho(valor_norm).split()))


def build_lexicon(personas, organizaciones, unidades=()) -> Lexicon:
    """Lexicon from the valor_norm of the persona, organizacion and unidad entities."""
    first: Counter = Counter()
    names: set[str] = set()
    for valor in personas:
        words = _words(valor)
        if words:
            first[words[0]] += 1
            names.update(word for word in words if len(word) > 1)
    vocab: Counter = Counter()
    for valor in organizaciones:
        if has_org_marker(valor):
            vocab.update(set(_words(valor)))
    for valor in unidades:
        vocab.update(set(_words(valor)))
    return Lexicon(
        given=frozenset(word for word, n in first.items() if n >= GIVEN_MIN_COUNT and len(word) > 2),
        names=frozenset(names),
        org_vocab=frozenset(word for word, n in vocab.items()
                            if n >= ORG_VOCAB_MIN_COUNT and word not in names),
    )


def looks_like_person(valor_norm: str, lexicon: Lexicon) -> bool:
    """True when nothing in the name says 'organization' (see the module docstring)."""
    if has_org_marker(valor_norm):
        return False
    words = _words(re.sub(r"\b[DO] (?=[^\W\d]{2})", "", _sin_de_hecho(valor_norm)))      # "O'Neill"
    partnership = False
    while words and words[-1] in _TAILS:
        words.pop()
        partnership = True
    if not words or len(words) > MAX_NAME_WORDS:
        return False
    if not all(word.isalpha() and len(word) > 1 for word in words):
        return False                      # digits, initials, '&': a trade name or an acronym
    if len(words) == 1:                   # one word: only when it is known as a person's name
        word = words[0]
        return word not in lexicon.org_vocab and (
            partnership or word in lexicon.given or (len(word) > 2 and word in lexicon.names))
    org_words = sum(word in lexicon.org_vocab for word in words)
    if not org_words:
        return True
    # one organization word among known name words, with a given name: still a person's name
    # (a surname that happens to be used by companies and by no person seen so far)
    return (org_words == 1 and len(words) >= 3 and any(word in lexicon.given for word in words)
            and sum(word in lexicon.names for word in words) == len(words) - 1)


def context_says_person(valor_norm: str, contextos) -> bool:
    """'empresa unipersonal ...' anywhere, or a C.I. given right after the name."""
    words = valor_norm.split()
    after_name = re.compile(re.escape(words[-1]) + _CI_AFTER) if words else None
    for contexto in contextos:
        text = norm(contexto)
        if "UNIPERSONAL" in text or (after_name is not None and after_name.search(text)):
            return True
    return False


def classify(valor_norm: str, lexicon: Lexicon, contextos=()) -> bool:
    """The flag of one organization entity, before alias groups are taken into account."""
    if has_legal_suffix(valor_norm):
        return False
    if looks_like_person(valor_norm, lexicon):
        return True
    # the context is weaker evidence than the name: it never overrides an organization word
    return not has_org_marker(valor_norm) and context_says_person(valor_norm, contextos)
