"""`reso publish`: build the sanitized copy of the database that the HTTP server reads.

The full database holds C.I. numbers as entities, inside texts and in the search indexes, and whoever can write SQL
can read them whatever is done to the results. So the HTTP server gets another file, without them:

- a C.I. entity keeps its id, so joins and counts give the same, but its value is an opaque token: a keyed hash,
  the same in every build. The key is RESO_CI_KEY or a random one kept in the data directory (.ci-key);
- the RUT of a natural person (a sole proprietor: ruts_de_personas) is masked in the texts and empty in the columns;
  those of companies and bodies stay, and so does a RUT that nothing proves to be of a person;
- a supplier number is the start of a RUT or leads to it: only those of companies stay (proveedores_empresa);
- what the views hide of a possible natural person is not in the tables either: the RUT of every flagged actor, and of the
  acts whose party is flagged, is empty;
- plates stay in the fine lists, which name nobody. Every other text has them masked, and there are no plate entities:
  their links would join a plate to the persons of the same resolution. The same for the register number ('padrón') of a
  vehicle; those of parcels stay;
- the personnel acts are not linked to their person (public.PRIVATE_VIEWS), and their texts do not name them: the charge and
  the office stay, and so does who signs;
- the number of a municipal account (sanitation, taxes) is masked in the acts whose party is, or may be, a natural person;
- every text column goes through privacy.sanitize, except the identifiers in _VERBATIM. The full-text indexes are
  built from the masked text;
- a passage that changed gets a new vector, computed from the masked text: a vector of the original can be compared
  with vectors of candidate numbers. They are cached, so each is computed once;
- tables that are not public (pipeline/tools/public.py) are not copied.

It writes a temporary file and renames it, so the server always sees a whole copy.
"""
from __future__ import annotations

import fcntl
import hashlib
import hmac
import multiprocessing
import os
import re
import secrets
import sqlite3
import sys
import time
from collections import Counter, deque
from functools import lru_cache
from multiprocessing.pool import ThreadPool
from pathlib import Path

import sqlite_vec

from pipeline import db
from pipeline.config import settings
from pipeline.jobs.embed import embedding_input
from pipeline.tools import privacy, public
from pipeline.transforms import embedder as embedder_mod
from pipeline.transforms import persona_fisica as pf
from pipeline.transforms.normalize import norm

# Columns that are identifiers of something else; digits in them are never a C.I.
_VERBATIM = {
    "resoluciones": {"unid", "numero", "expediente", "fecha", "source_url", "parsed_at"},
    "multas_transito": {"matricula", "matricula_raw"},
    "multas_matriculas": {"matricula"},
    "acto_urbanismo": {"padrones"},
    "acto_expropiacion": {"padrones"},
}
# Hashes of the source pages (they would confirm a guess) and the printed line of each traffic fine, which repeats
# the other columns. No tool reads them: empty in the copy.
_DROPPED = {("resoluciones", "payload_hash"), ("actos", "payload_hash"), ("multas_transito", "raw_line")}
# Masked in SQL, with a cache: many rows, few different values. The others go through a pool of processes.
_REPETITIVE = {"multas_transito", "multas_matriculas"}
# Tables of names, without a resolution to say which numbers of 6 digits are a C.I.: all the known ones are.
_NAMES = {"actores"}
# Entities whose value is a number of another kind.
_VERBATIM_TIPOS = ("expediente", "resolucion", "norma", "padron", "matricula", "monto", "licitacion")
# Columns that hold a RUT and nothing else: empty, not masked, when it is of a natural person. A mask would be one value
# for all of them.
_RUT_COLUMNS = {"rut", "beneficiario_rut"}
# Texts that can print a plate next to a name.
_PLATE_COLUMNS = {
    "resoluciones": {"resumen", "texto"}, "chunks": {"texto"}, "resolucion_entities": {"contexto"},
    "actos": {"beneficiario_nombre"}, "actores": {"nombre", "nombre_norm", "nombre_ranking"},
}
# Empty for an actor flagged as a possible natural person, and for an act whose party is one.
_FLAGGED_COLUMNS = {("actores", c): "posible_persona_fisica = 1" for c in
                    ("rut", "rut_fuente", "rut_valido", "rut_nombre", "rut_estado", "sigla")}
_VEHICLE_HINT = re.compile(r"(?i)padr|90\d|\bID\b")
_FLAGGED_COLUMNS["actos", "beneficiario_rut"] = "resolucion_id in (select id from temp.flagged_acts)"
# The RUTs that joined the forms of one name, when the name may be of a person.
_FLAGGED_COLUMNS["entity_aliases", "evidence"] = (
    "method = 'rut' and (canonical_id in (select id from src.entities where posible_persona_fisica = 1) or canonical_id in "
    "(select ae.entity_id from src.actor_entities ae join src.actores ac using (actor_id) where ac.posible_persona_fisica = 1))")
_PERSONNEL = ("(select resolucion_id from src.actos where tipo_acto in "
              f"({', '.join(repr(t) for t in public.PERSONNEL_TIPOS)}))")
# A personnel act is not found by its person, only by its text.
for _column in ("beneficiario_entity_id", "beneficiario_nombre"):
    _FLAGGED_COLUMNS["actos", _column] = f"resolucion_id in {_PERSONNEL}"
