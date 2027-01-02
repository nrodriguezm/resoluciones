"""Actors: one row per real-world party (company, public body, organization, natural person).

Pure rules used by `reso aliases` (pipeline/jobs/aliases.py::build_actores) and by `reso facts`
(pipeline/jobs/facts.py::link_partes). No database access and no list of private names here.

An actor is a group of `persona` / `organizacion` entities that hard evidence says are one party:

- the alias groups of `reso aliases` (same C.I., same RUT, signer forms, legal suffix);
- 'mismo_nombre': a persona and an organizacion with the same normalized name that appear in the
  same resolution (the sole proprietor the text calls "la empresa X");
- 'rut_unico': an organization that never has a RUT next to its name, but is the beneficiary of
  acts whose resolution carries exactly one RUT (other than the Intendencia's), always the same.

Two names under one RUT are NOT merged when both carry a legal suffix and nothing in the names
connects them (`names_conflict`): two different companies cannot share a RUT, so one of the two
attachments is wrong (a list "A SA y B SA, RUT x y z", or a typo in the source).

The C.I. is only ever a join key inside `reso aliases`; nothing here reads or stores one.
"""
from __future__ import annotations

import re

from pipeline.transforms import persona_fisica as pf

TIPOS = ("empresa", "organismo_publico", "organizacion", "persona_fisica")
RANKING_PERSONAS = "(personas físicas)"      # the one line that stands for every individual in a ranking

# ---------------------------------------------------------------- kind of actor

# Public bodies, by the words their names start with or contain (uppercase, no accents).
_PUBLIC_PREFIXES = (
    "MINISTERIO ", "PODER EJECUTIVO", "PODER JUDICIAL", "PODER LEGISLATIVO", "PRESIDENCIA DE LA REPUBLICA",
    "TRIBUNAL DE CUENTAS", "TRIBUNAL DE LO CONTENCIOSO", "JUNTA DEPARTAMENTAL", "JUNTA NACIONAL",
    "INTENDENCIA DE ", "INTENDENCIA DEPARTAMENTAL", "INTENDENCIA MUNICIPAL", "MUNICIPIO ", "CONGRESO DE INTENDENTES", "ADMINISTRACION NACIONAL ",
    "ADMINISTRACION DE LOS SERVICIOS DE SALUD", "ADMINISTRACION DE LAS OBRAS SANITARIAS",
    "DIRECCION NACIONAL ", "DIRECCION GENERAL ", "INSTITUTO NACIONAL ", "INSTITUTO DEL NINO",
    "INSTITUTO URUGUAYO DE METEOROLOGIA", "AGENCIA NACIONAL ", "AGENCIA DE GOBIERNO",
    "UNIVERSIDAD DE LA REPUBLICA", "UNIVERSIDAD DEL TRABAJO", "UNIVERSIDAD TECNOLOGICA",
    "BANCO CENTRAL", "BANCO DE LA REPUBLICA", "BANCO REPUBLICA", "BANCO HIPOTECARIO", "BANCO DE PREVISION",
    "BANCO DE SEGUROS", "OFICINA DE PLANEAMIENTO", "OFICINA NACIONAL ", "FISCALIA ", "CORTE ELECTORAL",
    "SUPREMA CORTE", "SECRETARIA NACIONAL ", "EJERCITO NACIONAL", "ARMADA NACIONAL", "FUERZA AEREA",
    "JEFATURA DE POLICIA", "EMBAJADA ", "CONSULADO ", "CORPORACION NACIONAL PARA EL DESARROLLO",
    "SERVICIO OFICIAL DE DIFUSION", "CAJA DE JUBILACIONES", "COMISION ADMINISTRADORA DEL RIO",
)
_PUBLIC_ACRONYMS = frozenset("""
    UDELAR BPS BSE DGI BROU ANEP INAU MIDES ANTEL OSE UTE MEC ASSE MTOP ANCAP MVOT MVOTMA MEF MSP ANV AGESIC
    INACOOP OPP UTU UTEC INUMET MGAP MIEM MDN MRREE MTSS MINTUR SODRE INISA INEFOP ANP BHU BCU TCR TCA INE ANII
    CND AFE INC INR INDA DINAMA DINAGUA DNA URSEC URSEA
""".split())
# Organizations that are not companies: their kind is in the name.
_NONPROFIT_WORDS = frozenset("""
    ASOCIACION FUNDACION CLUB COOPERATIVA COOPERATIVAS SINDICATO FEDERACION CONFEDERACION COMISION ONG IGLESIA
    PARROQUIA CONGREGACION UNIVERSIDAD INSTITUTO INSTITUCION CENTRO COLEGIO LICEO ESCUELA MUTUALISTA MUTUAL
    CAMARA UNION CIRCULO LIGA HOGAR MOVIMIENTO COMITE COLECTIVO RED ORGANIZACION OBRA COMUNIDAD CONSEJO
""".split())


