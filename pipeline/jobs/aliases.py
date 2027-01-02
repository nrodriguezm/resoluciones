"""`reso aliases`: link the variants of one person or organization (table entity_aliases).

The extractor keys an entity by its normalized text, so one signer exists as 'VIVIANA PEREZ'
and as 'VIVIANA CECILIA PEREZ AQUINO', and one company with and without 'SA'. This job links
such variants, conservatively and only on hard evidence, in this order:

1. 'ci'       personas attached to the same C.I. (the extractor gives a persona and its adjacent
              C.I. the same contexto in the same resolution). Guards: a name seen with two
              different C.I. is a homonym and is left alone; two names under one C.I. must
              share a word (otherwise the C.I. was attached to the wrong name, or the source
              has a typo).
2. 'rut'      organizaciones attached to the same RUT (same contexto rule). An organization
              seen with two RUTs is left alone; the Intendencia's own RUT never counts; two
              names that both carry a legal suffix and have nothing in common are not linked
              (two companies cannot share a RUT: one attachment is wrong).
3. 'firmante' a short and a long form of a signer: the words of the short form appear in order
              in the long one, starting with the same first name, AND both sign (rol
              'firmante') with the same office title in resoluciones.firmante. A short form
              that fits two unrelated long forms is left alone.
4. 'sufijo'   an organization and the same name with a legal suffix (SA, SAS, SRL, LTDA), when
              exactly one suffixed form exists. Also 'X S', what is left of 'X S.A.' when the
              source breaks the suffix.
5. 'espacios' two organizations whose names differ only in where the spaces are ('RYK INGENIEROS SRL' and
              'R Y K INGENIEROS SRL', an acronym written 'ABC' and 'A B C'), with the same legal suffix or none.
              Not when a removed space would join two digits.

There is no fuzzy matching anywhere: every link is an exact identifier or an exact word
subsequence backed by a second piece of evidence.

The canonical entity of a group is, for personas, the form with most words; for organizations
the form with a legal suffix; ties go to the form with most resolutions, then the oldest. The
search library resolves through entity_aliases (pipeline/search/query.py).

The job recomputes every group and brings the table in line (insert / update / delete), so it
is idempotent and safe to run after each `reso entities`. `--rebuild` empties the table first.

It also fills entities.posible_persona_fisica for every organizacion (1 = the "company" may be a
natural person trading under their own name, 0 = not): the rule is in
pipeline/transforms/persona_fisica.py, and an alias group shares one value (a group with a
legal-suffix form is a company). Recomputed for all organizations on every run (in memory, a
few seconds at most); only the rows whose value changed are written.

Last, it builds the actor layer (tables `actores` and `actor_entities`, see build_actores and
pipeline/transforms/actores.py): one row per real-world party, with every entity that stands for
it. Also recomputed in memory on every run and written as a diff. When the optional file of the
national supplier register is there (pipeline/jobs/registro.py), an actor without a RUT whose name
is the register's name of one single RUT gets it (actores.rut_fuente = 'registro') and joins the
actor that already had that RUT; what does not fit goes to the table rut_revision. An actor known only by
its RUT shows the register's name of that RUT when there is one. After every rule, the hand-reviewed list
pipeline/config/actor_aliases.csv joins company names that no safe rule can (actor_entities.via = 'manual').
"""
from __future__ import annotations

import csv
import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path

from pipeline import db
from pipeline.jobs import registro as registro_job
from pipeline.transforms import actores as act
from pipeline.transforms import persona_fisica as pf
from pipeline.transforms import registro_rut as rr
from pipeline.transforms.entity_extractor import IMM_RUT, norm_org, norm_persona
from pipeline.transforms.html_parser import SIGNER_SEP
from pipeline.transforms.normalize import norm

METHODS = ("ci", "rut", "firmante", "sufijo", "espacios")
LEGAL_SUFFIXES = ("SA", "SAS", "SRL", "LTDA")       # the canonical forms written by norm_org
_NAME_PARTICLES = frozenset({"DE", "DEL", "LA", "LAS", "LOS", "DA", "DI", "DOS", "Y"})
# Words that do not tell two offices apart: 'Director General del Departamento de Cultura' and
# 'DIRECTOR GENERAL DE CULTURA' are one office, with or without the interim mark '(I)'.
_OFFICE_NOISE = frozenset({"DE", "DEL", "LA", "LAS", "LOS", "EL", "DEPARTAMENTO", "I"})
BATCH = 500
MANUAL_PATH = Path(__file__).resolve().parents[1] / "config" / "actor_aliases.csv"
MANUAL_COLUMNS = ("canonico", "variante", "nota")


@dataclass(frozen=True)
class Link:
    a: int
    b: int
    method: str
    evidence: str


# ---------------------------------------------------------------- pure helpers

def name_words(valor_norm: str) -> list[str]:
    return [word for word in valor_norm.split() if word not in _NAME_PARTICLES]


def is_short_form(short: str, long: str) -> bool:
    """'ANA PEREZ' is a short form of 'ANA LAURA PEREZ GOMEZ': same first name, words in order."""
    a, b = name_words(short), name_words(long)
    if len(a) < 2 or len(a) >= len(b) or a[0] != b[0]:
        return False
    rest = iter(b)
    return all(word in rest for word in a)


def office_key(title: str | None) -> str:
    """Comparable form of an office title ('' when there is none)."""
    words = re.sub(r"[^A-Z0-9 ]+", " ", norm(title)).split()
    return " ".join(word for word in words if word not in _OFFICE_NOISE)