_LEFT_OUT = {
    # the signer stays: an official in the official role
    "resolucion_entities": "rol not like '\\_%' escape '\\' and entity_id not in (select id from src.entities where tipo = 'matricula') "
                           "and (resolucion_id, entity_id) not in (select resolucion_id, entity_id from temp.vehicle_links) "
                           f"and not (rol <> 'firmante' and resolucion_id in {_PERSONNEL} "
                           "and entity_id in (select id from src.entities where tipo in ('persona', 'ci')))",
    "acto_partes": f"resolucion_id not in {_PERSONNEL}",
    "actor_entities": "not (entity_id in (select id from src.entities where tipo = 'rut') "
                      "and actor_id in (select actor_id from src.actores where posible_persona_fisica = 1))",
}
# Kinds of act whose 'cuenta corriente' is a municipal account, and not the bank account of a payment. Out: those of a party known
# to be a company or body. In every other kind, only an account with the name of the tax beside it. Without a known party the number is masked: hiding too much is the safe side.
_ACCOUNT_TIPOS = ("prescripcion", "exoneracion", "otros", "recurso", "promulgacion", "proyecto_decreto", "reglamentacion")
_ACCOUNT_ACTS = f"""
select a.resolucion_id, a.tipo_acto in ({', '.join(repr(t) for t in _ACCOUNT_TIPOS)})
from src.actos a left join src.entities be on be.id = a.beneficiario_entity_id
where (be.tipo = 'persona' or be.posible_persona_fisica = 1 or not exists (select 1 from src.acto_partes p where p.resolucion_id = a.resolucion_id)
       or exists (select 1 from src.acto_partes p join src.actor_entities ae on ae.entity_id = p.entity_id
                  join src.actores ac on ac.actor_id = ae.actor_id where p.resolucion_id = a.resolucion_id and ac.posible_persona_fisica = 1))"""
_PERSONNEL_NAMES = f"""
select a.resolucion_id, e.nombre, e.valor_norm, re.rol from src.actos a cross join src.resolucion_entities re on re.resolucion_id = a.resolucion_id
cross join src.entities e on e.id = re.entity_id
where e.tipo = 'persona' and a.tipo_acto in ({', '.join(repr(t) for t in public.PERSONNEL_TIPOS)})"""
EMBED_BATCH = 256
COPY_BATCH = 500


class PublishError(Exception):
    pass


def load_key() -> bytes:
    """The key of the tokens. Without it a token could be reversed by hashing every possible number."""
    given = os.getenv("RESO_CI_KEY", "").strip()
    if given:
        if len(given) < 32:
            raise PublishError("RESO_CI_KEY must have 32 characters or more")
        return given.encode()
    path = settings.DATA_DIR / ".ci-key"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(secrets.token_hex(32))
    key = path.read_text().strip()
    if len(key) < 32:
        raise PublishError(f"{path} is damaged: delete it and run `reso publish` again")
    return key.encode()


def ci_token(key: bytes, value: str) -> str:
    """'CI:' and 16 letters. No digits, so that no masking rule can take it for a number."""
    digest = hmac.new(key, value.encode(), hashlib.sha256).hexdigest()[:16]
    return "CI:" + digest.translate(str.maketrans("0123456789abcdef", "ABCDEFGHIJKLMNOP"))


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


_RUT_RE = re.compile(r"(?<!\d)(?<!\d[ .-])\d(?:[ .-]?\d){11}(?![ .-]?\d)")        # not a part of an expediente
_RUT_CUE = re.compile(r"[\s,;:(]*(?:\b(?:con|titular del?|cuyo|y)\s+)?(?:\bel\s+)?(?:\bn(?:[uú]mero|ro\.?|\.?[º°])\s+de\s+)?\bR\.?U\.?T\b\.?"
                      r"(?:\W|[ºª]|\b(?:n[uú]mero|n[ºª]|n\w{0,2}|con|es|el)\b)*$", re.I)
_PERSON_BEFORE = re.compile(r"\b(?:C ?I|CEDULA|SR|SRA|DR|DRA|CR|CRA|ARQ|ESC|CIUDADAN[OA]|UNIPERSONAL)\b")
_ORG_BEFORE = re.compile(r"\b(?:S ?A ?S?|S ?R ?L|COOPERATIVA|ASOCIACION|FUNDACION|CLUB|FEDERACION|SINDICATO|IGLESIA|PARROQUIA"
                         r"|FIDEICOMISO|CONSORCIO|COLEGIO|ESCUELA|LICEO|INSTITUTO|BANCO|OBRA SOCIAL|%s)\b" % "|".join(sorted(pf.LEGAL_SUFFIXES)))


def _name_before(text: str, start: int) -> str:
    """The name printed right before a RUT, normalized: '..., al Sr. Fulano Inventado, RUT' -> 'AL SR FULANO INVENTADO'."""
    before = _RUT_CUE.sub("", re.split(r"\d{9,}", text[max(0, start - 90):start])[-1])
    parts = [part for part in re.split(r"[,;|()\n]", before) if part.strip()]
    return norm(parts[-1]).replace(".", " ") if parts else ""