def is_public_body(valor_norm: str) -> bool:
    return valor_norm in _PUBLIC_ACRONYMS or valor_norm.startswith(_PUBLIC_PREFIXES)


def actor_tipo(member_tipos, org_names, has_rut: bool, persona_flag: bool) -> str:
    """Kind of an actor from its member entities.

    persona_fisica: a `persona` entity is in the group. organismo_publico: a name of the group is
    a public body. empresa: a legal suffix; or, on a name that is not an association, club,
    cooperative..., a RUT or the sole-proprietor flag (`persona_flag`, the "empresa X" that is a
    person's name). organizacion: everything else (non-profits, and names with neither RUT nor
    legal suffix).
    """
    if "persona" in member_tipos:
        return "persona_fisica"
    if any(is_public_body(name) and not pf.has_legal_suffix(name) for name in org_names):
        return "organismo_publico"
    if any(pf.has_legal_suffix(name) for name in org_names):
        return "empresa"
    if any(_NONPROFIT_WORDS.intersection(name.split()) for name in org_names):
        return "organizacion"
    return "empresa" if has_rut or persona_flag else "organizacion"


# ---------------------------------------------------------------- names

_GENERIC_WORDS = frozenset("DE DEL LA LAS LOS EL Y E EN URUGUAY URUGUAYA URUGUAYO".split())


def _significant(valor_norm: str) -> list[str]:
    return [word for word in valor_norm.split()
            if word not in pf.LEGAL_SUFFIXES and word not in _GENERIC_WORDS and len(word) > 1]


def _initials(words: list[str]) -> str:
    return "".join(word[0] for word in words)


STEM_CHARS = 5       # 'HORMIGONES' and 'HORMIGON', 'CONSTRUCCIONES' and 'CONSTRUCIONES' are one word


def names_related(a: str, b: str) -> bool:
    """A word in common (same first letters; legal suffixes and filler words apart), or one name is
    the acronym of the other."""
    wa, wb = _significant(a), _significant(b)
    if {word[:STEM_CHARS] for word in wa} & {word[:STEM_CHARS] for word in wb}:
        return True
    for short, long in ((wa, wb), (wb, wa)):
        if len(short) == 1 and len(long) >= 2 and len(short[0]) >= 2 and _initials(long).startswith(short[0]):
            return True
    return False


def names_conflict(names_a, names_b) -> bool:
    """True when two groups of organization names must not be merged on a shared RUT: both have a
    name with a legal suffix and no name of one is related to a name of the other."""
    if not any(pf.has_legal_suffix(n) for n in names_a) or not any(pf.has_legal_suffix(n) for n in names_b):
        return False
    return not any(names_related(a, b) for a in names_a for b in names_b)


def sigla(nombre_norm: str, formas) -> str | None:
    """Short name of an organization, among the forms the resolutions use (`formas`: (valor_norm, resolutions)); None when there is none.

    Only a one-word form of the same actor whose letters come from the full name in order ('CUTCSA'), or a known public acronym. Never
    built here. A trade name, a misspelling or the full name written together is not a sigla.
    """
    full = [word for word in nombre_norm.split() if word not in pf.LEGAL_SUFFIXES]
    found: dict[str, int] = {}
    for valor, resoluciones in formas:
        words = [word for word in valor.split() if word not in pf.LEGAL_SUFFIXES]
        if len(full) < 2 or len(words) != 1 or not re.fullmatch(r"[A-Z]{2,9}", words[0]):
            continue
        word, letters = words[0], iter(nombre_norm)
        in_order = word[0] == nombre_norm[0] and all(letter in letters for letter in word)
        if word in full or word in nombre_norm.replace(" ", "") or not (in_order or word in _PUBLIC_ACRONYMS):
            continue
        found[word] = found.get(word, 0) + resoluciones
    return min(found, key=lambda word: (-found[word], word)) if found else None