def split_suffix(valor_norm: str) -> tuple[str, str | None]:
    """('TRANSPORTES DEL SUR', 'SA') for 'TRANSPORTES DEL SUR SA'; (name, None) without suffix."""
    stem, _, last = valor_norm.rpartition(" ")
    if stem and last in LEGAL_SUFFIXES:
        return stem, last
    return valor_norm, None


# ---------------------------------------------------------------- evidence

_SHARED_ID_SQL = """
select p.entity_id as owner, i.entity_id as ident, ei.valor_norm as ident_valor,
       count(distinct p.resolucion_id) as n
from resolucion_entities i
join entities ei on ei.id = i.entity_id and ei.tipo = ?
join resolucion_entities p
  on p.resolucion_id = i.resolucion_id and p.contexto = i.contexto
join entities ep on ep.id = p.entity_id and ep.tipo = ?
where i.contexto <> '' and i.rol <> 'propio'
group by p.entity_id, i.entity_id
"""


def _shared_identifier(conn, owner_tipo: str, ident_tipo: str, method: str, label: str,
                       names: dict[int, str], skipped: Counter) -> list[Link]:
    owners_of: dict[int, dict[int, int]] = defaultdict(dict)     # ident -> {owner: n}
    idents_of: dict[int, set[int]] = defaultdict(set)            # owner -> idents
    valor: dict[int, str] = {}
    for row in conn.execute(_SHARED_ID_SQL, (ident_tipo, owner_tipo)):
        if ident_tipo == "rut" and row["ident_valor"] == IMM_RUT:
            continue
        owners_of[row["ident"]][row["owner"]] = row["n"]
        idents_of[row["owner"]].add(row["ident"])
        valor[row["ident"]] = row["ident_valor"]
    links: list[Link] = []
    for ident, owners in sorted(owners_of.items()):
        usable = sorted(owner for owner in owners if len(idents_of[owner]) == 1)
        skipped[f"{method}_homonimo"] += len(owners) - len(usable) if len(owners) > 1 else 0
        if owner_tipo == "organizacion":
            # 'A SA' and 'B SA' cannot share a RUT: names that both carry a legal suffix and have nothing
            # in common stay apart. The most seen name starts the group; a name joins the first group it
            # does not contradict.
            clusters: list[list[int]] = []
            for owner in sorted(usable, key=lambda o: (-owners[o], o)):
                for cluster in clusters:
                    if not act.names_conflict([names[c] for c in cluster], [names[owner]]):
                        cluster.append(owner)
                        break
                else:
                    clusters.append([owner])
            skipped[f"{method}_nombres_distintos"] += len(clusters) - 1 if clusters else 0
            for cluster in clusters:
                cluster.sort()
                for i, a in enumerate(cluster):
                    links.extend(Link(a, b, method, f"{label} {valor[ident]}") for b in cluster[i + 1:])
            continue
        for i, a in enumerate(usable):
            for b in usable[i + 1:]:
                if not set(name_words(names[a])) & set(name_words(names[b])):
                    skipped[f"{method}_sin_palabra_comun"] += 1
                    continue
                links.append(Link(a, b, method, f"{label} {valor[ident]}"))
    return links


def _signer_offices(conn) -> dict[int, set[str]]:
    """persona entity id -> office keys it signs with, read from resoluciones.firmante."""
    signer_ids = {
        row[0] for row in conn.execute(
            "select distinct re.entity_id from resolucion_entities re where re.rol = 'firmante'")
    }
    offices: dict[int, set[str]] = defaultdict(set)
    by_key: dict[str, int | None] = {}
    for (firmante,) in conn.execute(
            "select distinct firmante from resoluciones where firmante is not null"):
        for piece in firmante.split(SIGNER_SEP):
            name, _, title = piece.partition(",")
            key, office = norm_persona(name), office_key(title)
            if not key or not office:
                continue
            if key not in by_key:
                row = conn.execute(
                    "select id from entities where tipo = 'persona' and valor_norm = ?", (key,)
                ).fetchone()
                by_key[key] = row[0] if row else None
            entity_id = by_key[key]
            if entity_id is not None and entity_id in signer_ids:
                offices[entity_id].add(office)
    return offices


def _signer_links(conn, names: dict[int, str], skipped: Counter) -> list[Link]:
    offices = _signer_offices(conn)
    links: list[Link] = []
    for short in sorted(offices):
        candidates = [
            long for long in offices
            if long != short and offices[short] & offices[long]
            and is_short_form(names[short], names[long])
        ]
        if not candidates:
            continue
        longest = max(candidates, key=lambda c: (len(name_words(names[c])), -c))
        chain = all(c == longest or is_short_form(names[c], names[longest]) for c in candidates)
        if not chain:           # fits two unrelated people holding the same office
            skipped["firmante_ambiguo"] += 1
            continue
        office = sorted(offices[short] & offices[longest])[0]
        links.append(Link(short, longest, "firmante", f"firmante, mismo cargo: {office}"))
    return links