def ruts_de_personas(conn, schema: str = "src") -> frozenset:
    """The RUTs that may be of a natural person, to be masked in the texts of the copy.

    Those of a party flagged as a possible natural person (pipeline/transforms/persona_fisica.py), unless something says
    that the number is of a company: a party that is not flagged has it, it is in the supplier register (which has no
    natural persons), or most texts print it right after a name with a company form or an organization word. The last sign
    is not heard for a `persona_fisica`: the name there can be of the company the person acts for. Without any sign the
    number is masked: hiding too much is the safe side.

    And those that no named party has, when a text prints one right after a C.I., 'Sr.' or 'unipersonal': the holder of a
    permit or the author of an appeal is not always linked to the number."""
    flagged: set[str] = set()
    persons: set[str] = set()
    companies: set[str] = set()
    for rut, nombre, tipo, flag in conn.execute(
            f"select rut, nombre_norm, tipo, posible_persona_fisica from {schema}.actores where rut is not null union all "
            f"select a.beneficiario_rut, coalesce(c.nombre_norm, ''), c.tipo, c.posible_persona_fisica from {schema}.actos a "
            f"join {schema}.actor_entities ae on ae.entity_id = a.beneficiario_entity_id "
            f"join {schema}.actores c on c.actor_id = ae.actor_id where a.beneficiario_rut is not null"):
        if flag:
            flagged.add(rut)
            if tipo == "persona_fisica":
                persons.add(rut)
        elif not nombre.startswith("RUT "):          # an actor known only by its number says nothing
            companies.add(rut)
    if ("rut_registro",) in conn.execute(f"select name from {schema}.sqlite_master where type = 'table'").fetchall():
        companies.update(row[0] for row in conn.execute(f"select rut from {schema}.rut_registro"))
    candidates = flagged - companies
    printed: Counter = Counter()
    as_company: Counter = Counter()
    for row in conn.execute(f"select resumen, texto from {schema}.resoluciones"):
        for text in filter(None, row):
            for match in _RUT_RE.finditer(text):
                rut = re.sub(r"\D", "", match.group())
                if rut in companies or rut in persons:
                    continue
                name = _name_before(text, match.start())
                company = bool(_ORG_BEFORE.search(name))
                if rut in candidates:
                    printed[rut] += bool(name)
                    as_company[rut] += company
                elif not company and _PERSON_BEFORE.search(name):
                    persons.add(rut)
    return frozenset(persons - companies | {rut for rut in candidates if as_company[rut] * 2 <= printed[rut]})


_COMPANY_WORDS = re.compile(r"^.*\b(?:EMPRESA|FIRMA|PROVEEDOR|PROVEEDORA|ACREEDOR|COMERCIAL)\b\.?|^(?:A|AL|A LA|EL|LA|DE|DEL|DE LA|Y|POR|CON) ")
_NOT_A_NAME = re.compile(r"(?:\W|\b(?:Y|CON|EL|LA|DEL?|NUMERO|NUM|NROS?|NOS?|N|[AO]|SAP|CODIGO|IC|RUT|ACTUAL|COMO|QUE|ES|SU|NO)\b)*")
_NO_NAME = re.compile(r"\bINSCRIPT[AO]S? COMO$")          # 'fue inscripta como Proveedor en SAP con el Nº ...'


def _sides(text: str, start: int, end: int) -> tuple[str, str]:
    """What is printed right before and right after a supplier number, normalized, up to the next comma."""
    cut = re.split(r"(?i)\b(?:proveedor|acreedor|interlocutor|IC\b|R\.?U\.?T\b)", text[max(0, start - 140):start])
    if len(cut) == 1:                    # the cell of a table: its word is in the header
        cut = [cut[0].rpartition("\n")[2], ""]
    before = [name for part in re.split(r"[,;:|()\n]|\b\d{4,}", "".join(cut[:-1])[-110:]) if (name := _plain(part))]
    after = [name for part in re.split(r"[,;|()\n]|\b\d{4,}", text[end:end + 90]) if (name := _plain(part))]
    name = before[-1] if before else ""
    while (shorter := _COMPANY_WORDS.sub("", name).strip()) != name:
        name = shorter
    return name, after[0] if after else ""


def _plain(part: str) -> str:
    """A name without dots, its legal form in one word ('Ficticia S. A.' -> 'FICTICIA SA'); '' for 'con el número de'."""
    name = " ".join(norm(part).replace(".", " ").replace("-", " ").split())
    for form in ("S A S", "S R L", "S A"):
        name = re.sub(rf"\b{form}\b", form.replace(" ", ""), name)
    return "" if _NOT_A_NAME.fullmatch(name) else name


def _ends_with(text: str, names: set) -> bool:
    words = text.split()
    return any(" ".join(words[i:]) in names for i in range(len(words)))


def proveedores_empresa(conn, personas: frozenset, schema: str = "src") -> frozenset:
    """The supplier numbers that are of a company or body, cut to 10 digits: the others are masked in the copy.

    A number of 10 or 12 digits is the start of a RUT: it is of a company if a party that is not flagged or the supplier
    register has that RUT. Any other, and the short numbers of the accounting system, need that most of the texts print it
    next to a name with a company form, or to the name of an organization that is not flagged. Without a sign it is masked."""
    starts = {rut[:10] for rut in personas}
    companies = {row[0][:10] for row in conn.execute(
        f"select rut from {schema}.actores where rut is not null and posible_persona_fisica = 0 and nombre_norm not like 'RUT %'")}
    if conn.execute(f"select 1 from {schema}.sqlite_master where type = 'table' and name = 'rut_registro'").fetchone():
        companies.update(row[0][:10] for row in conn.execute(f"select rut from {schema}.rut_registro"))
    names: dict[bool, set] = {True: set(), False: set()}
    for name, flag in conn.execute(f"select valor_norm, coalesce(posible_persona_fisica, tipo = 'persona') from {schema}.entities "
                                   "where tipo in ('persona', 'organizacion')"):
        names[bool(flag)].add(" ".join(name.replace(".", " ").split()))
    organizations = names[False] - names[True] - {""}
    printed: Counter = Counter()
    as_company: Counter = Counter()
    for row in conn.execute(f"select resumen, texto from {schema}.resoluciones"):
        for text in filter(None, row):
            for start, end, digits in privacy.supplier_numbers(text):
                number = digits[:10]
                if number in companies or number in starts:
                    continue
                rut = re.search(r"(?<!\d)(\d{10})\d{2}\W{1,4}(?:con el\s)?\w{9,10}\W[^\d\n]{0,12}$", text[max(0, start - 50):start])
                if rut and rut.group(1) in companies:        # 'RUT 219999910011, Proveedor Nº ...'
                    printed[number] += 1
                    as_company[number] += 1
                    continue
                before, after = _sides(text, start, end)
                if not (before or after) or _NO_NAME.search(before):
                    continue
                printed[number] += 1
                as_company[number] += (pf.has_org_marker(before) or before in organizations) or (
                    not _ends_with(before, names[True]) and (pf.has_legal_suffix(after) or after in organizations))
    return frozenset(companies - starts | {number for number in printed if as_company[number] * 2 > printed[number]})


