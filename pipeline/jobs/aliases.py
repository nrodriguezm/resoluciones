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
              seen with two RUTs is left alone; the Intendencia's own RUT never counts.
3. 'firmante' a short and a long form of a signer: the words of the short form appear in order
              in the long one, starting with the same first name, AND both sign (rol
              'firmante') with the same office title in resoluciones.firmante. A short form
              that fits two unrelated long forms is left alone.
4. 'sufijo'   an organization and the same name with a legal suffix (SA, SAS, SRL, LTDA), when
              exactly one suffixed form exists.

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
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from pipeline import db
from pipeline.transforms import persona_fisica as pf
from pipeline.transforms.entity_extractor import IMM_RUT, norm_persona
from pipeline.transforms.html_parser import SIGNER_SEP
from pipeline.transforms.normalize import norm

METHODS = ("ci", "rut", "firmante", "sufijo")
LEGAL_SUFFIXES = ("SA", "SAS", "SRL", "LTDA")       # the canonical forms written by norm_org
_NAME_PARTICLES = frozenset({"DE", "DEL", "LA", "LAS", "LOS", "DA", "DI", "DOS", "Y"})
# Words that do not tell two offices apart: 'Director General del Departamento de Cultura' and
# 'DIRECTOR GENERAL DE CULTURA' are one office, with or without the interim mark '(I)'.
_OFFICE_NOISE = frozenset({"DE", "DEL", "LA", "LAS", "LOS", "EL", "DEPARTAMENTO", "I"})
BATCH = 500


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
        for i, a in enumerate(usable):
            for b in usable[i + 1:]:
                if owner_tipo == "persona" and not (
                        set(name_words(names[a])) & set(name_words(names[b]))):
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
    suffixed: dict[str, list[tuple[int, str]]] = defaultdict(list)
    for row in conn.execute("select id, valor_norm from entities where tipo = 'organizacion'"):
        stem, suffix = split_suffix(row["valor_norm"])
        if suffix is None:
            plain[stem] = row["id"]
        else:
            suffixed[stem].append((row["id"], suffix))
    links: list[Link] = []
    for stem, forms in sorted(suffixed.items()):
        if stem not in plain:
            continue
        if len(forms) > 1:      # 'X SA' and 'X SRL' are different companies: which one is 'X'?
            skipped["sufijo_ambiguo"] += 1
            continue
        entity_id, suffix = forms[0]
        links.append(Link(plain[stem], entity_id, "sufijo", f"mismo nombre sin '{suffix}'"))
    return links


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
    return metrics


def summary_line(m: dict) -> str:
    methods = ", ".join(f"{k}={v}" for k, v in m["groups_by_method"].items()) or "-"
    return (f"aliases: {m['groups']} groups, {m['aliases']} alias entities [{methods}] "
            f"({m['written']} written, {m['removed']} removed); "
            f"{m['posible_persona_fisica']} of {m['organizaciones']} organizations may be natural persons")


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