def _suffix_links(conn, skipped: Counter) -> list[Link]:
    plain: dict[str, int] = {}
    broken: dict[str, int] = {}
    suffixed: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in conn.execute("select id, valor_norm from entities where tipo = 'organizacion'"):
        stem, suffix = split_suffix(row["valor_norm"])
        if suffix is None:
            plain[stem] = row["id"]
            if stem.endswith(" S") and len(stem) > 3:      # 'X S': what is left of 'X S.A.' when the source breaks it
                broken[stem[:-2]] = row["id"]
        else:
            suffixed[stem].append((row["id"], suffix))
    links: list[Link] = []
    for stem, forms in sorted(suffixed.items()):
        if stem not in plain and stem not in broken:
            continue
        if len(forms) > 1:      # 'X SA' and 'X SRL' are different companies: which one is 'X'?
            skipped["sufijo_ambiguo"] += 1
            continue
        entity_id, suffix = forms[0]
        if stem in plain:
            links.append(Link(plain[stem], entity_id, "sufijo", f"mismo nombre sin '{suffix}'"))
        if stem in broken:
            links.append(Link(broken[stem], entity_id, "sufijo", f"mismo nombre con '{suffix}' cortado"))
    return links


_DIGITS_APART_RE = re.compile(r"\d \d")


def _spacing_links(conn) -> list[Link]:
    """Same letters and digits in the same order, same legal suffix (or none): only the spacing differs."""
    forms: dict[tuple[str, str | None], list[int]] = defaultdict(list)
    for row in conn.execute("select id, valor_norm from entities where tipo = 'organizacion' order by id"):
        stem, suffix = split_suffix(row["valor_norm"])
        if len(stem.replace(" ", "")) >= 3 and not _DIGITS_APART_RE.search(stem):
            forms[(stem.replace(" ", ""), suffix)].append(row["id"])
    return [Link(ids[0], other, "espacios", "mismo nombre con otro espaciado")
            for ids in forms.values() if len(ids) > 1 for other in ids[1:]]


# ---------------------------------------------------------------- groups

def build_links(conn) -> tuple[list[Link], Counter]:
    """Every pairwise link, in method order, and how many candidates each guard held back."""
    names = {
        row[0]: row[1] for row in conn.execute(
            "select id, valor_norm from entities where tipo in ('persona', 'organizacion')")
    }
    skipped: Counter = Counter()
    links = _shared_identifier(conn, "persona", "ci", "ci", "C.I.", names, skipped)
    links += _shared_identifier(conn, "organizacion", "rut", "rut", "RUT", names, skipped)
    links += _signer_links(conn, names, skipped)
    links += _suffix_links(conn, skipped)
    links += _spacing_links(conn)
    return links, skipped


def _resolution_counts(conn, ids: list[int]) -> dict[int, int]:
    counts: dict[int, int] = dict.fromkeys(ids, 0)
    for start in range(0, len(ids), BATCH):
        part = ids[start:start + BATCH]
        for row in conn.execute(
                "select entity_id, count(distinct resolucion_id) from resolucion_entities "
                f"where entity_id in ({','.join('?' * len(part))}) group by 1", part):
            counts[row[0]] = row[1]
    return counts


def build_aliases(conn) -> tuple[dict[int, tuple[int, str, str]], dict]:
    """entity_id -> (canonical_id, method, evidence) for every non-canonical entity, and stats."""
    links, skipped = build_links(conn)
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_link: dict[int, tuple[int, Link]] = {}      # entity -> (position, first link touching it)
    for position, link in enumerate(links):
        parent[find(link.a)] = find(link.b)
        first_link.setdefault(link.a, (position, link))
        first_link.setdefault(link.b, (position, link))
    groups: dict[int, list[int]] = defaultdict(list)
    for entity_id in parent:
        groups[find(entity_id)].append(entity_id)

    info = {}
    ids = sorted(parent)
    for start in range(0, len(ids), BATCH):
        part = ids[start:start + BATCH]
        for row in conn.execute(
                f"select id, tipo, valor_norm from entities where id in ({','.join('?' * len(part))})",
                part):
            info[row[0]] = (row[1], row[2])
    counts = _resolution_counts(conn, ids)

    def rank(entity_id: int):
        tipo, valor = info[entity_id]
        if tipo == "persona":
            shape = len(name_words(valor))
        else:
            shape = 1 if split_suffix(valor)[1] else 0
        return (-shape, -counts[entity_id], entity_id)

    aliases: dict[int, tuple[int, str, str]] = {}
    groups_by_method: Counter = Counter()
    for members in groups.values():
        canonical = min(members, key=rank)
        groups_by_method[min(first_link[m] for m in members)[1].method] += 1
        for member in members:
            if member != canonical:
                link = first_link[member][1]
                aliases[member] = (canonical, link.method, link.evidence)
    stats = {
        "links": len(links),
        "groups": len(groups),
        "aliases": len(aliases),
        "groups_by_method": {m: groups_by_method[m] for m in METHODS if groups_by_method[m]},
        "aliases_by_method": dict(Counter(method for _, method, _ in aliases.values())),
        "skipped": dict(skipped),
    }
    return aliases, stats