def proveedores_sin_nombre(conn, companies: frozenset, schema: str = "src") -> frozenset:
    """The RUTs of the suppliers known only by that number ('a favor del proveedor, número de RUT: ...') that nothing proves
    to be of a company. Many are artists that got a grant: masked like those of natural persons."""
    unnamed = {row[0] for row in conn.execute(
        f"select rut from {schema}.actores where rut is not null and nombre_norm like 'RUT %' and posible_persona_fisica = 0")
        if row[0][:10] not in companies}
    called = {digits[:10] for row in conn.execute(f"select resumen, texto from {schema}.resoluciones") for text in filter(None, row)
              for _, _, digits in privacy.supplier_numbers(text)} if unnamed else set()
    return frozenset(rut for rut in unnamed if rut[:10] in called)


_pool_known: frozenset = frozenset()
_pool_ruts: frozenset = frozenset()
_pool_companies: frozenset | None = None


def _pool_init(known: frozenset, ruts: frozenset = frozenset(), companies: frozenset | None = None) -> None:
    global _pool_known, _pool_ruts, _pool_companies
    _pool_known, _pool_ruts, _pool_companies = known, ruts, companies


def _mask_rows(rows: list[tuple], masked: list[bool], resolucion: int | None, short: dict,
               names: bool, ruts: frozenset = frozenset(), plates: frozenset = frozenset(),
               lists: frozenset = frozenset(), cued: dict | None = None, vehicles: dict | None = None,
               suppliers: dict | None = None, accounts: dict | None = None, persons: dict | None = None) -> list[tuple]:
    """`ruts`: positions of the columns that hold a RUT. `plates`: those where plates and register numbers of vehicles are
    masked, except in the resolutions of `lists`, the traffic-fine lists. `cued`, `vehicles`, `suppliers`: resolution -> the
    plates, register numbers and supplier numbers to mask that its texts call so. `accounts`, `persons`: the same for the numbers
    of municipal accounts, and for the names of a personnel act (those to mask, those that stay)."""
    def of(numbers: dict | None, row: tuple) -> frozenset:
        return (numbers or {}).get(row[resolucion], frozenset()) if resolucion is not None else frozenset()

    out = []
    for row in rows:
        here = row[resolucion] if resolucion is not None else None
        if plates and here in (accounts or ()):
            row = tuple(privacy.mask_accounts(value, accounts[here]) if i in plates and isinstance(value, str) else value for i, value in enumerate(row))
        if plates and not (resolucion is not None and row[resolucion] in lists):
            row = tuple(privacy.mask_vehicle_numbers(privacy.mask_plates(value, of(cued, row)), of(vehicles, row))
                        if i in plates and isinstance(value, str) else value for i, value in enumerate(row))
        mine = _pool_known if names else short.get(row[resolucion], frozenset()) if resolucion is not None else frozenset()
        row = tuple(
            None if isinstance(value, bytes) or i in ruts and value in _pool_ruts else
            privacy.sanitize(value, _pool_known, mine, _pool_ruts, _pool_companies, of(suppliers, row)) if mask and isinstance(value, str) else value
            for i, (value, mask) in enumerate(zip(row, masked)))
        if plates and here in (persons or ()):           # last: a number printed against a name ends where its mask begins
            row = tuple(privacy.mask_names(value, *persons[here]) if i in plates and isinstance(value, str) else value for i, value in enumerate(row))
        out.append(row)
    return out