def display_rank(tipo: str, valor_norm: str, resoluciones: int, entity_id: int, prefer_persona: bool):
    """Sort key of the member whose name stands for the actor (smallest wins). Deterministic.

    Persons: the form with most words, then the most frequent. Organizations: a form with a legal
    suffix first, then the most frequent form. Ties go to the oldest entity. The same order as the
    canonical of an alias group (`reso aliases`). In a group that has persona forms those come first.
    """
    if tipo == "persona":
        return (0 if prefer_persona else 1, -len(valor_norm.split()), -resoluciones, entity_id)
    return (1 if prefer_persona else 0, 0 if pf.has_legal_suffix(valor_norm) else 1, -resoluciones, entity_id)


# ---------------------------------------------------------------- acts and capacities

# tipo_acto -> the capacity (rol) of the party an act names. Anything else: 'interesado'.
STAFF_TIPOS = frozenset({
    "designacion", "asignacion_tareas", "contratacion", "compensacion", "horas_extras", "extension_horaria",
    "licencia", "traslado", "renuncia_baja", "personal_otros", "sumario", "llamado_concurso",
})
ROL_POR_TIPO = {
    "adjudicacion": "adjudicatario", "pago": "beneficiario", "reiteracion_gasto": "beneficiario",
    "multa": "sancionado", "clausura": "sancionado", "exoneracion": "exonerado", "convenio": "contraparte",
    "recurso": "recurrente", "accion_judicial": "parte", "permiso_transporte": "titular",
    "permiso_comercial": "titular", "espacio_publico": "titular", "viabilidad_uso": "titular",
    "excepcion_urbanistica": "titular", "urbanismo_otros": "titular",
    **{tipo: "funcionario" for tipo in STAFF_TIPOS},
}
# Acts whose single RUT can be taken as the RUT of the party they name (measured on the loaded data: docs/querying.md, section Actors).
RUT_UNICO_TIPOS = frozenset({"adjudicacion", "pago", "reiteracion_gasto", "multa", "clausura", "recurso"})
# Acts where an organization named in the summary is the party, when the classifier linked none.
RESUMEN_TIPOS = frozenset({"adjudicacion", "pago", "reiteracion_gasto", "multa", "clausura", "exoneracion",
                           "convenio"})
# Bodies every resolution mentions for procedural reasons: never taken as the party by the two rules above.
NO_PARTE = frozenset({
    "JUNTA DEPARTAMENTAL DE MONTEVIDEO", "TRIBUNAL DE CUENTAS", "TCR", "INTENDENCIA DE MONTEVIDEO",
    "TRIBUNAL DE LO CONTENCIOSO ADMINISTRATIVO", "PODER EJECUTIVO", "PODER JUDICIAL", "DGI", "BPS", "BSE", "BROU",
    "BANCO DE LA REPUBLICA ORIENTAL DEL URUGUAY", "BANCO DE SEGUROS DEL ESTADO", "BANCO DE PREVISION SOCIAL",
    "CONGRESO DE INTENDENTES",
})
# The tax office is cited in the operative part of payments and closures: a party only when the summary names it.
SOLO_SI_EN_RESUMEN = frozenset({"DGI"})
_DGI_RE = re.compile(r" (?:DGI|DIRECCION GENERAL IMPOSITIVA) ")


def flat(text: str | None) -> str:
    """' WORDS ONLY ' : uppercase without accents (the caller normalizes) and without punctuation,
    padded with spaces so `f' {name} ' in flat(text)` matches whole words."""
    return " " + re.sub(r"[^A-Z0-9&]+", " ", text or "").strip() + " "


def named_in(flat_resumen: str, valor_norm: str) -> bool:
    """Is the organization `valor_norm` named in the (flattened, normalized) summary?"""
    if valor_norm in SOLO_SI_EN_RESUMEN:
        return bool(_DGI_RE.search(flat_resumen))
    return f" {valor_norm} " in flat_resumen