def build_persona_flags(conn) -> dict[int, int]:
    """organizacion entity id -> 1 (possibly a natural person) or 0. Reads entity_aliases."""
    valores: dict[str, dict[int, str]] = {"persona": {}, "organizacion": {}, "unidad": {}}
    for row in conn.execute(
            "select id, tipo, valor_norm from entities where tipo in ('persona', 'organizacion', 'unidad')"):
        valores[row[1]][row[0]] = row[2]
    orgs = valores["organizacion"]
    lexicon = pf.build_lexicon(valores["persona"].values(), orgs.values(), valores["unidad"].values())
    flags: dict[int, int] = {}
    undecided: list[int] = []            # the name does not settle it: read the contexts
    for entity_id, valor in orgs.items():
        flags[entity_id] = int(pf.looks_like_person(valor, lexicon))
        if not flags[entity_id] and not pf.has_org_marker(valor):
            undecided.append(entity_id)
    for start in range(0, len(undecided), BATCH):
        part = undecided[start:start + BATCH]
        contextos: dict[int, list[str]] = defaultdict(list)
        for row in conn.execute(
                "select distinct entity_id, contexto from resolucion_entities "
                f"where entity_id in ({','.join('?' * len(part))}) and contexto is not null", part):
            contextos[row[0]].append(row[1])
        for entity_id in part:
            flags[entity_id] = int(pf.classify(orgs[entity_id], lexicon, contextos[entity_id]))
    # One value per alias group: a form with a legal suffix makes the whole group a company,
    # otherwise one flagged form flags them all ('GIVEN SURNAME' and 'SURNAME GIVEN' under one RUT).
    groups: dict[int, list[int]] = defaultdict(list)
    for entity_id, canonical_id in conn.execute("select entity_id, canonical_id from entity_aliases"):
        if entity_id in orgs and canonical_id in orgs:
            groups[canonical_id].append(entity_id)
    for canonical_id, members in groups.items():
        members = [canonical_id, *members]
        if any(pf.has_legal_suffix(orgs[m]) for m in members):
            value = 0
        else:
            value = int(any(flags[m] for m in members))
        for member in members:
            flags[member] = value
    return flags


def write_persona_flags(conn) -> dict:
    """Bring entities.posible_persona_fisica in line with build_persona_flags. Idempotent."""
    wanted = build_persona_flags(conn)
    current = {
        row[0]: row[1] for row in conn.execute(
            "select id, posible_persona_fisica from entities where tipo = 'organizacion'")
    }
    changed = [(value, entity_id) for entity_id, value in wanted.items() if current.get(entity_id) != value]
    for start in range(0, len(changed), BATCH):
        conn.executemany("update entities set posible_persona_fisica = ? where id = ?",
                         changed[start:start + BATCH])
        conn.commit()
    return {"organizaciones": len(wanted), "posible_persona_fisica": sum(wanted.values()),
            "persona_flags_written": len(changed)}


# ---------------------------------------------------------------- actors

_SAME_NAME_SQL = """
select p.id, o.id from entities p
join entities o on o.tipo = 'organizacion' and o.valor_norm = p.valor_norm
where p.tipo = 'persona' and exists (
  select 1 from resolucion_entities a
  join resolucion_entities b on b.resolucion_id = a.resolucion_id and b.entity_id = o.id
  where a.entity_id = p.id)
"""
# The RUT of an act's resolution, when the resolution carries exactly one besides the Intendencia's.
_RUT_UNICO_SQL = """
with unico as (
  select re.resolucion_id, min(e.valor_norm) as rut
  from resolucion_entities re join entities e on e.id = re.entity_id and e.tipo = 'rut'
  where e.valor_norm <> ? group by 1 having count(distinct e.id) = 1)
select a.beneficiario_entity_id, u.rut, count(*)
from actos a join unico u on u.resolucion_id = a.resolucion_id
join entities b on b.id = a.beneficiario_entity_id and b.tipo = 'organizacion'
where a.tipo_acto in ({tipos}) group by 1, 2
"""
_ACTOR_COLUMNS = ("actor_id", "tipo", "nombre", "nombre_norm", "rut", "n_ruts", "n_variantes",
                  "posible_persona_fisica", "nombre_ranking", "entity_id", "n_resoluciones",
                  "rut_fuente", "rut_valido", "rut_estado", "rut_nombre", "sigla")
_REVISION_COLUMNS = ("actor_id", "motivo", "rut", "rut_registro", "nombre", "nombre_registro", "otro_actor_id")


def _rut_owners(conn) -> dict[int, Counter]:
    """organizacion entity id -> {RUT: resolutions where the RUT sits next to the name}."""
    out: dict[int, Counter] = defaultdict(Counter)
    for row in conn.execute(_SHARED_ID_SQL, ("rut", "organizacion")):
        if row["ident_valor"] != IMM_RUT:
            out[row["owner"]][row["ident_valor"]] += row["n"]
    return out


def _rut_unico(conn) -> dict[int, Counter]:
    """organizacion entity id -> {RUT: acts naming it whose resolution has that single RUT}."""
    out: dict[int, Counter] = defaultdict(Counter)
    sql = _RUT_UNICO_SQL.format(tipos=",".join("?" * len(act.RUT_UNICO_TIPOS)))
    try:
        for entity_id, rut, n in conn.execute(sql, (IMM_RUT, *sorted(act.RUT_UNICO_TIPOS))):
            out[entity_id][rut] += n
    except sqlite3.OperationalError:         # a database without the facts tier yet
        pass
    return out


def _rut_de(counter: Counter) -> str | None:
    """The RUT of an actor: the only one seen, or the most frequent when there is no tie."""
    ranked = counter.most_common(2)
    return ranked[0][0] if ranked and (len(ranked) == 1 or ranked[0][1] > ranked[1][1]) else None