class _Builder:
    def __init__(self, conn: sqlite3.Connection, key: bytes):
        self.conn, self.key = conn, key
        self.objects = {(kind, name): sql for kind, name, sql in conn.execute(
            "select type, name, sql from src.sqlite_master where sql is not null")}
        self.known = frozenset(filter(None, (privacy.ci_core(row[0]) for row in conn.execute(
            "select valor_norm from src.entities where tipo = 'ci'"))))
        self.short: dict[int, frozenset] = {}         # resolucion -> its C.I. numbers of 6 digits
        for resolucion_id, value in conn.execute(
                "select re.resolucion_id, e.valor_norm from src.entities e join src.resolucion_entities re "
                "on re.entity_id = e.id where e.tipo = 'ci' and length(e.valor_norm) = 6"):
            self.short[resolucion_id] = self.short.get(resolucion_id, frozenset()) | {value}
        self.ruts = ruts_de_personas(conn)
        self.lists = frozenset(row[0] for row in conn.execute(
            "select resolucion_id from src.actos where tipo_acto = 'multas_transito_lote'"))
        self.companies = proveedores_empresa(conn, self.ruts)
        self.ruts |= proveedores_sin_nombre(conn, self.companies)
        self.cued: dict[int, frozenset] = {}
        self.vehicles: dict[int, frozenset] = {}
        self.suppliers: dict[int, frozenset] = {}
        self.accounts: dict[int, frozenset] = {}      # resolucion -> its municipal accounts, unless they are of a company or body
        personales = dict(tuple(row) for row in conn.execute(_ACCOUNT_ACTS))        # resolucion -> all its accounts are municipal
        # resolucion -> (names to mask, names that stay) of the personnel acts
        self.persons: dict[int, tuple] = {row[0]: (set(), set()) for row in conn.execute(_PERSONNEL[1:-1])}
        for resolucion_id, nombre, valor, rol in conn.execute(_PERSONNEL_NAMES):
            self.persons[resolucion_id][rol == "firmante"].update(" ".join(re.findall(r"[A-Z0-9]+", privacy.fold(n))) for n in (nombre, valor) if n)
        known = privacy.name_words(row[0] for row in conn.execute("select nombre from src.entities where tipo = 'persona'"))
        personal = "select id, resumen || char(10) || texto from src.resoluciones where id in " + _PERSONNEL
        common = privacy.common_words(row[1] for row in conn.execute(personal))
        for resolucion_id, texto in conn.execute(personal):
            self.persons[resolucion_id][0].update(privacy.listed_names(texto or "", known, common))
        self.persons = {k: (frozenset(names - keep), frozenset(keep)) for k, (names, keep) in self.persons.items()}
        for resolucion_id, *texts in conn.execute("select id, resumen, texto from src.resoluciones"):
            texts = [text for text in texts if text]
            if found := {digits for text in texts for _, _, digits in privacy.supplier_numbers(text)
                         if digits[:10] not in self.companies}:
                self.suppliers[resolucion_id] = frozenset(found)
            if resolucion_id in personales and (found := set().union(*(privacy.account_numbers(t or "", not personales[resolucion_id]) for t in texts))):
                self.accounts[resolucion_id] = frozenset(found)
            if resolucion_id in self.lists:
                continue
            if found := set().union(*map(privacy.cued_plates, texts)):
                self.cued[resolucion_id] = frozenset(found)
            if found := set().union(*(privacy.vehicle_numbers(privacy.mask_plates(text)) for text in texts if _VEHICLE_HINT.search(text))):
                self.vehicles[resolucion_id] = frozenset(found)
        conn.execute("create temp table account_acts (id integer primary key)")
        conn.executemany("insert into account_acts values (?)", [(resolucion_id,) for resolucion_id in self.accounts])
        # and the ones the extractor found, in any spelling ('Sueños del Sur 2024' is not one, 'SA 999901' is an act of an inspector)
        for resolucion_id, plate in conn.execute(
                "select re.resolucion_id, e.valor_norm from src.entities e join src.resolucion_entities re "
                "on re.entity_id = e.id where e.tipo = 'matricula'"):
            if resolucion_id not in self.lists and re.fullmatch(r"(?!SUR|SA\d)[A-Z]{2,3}\d{3,6}", plate):
                self.cued[resolucion_id] = self.cued.get(resolucion_id, frozenset()) | {plate}
        # the register number of a vehicle is an entity of tipo padron like those of the parcels
        conn.execute("create temp table vehicle_links (resolucion_id integer, entity_id integer, primary key (resolucion_id, entity_id))")
        conn.executemany("insert or ignore into vehicle_links values (?, ?)", [
            (resolucion_id, entity_id) for resolucion_id, entity_id, number in conn.execute(
                "select re.resolucion_id, e.id, e.valor_norm from src.entities e join src.resolucion_entities re on re.entity_id = e.id "
                "where e.tipo = 'padron'").fetchall() if re.sub(r"\D", "", number) in self.vehicles.get(resolucion_id, ())])
        conn.execute("create temp table vehicle_entities (id integer primary key)")
        conn.execute("insert into vehicle_entities select distinct entity_id from vehicle_links v where not exists (select 1 from "
                     "src.resolucion_entities re where re.entity_id = v.entity_id and not exists (select 1 from vehicle_links o "
                     "where o.resolucion_id = re.resolucion_id and o.entity_id = re.entity_id))")
        conn.execute("create temp table flagged_acts (id integer primary key)")
        conn.execute(
            "insert or ignore into flagged_acts select a.resolucion_id from src.actos a "
            "left join src.entities be on be.id = a.beneficiario_entity_id "
            "left join src.acto_partes ap on ap.resolucion_id = a.resolucion_id and ap.principal = 1 "
            "left join src.actor_entities ae on ae.entity_id = ap.entity_id "
            "left join src.actores ac on ac.actor_id = ae.actor_id where a.beneficiario_rut is not null "
            "and (be.tipo = 'persona' or be.posible_persona_fisica = 1 or ac.posible_persona_fisica = 1)")
        cached = lru_cache(200_000)(lambda text: privacy.sanitize(text, self.known, ruts=self.ruts, companies=self.companies))
        conn.create_function("ci_mask", 1, cached)
        # In a name there are no parcels: a known number of 6 digits is a C.I. there.
        conn.create_function("ci_mask_name", 1, lambda text: privacy.sanitize(
            privacy.mask_vehicle_numbers(privacy.mask_plates(text)), self.known, self.known, self.ruts, self.companies))
        conn.create_function("ci_token", 1, lambda value: ci_token(key, value))
        conn.create_function("rut_persona", 1, lambda value: value in self.ruts)
        conn.create_function("rut_token", 1, lambda value: "RUT:" + ci_token(key, value)[3:])

    def columns(self, table: str) -> list[str]:
        return [row[1] for row in self.conn.execute(f"pragma src.table_info({_quoted(table)})")]

    def copy_table(self, table: str, pool) -> int:
        """The table with every text column masked. A column nobody listed is masked too."""
        columns = self.columns(table)
        names = ", ".join(map(_quoted, columns))
        self.conn.execute(self.objects["table", table])
        sources = ["''" if (table, c) in _DROPPED else
                   f"case when {_FLAGGED_COLUMNS[table, c]} then null else {_quoted(c)} end" if (table, c) in _FLAGGED_COLUMNS
                   else _quoted(c) for c in columns]
        masked = [c not in _VERBATIM.get(table, ()) for c in columns]
        where = f" where {_LEFT_OUT[table]}" if table in _LEFT_OUT else ""
        if table in _REPETITIVE:
            sources = [f"case when typeof({s}) = 'text' and {s} glob '*[0-9]*' then ci_mask({s}) else {s} end"
                       if m and s != "''" else s for s, m in zip(sources, masked)]
            return self.conn.execute(f"insert into main.{_quoted(table)} ({names}) "
                                     f"select {', '.join(sources)} from src.{_quoted(table)}{where}").rowcount
        resolucion = columns.index("id") if table == "resoluciones" else (
            columns.index("resolucion_id") if "resolucion_id" in columns else None)
        ruts = frozenset(i for i, c in enumerate(columns) if c in _RUT_COLUMNS)
        plates = frozenset(i for i, c in enumerate(columns) if c in _PLATE_COLUMNS.get(table, ()))
        rows = self.conn.execute(f"select {', '.join(sources)} from src.{_quoted(table)}{where}")
        insert = f"insert into main.{_quoted(table)} ({names}) values ({', '.join('?' * len(columns))})"
        done = 0
        # `waiting` bounds the rows in memory: the pool would read the whole table ahead of the inserts.
        waiting: deque = deque()
        while True:
            batch = rows.fetchmany(COPY_BATCH)
            if batch:
                short = {row[resolucion]: self.short[row[resolucion]] for row in batch
                         if row[resolucion] in self.short} if resolucion is not None else {}
                lists = frozenset(row[resolucion] for row in batch) & self.lists if resolucion is not None else frozenset()
                here = [{row[resolucion]: numbers[row[resolucion]] for row in batch if row[resolucion] in numbers}
                        if resolucion is not None else {} for numbers in (self.cued, self.vehicles, self.suppliers, self.accounts, self.persons)]
                waiting.append(pool.apply_async(
                    _mask_rows, (batch, masked, resolucion, short, table in _NAMES, ruts, plates, lists, *here)))
            while waiting and (not batch or len(waiting) >= 32):
                result = waiting.popleft().get()
                self.conn.executemany(insert, result)
                done += len(result)
            if not batch:
                return done

    def copy_entities(self) -> int:
        columns = self.columns("entities")
        special = {
            "valor_norm": "case when tipo = 'ci' then ci_token(valor_norm) "
                          "when tipo = 'rut' and rut_persona(valor_norm) then rut_token(valor_norm) when {v} then valor_norm "
                          "else ci_mask_name(valor_norm) end",
            "nombre": f"case when tipo = 'ci' then 'C.I. {privacy.MASK}' when {{v}} then nombre "
                      "else ci_mask_name(nombre) end",
            "nombre_norm": f"case when tipo = 'ci' then 'C.I. {privacy.MASK}' when {{v}} then nombre_norm "
                           "when nombre_norm is not null then ci_mask_name(nombre_norm) end",
        }
        verbatim = f"tipo in ({', '.join(repr(t) for t in _VERBATIM_TIPOS)})"
        exprs = [special[c].format(v=verbatim) if c in special else _quoted(c) for c in columns]
        self.conn.execute(self.objects["table", "entities"])
        names = ", ".join(map(_quoted, columns))
        # (tipo, valor_norm) is unique: two names that only differ in a number they should not carry would collide.
        kept = self.conn.execute(
            f"insert or ignore into main.entities ({names}) select {', '.join(exprs)} from src.entities "
            "where tipo not like '\\_%' escape '\\' and tipo <> 'matricula' and id not in temp.vehicle_entities order by id").rowcount
        special["valor_norm"] = "ci_mask_name(valor_norm) || ' #' || id"
        exprs = [special[c].format(v=verbatim) if c in special else _quoted(c) for c in columns]
        again = self.conn.execute(
            f"insert into main.entities ({names}) select {', '.join(exprs)} from src.entities where tipo not in ('ci', 'matricula') and "
            "tipo not like '\\_%' escape '\\' and id not in temp.vehicle_entities and id not in (select id from main.entities)").rowcount
        return kept + again

    def finish_objects(self) -> None:
        for (kind, name), sql in self.objects.items():
            table = self.conn.execute("select tbl_name from src.sqlite_master where name = ?", (name,)).fetchone()[0]
            if kind == "index" and table in public.PUBLIC_TABLES:
                self.conn.execute(sql)
        for name in ("resoluciones_fts", "entities_fts"):
            self.conn.execute(self.objects["table", name])
            self.conn.execute(f"insert into main.{name}({name}) values ('rebuild')")
        for (kind, name), sql in self.objects.items():
            if kind == "view" and name.startswith(public.VIEW_PREFIX) and name not in public.PRIVATE_VIEWS:
                self.conn.execute(sql)

    def copy_vectors(self, cache_path: Path, embedder) -> dict:
        """The vectors, recomputed for the passages that the masking changed."""
        conn = self.conn
        conn.execute(self.objects["table", "chunks_vec"])
        conn.execute("create temp table changed (id integer primary key)")
        conn.execute("insert into changed select p.id from main.chunks p join src.chunks f on f.id = p.id "
                     "where f.texto <> p.texto or (p.seq = 0 and exists (select 1 from main.resoluciones a "
                     "join src.resoluciones b on b.id = a.id where a.id = p.resolucion_id and a.tema is not b.tema))")
        conn.execute("insert into main.chunks_vec (rowid, embedding) select rowid, embedding from src.chunks_vec "
                     "where rowid not in (select id from changed) and rowid in (select id from main.chunks)")
        cache = sqlite3.connect(cache_path)
        try:
            cache.execute("create table if not exists vectors (key blob primary key, embedding blob) without rowid")
            rows = conn.execute(
                "select c.id, c.seq, c.texto, r.tema, c.embedding_model from main.chunks c "
                "join main.resoluciones r on r.id = c.resolucion_id "
                "where c.id in (select id from changed) and c.embedding_model is not null").fetchall()
            out = {"vectors_changed": len(rows), "vectors_computed": 0}
            for start in range(0, len(rows), EMBED_BATCH):
                batch = []
                for chunk_id, seq, texto, tema, model in rows[start:start + EMBED_BATCH]:
                    text = embedding_input(texto, seq, tema)
                    batch.append((chunk_id, hashlib.sha256(f"{model}\0{text}".encode()).digest(), text))
                found = {k: cache.execute("select embedding from vectors where key = ?", (k,)).fetchone()
                         for _, k, _ in batch}
                missing = {k: text for _, k, text in batch if found[k] is None}
                if missing:
                    embedder = embedder or embedder_mod.get_embedder()
                    for k, vector in zip(missing, embedder.embed(list(missing.values()))):
                        found[k] = (sqlite_vec.serialize_float32(vector.tolist()),)
                        cache.execute("insert or replace into vectors values (?, ?)", (k, found[k][0]))
                    cache.commit()
                    out["vectors_computed"] += len(missing)
                conn.executemany("insert into main.chunks_vec (rowid, embedding) values (?, ?)",
                                 [(chunk_id, found[k][0]) for chunk_id, k, _ in batch])
            return out
        finally:
            cache.close()

    def _supplier_left(self, text: str, resolucion_id: int) -> bool:
        return any(digits[:10] not in self.companies for _, _, digits in privacy.supplier_numbers(text)) or any(
            len(digits) > 8 and re.search(rf"(?<!\d){digits}(?!\d)", text) for digits in self.suppliers.get(resolucion_id, ()))

    def check(self) -> None:
        """What must hold in the copy, whatever the code above does."""
        for source in ("entities where tipo = 'rut' and rut_persona(valor_norm)", "actores where rut_persona(rut)",
                       "actos where rut_persona(beneficiario_rut)"):
            if self.conn.execute(f"select count(*) from main.{source}").fetchone()[0]:
                raise PublishError(f"the RUT of a natural person is in {source.split()[0]}")
        for what, source in (
                ("the RUT of a possible natural person is in actores", "actores where posible_persona_fisica = 1 and rut is not null"),
                ("the RUT of a possible natural person is linked to its actor",
                 "actor_entities ae join main.actores using (actor_id) join main.entities e on e.id = ae.entity_id "
                 "where actores.posible_persona_fisica = 1 and e.tipo = 'rut'"),
                ("the RUT of a possible natural person is in actos",
                 "actos where beneficiario_rut is not null and resolucion_id in (select id from temp.flagged_acts)"),
                ("a plate is an entity", "entities where tipo = 'matricula'"),
                ("a personnel act is linked to its person", "actos where coalesce(beneficiario_entity_id, beneficiario_nombre) is not null and tipo_acto in "
                 f"({', '.join(repr(t) for t in public.PERSONNEL_TIPOS)})"),
                ("a personnel act is linked to its person", "acto_partes join main.actos using (resolucion_id) where tipo_acto in "
                 f"({', '.join(repr(t) for t in public.PERSONNEL_TIPOS)})")):
            if self.conn.execute(f"select count(*) from main.{source}").fetchone()[0]:
                raise PublishError(what)
        bad = self.conn.execute("select count(*) from main.entities where tipo = 'ci' and (valor_norm not glob "
                                "'CI:[A-P]*' or valor_norm glob '*[0-9]*' or nombre glob '*[0-9]*' "
                                "or nombre_norm glob '*[0-9]*')").fetchone()[0]
        if bad:
            raise PublishError(f"{bad} C.I. entities kept their number")
        for table, column, key in (("resoluciones", "resumen", "id"), ("resoluciones", "texto", "id"), ("chunks", "texto", "resolucion_id"),
                                   ("resolucion_entities", "contexto", "resolucion_id")):
            for where, what, left in (
                    ("tipo_acto in (%s)" % ", ".join(repr(t) for t in public.PERSONNEL_TIPOS), "the name of a person is in a personnel act",
                     lambda rid, text: privacy.mask_names(text, *self.persons.get(rid, (frozenset(), frozenset()))) != text),
                    ("resolucion_id in (select id from temp.account_acts)", "the municipal account of a natural person is",
                     lambda rid, text: privacy.mask_accounts(text, self.accounts[rid]) != text)):
                for resolucion_id, text in self.conn.execute(
                        f"select {key}, {column} from main.{table} where {column} is not null and {key} in (select resolucion_id from main.actos where {where})"):
                    if left(resolucion_id, text):
                        raise PublishError(f"{what} in {table}.{column} (resolucion {resolucion_id})")
        for table, column, key in (("resoluciones", "resumen", "id"), ("resoluciones", "texto", "id"), ("chunks", "texto", "resolucion_id"),
                                   ("resolucion_entities", "contexto", "resolucion_id"), ("actos", "beneficiario_nombre", "resolucion_id")):
            for resolucion_id, text in self.conn.execute(f"select {key}, {column} from main.{table} where {column} glob '*[0-9][0-9][0-9]*'"):
                if self._supplier_left(text, resolucion_id):
                    raise PublishError(f"the supplier number of a possible natural person is in {table}.{column}")
                if privacy.mask_passports(text) != text:
                    raise PublishError(f"a passport number is in {table}.{column}")
                if resolucion_id not in self.lists and _VEHICLE_HINT.search(text) and privacy.vehicle_numbers(text):
                    raise PublishError(f"the register number of a vehicle is in {table}.{column}")
        for table in self.conn.execute("select name from main.sqlite_master where type = 'table'").fetchall():
            name = table[0]
            if name not in (*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL) and not name.startswith(
                    (*(f"{v}_" for v in public.PUBLIC_VIRTUAL), "sqlite_")):
                raise PublishError(f"table {name} is not public")
        for (view,) in self.conn.execute("select name from main.sqlite_master where type = 'view'").fetchall():
            self.conn.execute(f"select * from main.{_quoted(view)} limit 0")     # fails if it reads a private table