def read_manual(path: Path | None = None) -> list[tuple[str, str]]:
    """(canonical RUT or normalized name, normalized variant) of each line of the hand-reviewed list. A line without its
    three columns is an error: the file is code, reviewed in a pull request."""
    path = Path(path or MANUAL_PATH)
    if not path.exists():
        return []
    out = []
    with open(path, encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle)
        if tuple(reader.fieldnames or ()) != MANUAL_COLUMNS:
            raise ValueError(f"{path.name}: the header must be {','.join(MANUAL_COLUMNS)}")
        for row in reader:
            canonico, variante, nota = ((row[c] or "").strip() for c in MANUAL_COLUMNS)
            if not (canonico and variante and nota) or None in row:
                raise ValueError(f"{path.name}, line {reader.line_num}: three columns, none of them empty")
            out.append((canonico if rr.rut_valido(canonico) else norm_org(canonico), norm_org(variante)))
    return out


def build_actores(conn) -> tuple[dict[int, dict], dict[int, tuple[int, str]], set[tuple], dict]:
    """-> (actor_id -> row of `actores`, entity_id -> (actor_id, via), rows of `rut_revision`, stats).
    Reads entity_aliases and rut_registro."""
    ents = {
        row[0]: (row[1], row[2], row[3], row[4]) for row in conn.execute(
            "select id, tipo, valor_norm, nombre, posible_persona_fisica from entities "
            "where tipo in ('persona', 'organizacion')")
    }
    parent = {entity_id: entity_id for entity_id in ents}
    via: dict[int, str] = {}
    stats: Counter = Counter()

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int, method: str) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[max(ra, rb)] = min(ra, rb)
            stats[f"union_{method}"] += 1
        for entity_id in (a, b):
            via.setdefault(entity_id, method)

    for entity_id, canonical_id, method in conn.execute(
            "select entity_id, canonical_id, method from entity_aliases"):
        if entity_id in ents and canonical_id in ents:
            union(entity_id, canonical_id, method)
    for persona_id, org_id in conn.execute(_SAME_NAME_SQL):
        union(persona_id, org_id, "mismo_nombre")

    def groups_now() -> dict[int, list[int]]:
        out: dict[int, list[int]] = defaultdict(list)
        for entity_id in ents:
            out[find(entity_id)].append(entity_id)
        return out

    def org_names(members) -> list[str]:
        return [ents[m][1] for m in members if ents[m][0] == "organizacion"]

    def escritos(members) -> list[str]:          # with the accents and signs that valor_norm has lost
        return [ents[m][2] for m in members if ents[m][0] == "organizacion"]

    # RUT of each group: next to one of its names ('rut'), else the single RUT of the acts that name it.
    ruts: dict[int, Counter] = defaultdict(Counter)          # group root -> {rut: observations}
    for entity_id, counter in _rut_owners(conn).items():
        ruts[find(entity_id)].update(counter)
    inferred: dict[int, Counter] = defaultdict(Counter)
    for entity_id, counter in _rut_unico(conn).items():
        if ents[entity_id][1] not in act.NO_PARTE:
            inferred[find(entity_id)].update(counter)
    rut_method: dict[int, str] = {root: "rut" for root in ruts}
    for root, counter in inferred.items():
        if root in ruts:
            continue
        if len(counter) == 1:
            ruts[root].update(counter)
            rut_method[root] = "rut_unico"
        else:
            stats["rut_unico_inconsistente"] += 1
    # Groups that have one and the same RUT are one actor, unless their names say otherwise.
    groups = groups_now()
    by_rut: dict[str, list[int]] = defaultdict(list)
    for root, counter in ruts.items():
        if len(counter) == 1:
            by_rut[next(iter(counter))].append(root)
        else:
            stats["grupos_con_varios_rut"] += 1
    for rut, roots in sorted(by_rut.items()):
        if len(roots) < 2:
            continue
        roots.sort(key=lambda r: (-ruts[r][rut], r))
        clusters: list[list[int]] = []
        for root in roots:
            names = org_names(groups[root])
            for cluster in clusters:
                if not act.names_conflict([n for c in cluster for n in org_names(groups[c])], names):
                    cluster.append(root)
                    break
            else:
                clusters.append([root])
        if len(clusters) > 1:
            # The RUT belongs to the names seen with it most often; the other claim is dropped (a member of
            # a consortium listed with its partner's number, a typo). An exact tie leaves both claims.
            weight = [sum(ruts[root][rut] for root in cluster) for cluster in clusters]
            best = max(range(len(clusters)), key=lambda i: (weight[i], -i))
            if sorted(weight)[-2] < weight[best]:
                for i, cluster in enumerate(clusters):
                    if i != best:
                        for root in cluster:
                            del ruts[root]
                        stats["rut_reclamo_descartado"] += 1
                clusters = [clusters[best]]
            else:
                stats["rut_en_conflicto"] += 1
        for cluster in clusters:
            for root in cluster[1:]:
                method = "rut_unico" if "rut_unico" in (rut_method[root], rut_method[cluster[0]]) else "rut"
                union(root, cluster[0], method)

    final_ruts: dict[int, Counter] = defaultdict(Counter)
    for root, counter in ruts.items():
        final_ruts[find(root)].update(counter)
    groups = groups_now()

    def es_persona(members) -> bool:
        # A natural person: a persona form, or a flagged organization form that no other form of the
        # group contradicts (a legal suffix, or a name of several words that the rule took for a company).
        if any(ents[m][0] == "persona" for m in members):
            return True
        company_form = any(pf.has_legal_suffix(n) for n in org_names(members)) or any(
            ents[m][3] == 0 and " " in ents[m][1] for m in members)
        return any(ents[m][3] for m in members) and not company_form

    # Supplier register: a RUT for the groups whose texts print none, by name (transforms/registro_rut.py).
    registro = registro_job.registro(conn)
    asignado: dict[int, str] = {}                       # group root -> RUT taken from the register
    dudas: list[tuple[int, str, str, int | None]] = []  # (root, motivo, RUT of the register, root of another actor)
    if registro:
        # Groups with a RUT printed next to one of their names. Every other claim is the single RUT of an act: weaker.
        impresos = {find(root) for root in ruts if rut_method[root] == "rut"}
        duenos: dict[str, list[int]] = defaultdict(list)
        for root, counter in final_ruts.items():
            if rut := _rut_de(counter):
                duenos[rut].append(root)
        por_nombre: dict[str, list[int]] = defaultdict(list)
        for root, members in sorted(groups.items()):
            names = org_names(members)
            if final_ruts.get(root) or es_persona(members) or any(act.is_public_body(n) for n in names) or any(
                    rr.apellido_sa(n) for n in escritos(members)):
                continue
            seguros, dudosos = registro.candidatos(names)
            if len(seguros) == 1:
                por_nombre[next(iter(seguros))].append(root)
                continue
            dudas.extend((root, "varios_rut", rut, None) for rut in sorted(seguros))
            dudas.extend((root, motivo, rut, None) for rut, motivo in sorted(dudosos.items()))
        for rut, roots in sorted(por_nombre.items()):
            oficial = registro.por_rut[rut][0]
            dueno = []
            for root in sorted(duenos.get(rut, [])):
                if root in impresos or any(rr.compatible(n, oficial, e) for n, e in zip(
                        org_names(groups[root]), escritos(groups[root]))):
                    dueno.append(root)
                    continue
                # A cut name ('Cooperativa de Trabajo') took the single RUT of an act that the register gives to another
                # actor of this database, by its exact name: that one keeps it.
                del final_ruts[root]
                stats["rut_unico_cedido"] += 1
                dudas.append((root, "rut_de_otro_actor", rut, roots[0]))
            names = org_names(groups[dueno[0]]) if dueno else []
            escrito = escritos(groups[dueno[0]]) if dueno else []
            if dueno and (len(dueno) > 1 or es_persona(groups[dueno[0]]) or any(act.is_public_body(n) for n in names)
                          or any(rr.apellido_sa(n) for n in escrito)
                          or not all(rr.compatible(n, oficial, e) for n, e in zip(names, escrito))):
                dudas.extend((root, "rut_de_otro_actor", rut, dueno[0]) for root in roots)
                continue
            for root in [*dueno, *roots][1:]:
                union(root, [*dueno, *roots][0], "registro")
            stats["registro_a_actor_con_rut"] += len(roots) if dueno else 0
            stats["registro_rut_asignado"] += 0 if dueno else 1
            if not dueno:
                asignado[find(roots[0])] = rut
        rekeyed: dict[int, Counter] = defaultdict(Counter)
        for root, counter in final_ruts.items():
            rekeyed[find(root)].update(counter)
        final_ruts = rekeyed
        groups = groups_now()

    # Hand-reviewed variants, last. Never a natural person, never two actors with different RUTs.
    manual: set[int] = set()
    por_valor = {ents[m][1]: m for m in ents if ents[m][0] == "organizacion"}

    def rut_de_grupo(root: int) -> str | None:
        return _rut_de(final_ruts.get(root, Counter())) or asignado.get(root)

    for canonico, variante in read_manual():
        if rr.rut_valido(canonico):
            roots = [root for root in groups if rut_de_grupo(root) == canonico]
        else:
            roots = [find(por_valor[canonico])] if canonico in por_valor else []
        if len(roots) != 1 or variante not in por_valor:
            stats["manual_sin_actor"] += 1          # this database does not have one of the two names
            continue
        a, b = roots[0], find(por_valor[variante])
        if a == b:
            stats["manual_ya_unido"] += 1
            continue
        # every RUT seen, not only the most frequent: a group with two of them tied has none to show
        ruts_a, ruts_b = (set(final_ruts.get(x, ())) | ({asignado[x]} if x in asignado else set()) for x in (a, b))
        if (ruts_a and ruts_b and not ruts_a & ruts_b) or es_persona(groups[a]) or es_persona(groups[b]):
            stats["manual_rechazado"] += 1
            continue
        union(por_valor[variante], a, "manual")
        manual.add(por_valor[variante])
        root = find(a)
        groups[root] = groups.pop(a) + groups.pop(b)
        juntos = final_ruts.pop(a, Counter()) + final_ruts.pop(b, Counter())
        registrado = [rut for rut in (asignado.pop(a, None), asignado.pop(b, None)) if rut]
        if juntos:
            final_ruts[root] = juntos
        elif registrado:
            asignado[root] = registrado[0]

    counts = {
        row[0]: row[1] for row in conn.execute(
            "select re.entity_id, count(distinct re.resolucion_id) from resolucion_entities re "
            "join entities e on e.id = re.entity_id where e.tipo in ('persona', 'organizacion', 'rut') group by 1")
    }

    actores: dict[int, dict] = {}
    mapping: dict[int, tuple[int, str]] = {}
    for root, members in groups.items():
        members.sort()
        tipos = {ents[m][0] for m in members}
        names = org_names(members)
        flag = int(es_persona(members))
        counter = final_ruts.get(root, Counter())
        rut = _rut_de(counter) or asignado.get(root)
        tipo = act.actor_tipo(tipos, names, bool(counter) or rut is not None, bool(flag))
        shown = min(members, key=lambda m: act.display_rank(
            ents[m][0], ents[m][1], counts.get(m, 0), m, prefer_persona="persona" in tipos))
        if len(members) == 1:
            total = counts.get(members[0], 0)
        else:
            total = conn.execute(
                "select count(distinct resolucion_id) from resolucion_entities "
                f"where entity_id in ({','.join('?' * len(members))})", members).fetchone()[0]
        actor_id = members[0]
        nombre = ents[shown][2]
        actores[actor_id] = dict(
            actor_id=actor_id, tipo=tipo, nombre=nombre, nombre_norm=norm(nombre), rut=rut, n_ruts=len(counter),
            n_variantes=len(members), posible_persona_fisica=flag,
            nombre_ranking=act.RANKING_PERSONAS if flag else nombre, entity_id=shown, n_resoluciones=total,
            rut_fuente=None if rut is None else "registro" if root in asignado else "texto", rut_valido=None,
            rut_estado=None, rut_nombre=None,
            sigla=None if flag or tipo == "persona_fisica" else act.sigla(
                norm(nombre), [(ents[m][1], counts.get(m, 0)) for m in members if ents[m][0] == "organizacion"]))
        for member in members:
            mapping[member] = (actor_id, "canonico" if member == shown else "manual" if member in manual
                               else via.get(member, "alias"))

    # RUT entities: part of the actor that owns the RUT; a RUT nobody was linked to is an actor of its
    # own (a company known only by its number); a RUT claimed by two actors stays unattached.
    owners: dict[str, list[int]] = defaultdict(list)
    for actor in actores.values():
        if actor["rut"]:
            owners[actor["rut"]].append(actor["actor_id"])
    for entity_id, rut, nombre in conn.execute(
            "select id, valor_norm, nombre from entities where tipo = 'rut' and valor_norm <> ?", (IMM_RUT,)).fetchall():
        claimed = owners.get(rut, [])
        if len(claimed) == 1:
            mapping[entity_id] = (claimed[0], "rut_entidad")
        elif not claimed:
            # No text gives a name. The register's is shown, so that a ranking names the company; rut_nombre has the same
            # name, and the actor has no name entity (entity_id null). The register was loaded without natural persons.
            oficial = registro.por_rut.get(rut, (None,))[0]
            label = oficial or f"RUT {rut}"
            stats["actores_solo_rut_con_nombre"] += oficial is not None
            actores[entity_id] = dict(
                actor_id=entity_id, nombre=label,
                tipo=act.actor_tipo({"organizacion"}, [norm_org(oficial)], True, False) if oficial else "empresa",
                nombre_norm=norm(label), rut=rut, n_ruts=1,
                n_variantes=1, posible_persona_fisica=0, nombre_ranking=label, entity_id=None,
                n_resoluciones=counts.get(entity_id, 0), rut_fuente="texto", rut_valido=None, rut_estado=None,
                rut_nombre=None, sigla=None)
            mapping[entity_id] = (entity_id, "rut_entidad")
            stats["actores_solo_rut"] += 1

    revision: set[tuple] = set()

    def revisar(actor: dict, motivo: str, rut: str | None, sugerido: str | None, otro: int | None = None) -> None:
        nombre = registro.por_rut.get(sugerido or rut or "", (None, None))[0]
        revision.add((actor["actor_id"], motivo, rut or "", sugerido or "", actor["nombre_ranking"], nombre, otro))

    for actor in actores.values():
        rut = actor["rut"]
        if rut is None:
            continue
        actor["rut_valido"] = int(rr.rut_valido(rut))
        oficial, estado = registro.por_rut.get(rut, (None, None))
        if not actor["posible_persona_fisica"]:
            actor.update(rut_nombre=oficial, rut_estado=estado)
        seguros: set[str] = set()
        names = org_names(groups.get(actor["actor_id"], ()))
        if registro and not actor["posible_persona_fisica"] and actor["rut_fuente"] == "texto" and not any(
                rr.apellido_sa(n) for n in escritos(groups.get(actor["actor_id"], ()))):
            seguros, _ = registro.candidatos(names)
        if not actor["rut_valido"]:
            revisar(actor, "rut_invalido", rut, min(seguros) if len(seguros) == 1 else None)
        elif not rr.estructura_usual(rut):
            revisar(actor, "rut_estructura", rut, min(seguros) if len(seguros) == 1 and rut not in seguros else None)
        elif seguros and rut not in seguros:
            for sugerido in seguros:
                revisar(actor, "otro_rut", rut, sugerido)
        elif names and oficial and not actor["posible_persona_fisica"] and not any(
                rr.parecido(n, oficial) for n in [*names, actor["nombre"]]):
            revisar(actor, "otro_nombre", rut, None)
    for root, motivo, rut, otro in dudas:
        if otro is not None and find(root) == find(otro):        # joined afterwards by the hand-reviewed list
            continue
        revisar(actores[find(root)], motivo, None, rut, None if otro is None else find(otro))
    by_tipo = Counter(actor["tipo"] for actor in actores.values())
    out_stats = {
        "actores": len(actores), "actores_por_tipo": dict(by_tipo.most_common()),
        "actores_con_rut": sum(1 for a in actores.values() if a["rut"]),
        "actores_con_rut_del_registro": sum(1 for a in actores.values() if a["rut_fuente"] == "registro"),
        "rut_revision": dict(Counter(row[1] for row in revision).most_common()),
        "actores_con_variantes": sum(1 for a in actores.values() if a["n_variantes"] > 1),
        "actores_detalle": dict(stats),
    }
    return actores, mapping, revision, out_stats


def write_actores(conn) -> dict:
    """Bring `actores` and `actor_entities` (and rut_revision) in line with build_actores. Idempotent, written as a diff."""
    actores, mapping, revision, stats = build_actores(conn)
    current = {row[0]: tuple(row) for row in conn.execute(f"select {', '.join(_ACTOR_COLUMNS)} from actores")}
    wanted = {actor_id: tuple(row[c] for c in _ACTOR_COLUMNS) for actor_id, row in actores.items()}
    changed = [row for actor_id, row in wanted.items() if current.get(actor_id) != row]
    stale = [actor_id for actor_id in current if actor_id not in wanted]
    marks = ", ".join("?" * len(_ACTOR_COLUMNS))
    for start in range(0, len(changed), BATCH):
        conn.executemany(
            f"insert or replace into actores ({', '.join(_ACTOR_COLUMNS)}) values ({marks})",
            changed[start:start + BATCH])
        conn.commit()
    for start in range(0, len(stale), BATCH):
        part = stale[start:start + BATCH]
        conn.execute(f"delete from actores where actor_id in ({','.join('?' * len(part))})", part)
        conn.commit()
    links = {row[0]: (row[1], row[2]) for row in conn.execute("select entity_id, actor_id, via from actor_entities")}
    moved = [(entity_id, *row) for entity_id, row in mapping.items() if links.get(entity_id) != row]
    gone = [entity_id for entity_id in links if entity_id not in mapping]
    for start in range(0, len(moved), BATCH):
        conn.executemany(
            "insert or replace into actor_entities (entity_id, actor_id, via) values (?, ?, ?)",
            moved[start:start + BATCH])
        conn.commit()
    for start in range(0, len(gone), BATCH):
        part = gone[start:start + BATCH]
        conn.execute(f"delete from actor_entities where entity_id in ({','.join('?' * len(part))})", part)
        conn.commit()
    columns = ", ".join(_REVISION_COLUMNS)
    if {tuple(row) for row in conn.execute(f"select {columns} from rut_revision")} != revision:     # a few hundred rows
        conn.execute("delete from rut_revision")
        conn.executemany(f"insert into rut_revision ({columns}) values (?, ?, ?, ?, ?, ?, ?)", sorted(
            revision, key=lambda row: row[:4]))
        conn.commit()
    stats.update(actores_written=len(changed), actores_removed=len(stale),
                 actor_entities_written=len(moved), actor_entities_removed=len(gone))
    return stats