LOCK_POLL_SECONDS = 2.0
WAIT_SECONDS = 1800          # of --wait alone. One publish takes about 4 minutes


def build(source: Path, target: Path, key: bytes, embedder=None, cache_path: Path | None = None,
          processes: int | None = None, wait: float = 0) -> dict:
    """Write the sanitized copy of `source` in `target`. Returns metrics. `wait`: seconds to wait for another publish to end."""
    started = time.monotonic()
    source, target = Path(source), Path(target)
    if source.resolve() == target.resolve():
        raise PublishError("the copy cannot replace the database")
    target.parent.mkdir(parents=True, exist_ok=True)
    processes = processes or int(os.getenv("RESO_PUBLISH_PROCESSES", "0")) or min(8, os.cpu_count() or 1)
    cache_path = Path(cache_path or settings.DATA_DIR / ".serve-vectors.db")
    with open(cache_path.with_name(".publish.lock"), "w") as lock:
        until = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if not time.monotonic() < until:
                    raise PublishError("another `reso publish` is running") from None
                time.sleep(min(LOCK_POLL_SECONDS, max(0.0, until - time.monotonic())))
        started = time.monotonic()                 # the wait is not part of the work
        tmp = target.with_name(target.name + ".tmp")
        tmp.unlink(missing_ok=True)
        os.close(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
        conn = sqlite3.connect(f"file:{tmp}", uri=True, timeout=60, isolation_level=None)
        try:
            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            for pragma in ("journal_mode = off", "synchronous = off", "cache_size = -200000", "temp_store = memory"):
                conn.execute(f"pragma {pragma}")
            conn.execute("attach database ? as src", (f"{source.resolve().as_uri()}?mode=ro",))
            conn.execute("begin")                            # one snapshot of the source for everything
            builder = _Builder(conn, key)
            metrics = {"rows": {}, "not_copied": [], "ruts_de_personas": len(builder.ruts),
                       "actos_con_proveedor_oculto": len(builder.suppliers), "actos_con_padron_de_vehiculo_oculto": len(builder.vehicles),
                       "actos_con_cuenta_oculta": len(builder.accounts), "actos_de_personal": len(builder.persons)}
            pool_of = multiprocessing.get_context("spawn").Pool if processes > 1 else ThreadPool
            with pool_of(processes, _pool_init, (builder.known, builder.ruts, builder.companies)) as pool:
                for table in public.PUBLIC_TABLES:
                    if ("table", table) in builder.objects:
                        metrics["rows"][table] = (
                            builder.copy_entities() if table == "entities" else builder.copy_table(table, pool))
            metrics["copy_seconds"] = round(time.monotonic() - started, 1)
            builder.finish_objects()
            metrics["index_seconds"] = round(time.monotonic() - started, 1)
            metrics.update(builder.copy_vectors(cache_path, embedder))
            builder.check()
            known = {*public.PUBLIC_TABLES, *public.PUBLIC_VIRTUAL, *public.PRIVATE_TABLES}
            metrics["not_copied"] = sorted(
                name for kind, name in builder.objects if kind == "table" and name not in known
                and not name.startswith(("sqlite_", *(f"{v}_" for v in public.PUBLIC_VIRTUAL))))
            conn.execute("commit")
            conn.execute("detach database src")
            # Last, so that an unfinished file is never taken for a copy.
            conn.execute(f"pragma application_id = {public.APPLICATION_ID}")
            conn.execute(f"pragma user_version = {public.SANITIZER_VERSION}")
            conn.close()
            with open(tmp, "rb") as f:
                os.fsync(f.fileno())
            os.replace(tmp, target)
        finally:
            conn.close()
            tmp.unlink(missing_ok=True)
    metrics["mb"] = round(target.stat().st_size / 1e6)
    metrics["seconds"] = round(time.monotonic() - started, 1)
    return metrics


def _cmd_publish(args) -> int:
    target = Path(args.output) if args.output else public.serve_db_path()
    conn = db.connect()
    try:
        with db.pipeline_run(conn, "publish") as metrics:
            metrics.update(build(settings.DB_PATH, target, load_key(), wait=args.wait))
    except PublishError as exc:
        print(f"publish: {exc}", file=sys.stderr)
        return 1
    finally:
        conn.close()
    if metrics["not_copied"]:
        print(f"publish: tables in neither list of pipeline/tools/public.py, not copied: "
              f"{', '.join(metrics['not_copied'])}", file=sys.stderr)
    print(f"publish {target}: {metrics['rows'].get('resoluciones', 0)} resoluciones, {metrics['mb']} MB, "
          f"vectors recomputed={metrics['vectors_computed']} of {metrics['vectors_changed']} changed, "
          f"{metrics['seconds']} s")
    return 0


def register(subparsers) -> None:
    p = subparsers.add_parser(
        "publish", help="build the sanitized copy (no C.I. numbers) that `reso mcp --http` reads")
    p.add_argument("-o", "--output", default=None, help="default: $RESO_SERVE_DB_PATH or DATA_DIR/serve/resoluciones.db")
    p.add_argument("--wait", type=float, nargs="?", const=WAIT_SECONDS, default=0, metavar="SECONDS",
                   help=f"if another publish is running, wait for it to end, then publish ({WAIT_SECONDS} s at most without a number)")
    p.set_defaults(func=_cmd_publish)