def run_aliases(conn, rebuild: bool = False) -> dict:
    with db.pipeline_run(conn, "aliases") as metrics:
        db.refresh_derived(conn)
        if rebuild:
            while conn.execute(
                    "delete from entity_aliases where entity_id in "
                    "(select entity_id from entity_aliases limit ?)", (BATCH,)).rowcount:
                conn.commit()
            conn.commit()
        wanted, stats = build_aliases(conn)
        current = {
            row[0]: (row[1], row[2], row[3])
            for row in conn.execute("select entity_id, canonical_id, method, evidence from entity_aliases")
        }
        stale = [entity_id for entity_id in current if entity_id not in wanted]
        changed = [(entity_id, *row) for entity_id, row in wanted.items() if current.get(entity_id) != row]
        for start in range(0, len(stale), BATCH):
            part = stale[start:start + BATCH]
            conn.execute(
                f"delete from entity_aliases where entity_id in ({','.join('?' * len(part))})", part)
            conn.commit()
        for start in range(0, len(changed), BATCH):
            conn.executemany(
                "insert into entity_aliases (entity_id, canonical_id, method, evidence) values (?, ?, ?, ?) "
                "on conflict (entity_id) do update set canonical_id = excluded.canonical_id, "
                "method = excluded.method, evidence = excluded.evidence",
                changed[start:start + BATCH],
            )
            conn.commit()
        metrics.update(stats, rebuild=rebuild, written=len(changed), removed=len(stale))
        metrics.update(write_persona_flags(conn))
        metrics.update(registro_job.load_register(conn))
        metrics.update(write_actores(conn))
    return metrics


def summary_line(m: dict) -> str:
    methods = ", ".join(f"{k}={v}" for k, v in m["groups_by_method"].items()) or "-"
    return (f"aliases: {m['groups']} groups, {m['aliases']} alias entities [{methods}] "
            f"({m['written']} written, {m['removed']} removed); "
            f"{m['posible_persona_fisica']} of {m['organizaciones']} organizations may be natural persons; "
            f"{m['actores']} actors ({m['actores_con_rut']} with RUT, {m['actores_con_variantes']} with variants)"
            + (f"; {m['actores_con_rut_del_registro']} RUTs from the register" if m.get("registro_filas") else "")
            + (f"; register NOT loaded: {m['registro_error']}" if m.get("registro_error") else ""))


def _run(args) -> int:
    conn = db.connect()
    try:
        metrics = run_aliases(conn, rebuild=args.rebuild)
    finally:
        conn.close()
    print(summary_line(metrics))
    return 0


def register(subparsers):
    parser = subparsers.add_parser(
        "aliases", help="link variants of one person / organization (same C.I., RUT, signer, legal suffix)")
    parser.add_argument("--rebuild", action="store_true",
                        help="empty entity_aliases first and write every group again")
    parser.set_defaults(func=_run)
